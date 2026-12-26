"""Lokaler Hoertest-Server: Clips anhoeren und mit 1 bis 5 bewerten.

Warum: `rate_transitions.py prepare` legt <dir>/bewertung.csv mit leerer
Spalte `bewertung` an, die der Nutzer bisher von Hand in einem
Tabellenprogramm fuellt. Beim Hoeren von hundertsechzig Clips ist das die
fehleranfaelligste Stelle des Verfahrens: Zeile und Clip koennen
auseinanderlaufen. Diese Seite spielt den Clip und schreibt die Note zur
selben pair_id zurueck, sofort nach dem Klick.

Aufruf:
    .\\venv312\\Scripts\\python.exe tools/hoertest_server.py --dir C:\\...\\HPG-Hoertest

Bindet ausschliesslich an 127.0.0.1. Kein Fremdzugriff, keine Abhaengigkeit
ausserhalb der Standardbibliothek.

Trennung von reiner Logik und Aussenwelt (Testbarkeit):
- REIN: `sichere_clip_datei`, `merge_bewertungen`, `lade_uebersicht`
  (bekommt bereits gelesene Zeilen).
- AUSSENWELT: `lies_csv`, `schreibe_csv`, `HoertestHandler`, `main`.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import threading
from contextlib import ExitStack
from dataclasses import fields

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from hpg_core.rating_scale import NOTES, NOTE_TEXT as NOTEN_TEXT

# Spalten von bewertung.csv — muessen zu rate_transitions.befehl_prepare und
# verbinde_bewertungen passen, sonst findet `fit` die Noten nicht wieder.
BEWERTUNG_SPALTEN = ("pair_id", "clip", "bewertung")

# Erlaubte Clip-Dateinamen: die von prepare vergebenen laufenden Nummern.
CLIP_NAME = re.compile(r"^[0-9A-Za-z_-]{1,32}\.wav$")

NOTEN = NOTES

# Blockgroesse beim Ausliefern der Clips. 25-MB-WAVs am Stueck in den Socket
# zu schreiben blockiert den Thread bis zum Ende und bricht ab, sobald der
# Player weiterspringt.
BLOCK = 256 * 1024
MAX_POST_BYTES = 64 * 1024


class _RatingTransaction:
    """Gemeinsamer Kontext für native und HTTP-Aufrufe in hearing_ratings."""

    def __init__(self):
        self._lock = threading.RLock()
        self._local = threading.local()

    def __enter__(self):
        self._lock.acquire()
        if not self._is_owned():
            self._local.stack = ExitStack()
            self._local.folders = set()
            self._local.depth = 0
        self._local.depth += 1
        return self

    def _is_owned(self):
        return bool(getattr(self._local, "depth", 0))

    def bind(self, folder):
        # Erst bei der Schemaprüfung ist der Satz bekannt. Die Sperre bleibt
        # über Lesen, Zusammenführen und os.replace bis zum Kontextende aktiv.
        if not self._is_owned():
            return
        key = os.path.normcase(str(folder.resolve()))
        if key in self._local.folders:
            return
        from hpg_core.caching import file_lock
        base = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
        name = hashlib.sha256(os.fsencode(key)).hexdigest() + ".lock"
        path = base / "HPG" / "hearing_locks" / name
        self._local.stack.enter_context(file_lock(str(path), timeout=0.4))
        self._local.folders.add(key)

    def __exit__(self, *_):
        try:
            self._local.depth -= 1
            if not self._local.depth:
                self._local.stack.close()
        finally:
            self._lock.release()


CSV_SCHREIB_LOCK = _RatingTransaction()

# Nachlauf von Track B hinter der Blende, aus tools/rate_transitions.py. Der
# Clip ist [pre_roll | crossfade | post_roll] (transition_renderer.py:10). Der
# Vorlauf wird NICHT als Konstante uebernommen: liegt der Mix-Out weniger als
# pre_roll Sekunden hinter dem Trackanfang, klemmt der Renderer ihn
# (transition_renderer.py:159). Die Seite rechnet ihn deshalb aus der echten
# Cliplaenge zurueck: vorlauf = dauer - blende - nachlauf.
NACHLAUF_SEK = 8.0


# ===========================================================================
# Reine Logik
# ===========================================================================

def sichere_clip_datei(clips_dir: Path, name: str) -> Path:
    """Loest einen angefragten Clip-Namen auf oder wirft ValueError.

    Der Server liefert Dateien aus, deshalb wird der Name nicht nur auf ".."
    geprueft, sondern gegen ein enges Muster gehalten und der aufgeloeste
    Pfad danach als Kind von clips_dir verifiziert.
    """
    if not CLIP_NAME.match(name):
        raise ValueError(f"Unerlaubter Clip-Name: {name!r}")
    ziel = (clips_dir / name).resolve()
    wurzel = clips_dir.resolve()
    if wurzel not in ziel.parents:
        raise ValueError(f"Clip liegt ausserhalb von {wurzel}: {name!r}")
    return ziel


def lies_range(kopfzeile, groesse: int) -> tuple[int, int]:
    """Wertet einen Range-Kopf aus und gibt (start, ende) einschliesslich zurueck.

    Fehlt der Kopf oder ist er unbrauchbar, wird die ganze Datei geliefert.
    Unterstuetzt wird die einzige Form, die <audio> schickt: "bytes=a-" oder
    "bytes=a-b". Ein Bereich hinter dem Dateiende wird auf das Ende gekappt,
    damit der Server nie mehr ankuendigt als er schreiben kann.
    """
    if not kopfzeile or not str(kopfzeile).startswith("bytes="):
        return 0, max(0, groesse - 1)
    roh = str(kopfzeile)[len("bytes="):].split(",")[0].strip()
    teile = roh.split("-")
    if len(teile) != 2:
        return 0, max(0, groesse - 1)
    try:
        start = int(teile[0]) if teile[0] else 0
        ende = int(teile[1]) if teile[1] else groesse - 1
    except ValueError:
        return 0, max(0, groesse - 1)
    start = max(0, min(start, max(0, groesse - 1)))
    ende = max(start, min(ende, max(0, groesse - 1)))
    return start, ende


def merge_bewertungen(zeilen: list[dict], noten: dict) -> list[dict]:
    """Traegt Noten in die vorhandenen bewertung.csv-Zeilen ein.

    Bestehende Zeilen bleiben in Reihenfolge und Spaltenbelegung erhalten;
    nur `bewertung` wird ersetzt. Unbekannte pair_ids werden ignoriert statt
    angehaengt — sie koennten nur aus einem Tippfehler stammen, und eine
    zusaetzliche Zeile wuerde `fit` still verfaelschen.
    """
    neu = []
    for zeile in zeilen:
        kopie = dict(zeile)
        pair_id = str(zeile.get("pair_id", "")).strip()
        if pair_id in noten:
            wert = noten[pair_id]
            if not _bewertungswert_gueltig(wert):
                raise ValueError("Ungültige Hörnote")
            kopie["bewertung"] = "" if wert in (None, "") else str(int(wert))
        neu.append(kopie)
    return neu


def lade_uebersicht(
    merkmale_zeilen: list[dict],
    bewertung_zeilen: list[dict],
    infos: dict | None = None,
) -> list[dict]:
    """Baut die Anzeigeliste aus merkmale.csv und bewertung.csv.

    Fuehrend ist bewertung.csv: nur was dort steht, kann auch bewertet
    werden. merkmale.csv liefert Zusatzangaben fuer die Anzeige, `infos`
    (Pfad -> BPM/Genre/Key aus dem Cache) den Kontext zum Uebergang.

    Bewusst NICHT angezeigt werden die Faktor-Spalten aus merkmale.csv
    (groove, bass, timbre, mood, ...): das sind die Groessen, deren Gewicht
    der Hoertest schaetzen soll. Wer sie beim Bewerten sieht, bewertet sie
    mit — die Messung wuerde ihre eigene Vorannahme bestaetigen.
    """
    extra = {str(z.get("pair_id", "")).strip(): z for z in merkmale_zeilen}
    infos = infos or {}
    liste = []
    for zeile in bewertung_zeilen:
        pair_id = str(zeile.get("pair_id", "")).strip()
        m = extra.get(pair_id, {})
        pfad_a = str(m.get("track_a", ""))
        pfad_b = str(m.get("track_b", ""))
        info_a = infos.get(pfad_a.lower(), {})
        info_b = infos.get(pfad_b.lower(), {})
        liste.append(
            {
                "pair_id": pair_id,
                "clip": str(zeile.get("clip", "")).strip(),
                "bewertung": str(zeile.get("bewertung", "")).strip(),
                "crossfade_sek": str(m.get("crossfade_sek", "")).strip(),
                "track_a": Path(pfad_a).name,
                "track_b": Path(pfad_b).name,
                "bpm_a": info_a.get("bpm", ""),
                "bpm_b": info_b.get("bpm", ""),
                "genre_a": info_a.get("genre", ""),
                "genre_b": info_b.get("genre", ""),
                "key_a": info_a.get("key", ""),
                "key_b": info_b.get("key", ""),
            }
        )
    return liste


# ===========================================================================
# Kandidatenmodus (Spec 2026-08-21 Abschnitt 3): bewertung.csv traegt clip_id.
# Der Server erkennt den Modus selbst — kein Schalter, kein Eingriff in die
# Start-Skripte des Mobil-Ordners.
# ===========================================================================

BEWERTUNG_KANDIDATEN_SPALTEN = ("pair_id", "clip_id", "note", "gewaehlt", "zeit")
BEWERTUNG_KANDIDATEN_CLUSTER_SPALTEN = (*BEWERTUNG_KANDIDATEN_SPALTEN, "mix_cluster_id")
BEWERTUNG_DREINOTEN_SPALTEN = (
  "pair_id", "clip_id", "track_note", "technik_note", "gesamt_note",
  "gewaehlt", "zeit",
)
BEWERTUNG_DREINOTEN_CLUSTER_SPALTEN = (*BEWERTUNG_DREINOTEN_SPALTEN, "mix_cluster_id")
DRAMATURGIE_MANIFEST_NAME = "dramaturgie_manifest.json"
DRAMATURGIE_CONTRACT = "strategy_dramaturgy_and_transition_v1"
DRAMATURGIE_MANIFEST_VERSION = 1
DRAMATURGIE_BEWERTUNG_SPALTEN = (
  "variant_id", "dramaturgie_gesamt", "energieverlauf",
  "peak_platzierung", "kohaerenz", "zeit",
)
DRAMATURGIE_STRATEGIEN = (
  "Harmonic Flow", "Warm-Up", "Cool-Down", "Peak-Time",
  "Energy Wave", "Genre Flow", "Consistent", "Context Flow",
)
DRAMATURGIE_VARIANT_KEYS = {
  "variant_id", "canonical_strategy", "variant_label",
  "requested_parameters", "effective_strategy_parameters",
  "overridden_parameters", "scoring_context", "pool_hash",
  "ordered_track_ids", "transitions",
}
DRAMATURGIE_TRANSITION_KEYS = {
  "transition_id", "index", "from_track_id", "to_track_id", "plan", "clip",
}
# Felder, die /daten je Clip liefert — absichtlich ohne score, schema, Teilwerte
# (verdeckte Bewertung). lade_uebersicht_kandidaten baut die Clip-Dicts daraus.
KANDIDAT_ANZEIGE_FELDER = ("clip_id", "clip", "note", "gewaehlt", "crossfade_sek")
DREINOTEN_ANZEIGE_FELDER = (
  "clip_id", "clip", "track_note", "technik_note", "gesamt_note",
  "gewaehlt", "crossfade_sek",
)


def ist_kandidatensatz(bewertung_zeilen: list[dict]) -> bool:
    """Moduserkennung: ein Kandidatensatz hat die Spalte clip_id."""
    return bool(bewertung_zeilen) and "clip_id" in bewertung_zeilen[0]


def ist_dreinotensatz(bewertung_zeilen: list[dict]) -> bool:
  return bool(bewertung_zeilen) and tuple(bewertung_zeilen[0]) in {
    BEWERTUNG_DREINOTEN_SPALTEN, BEWERTUNG_DREINOTEN_CLUSTER_SPALTEN,
  }


def merge_kandidaten_bewertung(zeilen: list[dict], *, pair_id: str, clip_id: str,
                               note=None, bester: bool = False,
                               kein_bester: bool = False, zeit: str = "",
                               dimension: str = "note") -> list[dict]:
    """Traegt Note (None = loeschen) bzw. die exklusive Wahl 'bester' eines
    Clips ein; `zeit` wird nur auf dem beruehrten Clip gesetzt."""
    neu = []
    for z in zeilen:
        k = dict(z)
        if k.get("pair_id") == pair_id:
            if kein_bester:
                k["gewaehlt"] = "0"
            elif bester:
                k["gewaehlt"] = "1" if k.get("clip_id") == clip_id else ""
            if k.get("clip_id") == clip_id:
                if not bester:
                    k[dimension] = "" if note in (None, "") else str(int(note))
                    if dimension == "note" and k.get("gewaehlt") == "1" and note in (None, "", 1, "1"):
                        k["gewaehlt"] = ""
                k["zeit"] = zeit
        neu.append(k)
    return neu


def lade_uebersicht_kandidaten(merkmale_zeilen, bewertung_zeilen, reihenfolge: dict,
                               infos: dict | None = None) -> list[dict]:
    """Gruppen je Paar, Clips in gespeicherter Reihenfolge, verdeckt: kein
    score, kein Schema, keine Teilwerte — nur Tempo/Genre/Camelot/Blende.
    Kontext kommt aus dem Cache (`infos`), sonst aus merkmale.csv (Mobil)."""
    infos = infos or {}
    merk = {z.get("clip_id"): z for z in merkmale_zeilen}
    gruppen: dict[str, dict] = {}
    for z in bewertung_zeilen:
        pid = str(z.get("pair_id", "")).strip()
        m = merk.get(z.get("clip_id"), {})
        if pid not in gruppen:
            pfad_a, pfad_b = str(m.get("track_a", "")), str(m.get("track_b", ""))
            ia, ib = infos.get(pfad_a.lower(), {}), infos.get(pfad_b.lower(), {})
            gruppen[pid] = {
                "pair_id": pid, "track_a": Path(pfad_a).name, "track_b": Path(pfad_b).name,
                "bpm_a": ia.get("bpm") or m.get("bpm_a", ""), "bpm_b": ib.get("bpm") or m.get("bpm_b", ""),
                "genre_a": ia.get("genre") or m.get("genre_a", ""),
                "genre_b": ib.get("genre") or m.get("genre_b", ""),
                "key_a": ia.get("key") or m.get("key_a", ""), "key_b": ib.get("key") or m.get("key_b", ""),
                "clips": [],
            }
        werte = {
            "clip_id": z.get("clip_id", ""), "clip": str(m.get("clip", "")),
            "note": str(z.get("note", "")).strip(), "gewaehlt": str(z.get("gewaehlt", "")).strip(),
            "track_note": str(z.get("track_note", "")).strip(),
            "technik_note": str(z.get("technik_note", "")).strip(),
            "gesamt_note": str(z.get("gesamt_note", "")).strip(),
            "crossfade_sek": str(m.get("crossfade_sek", "")).strip(),
        }
        felder = DREINOTEN_ANZEIGE_FELDER if ist_dreinotensatz(bewertung_zeilen) else KANDIDAT_ANZEIGE_FELDER
        gruppen[pid]["clips"].append({k: werte[k] for k in felder})
    for pid, g in gruppen.items():
        folge = reihenfolge.get(pid, {}).get("clips")
        if folge:
            rang = {cid: i for i, cid in enumerate(folge)}
            g["clips"].sort(key=lambda c: rang.get(c["clip_id"], len(rang)))
    return list(gruppen.values())


# ===========================================================================
# Dateizugriff
# ===========================================================================

def lade_track_infos(db_pfad: str | None = None) -> dict:
    """Liest BPM, Genre und Key der analysierten Tracks aus dem Cache.

    Diese Angaben stehen nicht in merkmale.csv — dort sind `bpm` und `genre`
    die Faktor-Punktzahlen des Scorings, nicht die Werte selbst. Faellt der
    Cache aus, bleibt die Anzeige leer statt den Hoertest zu blockieren.
    """
    try:
        from tools.rate_transitions import lade_tracks_aus_cache, loese_genre_auf
    except Exception as exc:  # noqa: BLE001 - Anzeige ist Beiwerk
        print(f"Hinweis: BPM/Genre nicht verfuegbar ({exc})")
        return {}
    try:
        tracks = lade_tracks_aus_cache(db_pfad)
    except Exception as exc:  # noqa: BLE001 - Anzeige ist Beiwerk
        print(f"Hinweis: BPM/Genre nicht verfuegbar ({exc})")
        return {}
    infos = {}
    for track in tracks:
        infos[str(track.filePath).lower()] = {
            "bpm": round(float(track.bpm), 1) if track.bpm else "",
            "genre": loese_genre_auf(track),
            # Camelot-Code, weil danach gemischt wird — nicht keyNote/keyMode.
            "key": str(getattr(track, "camelotCode", "") or ""),
        }
    return infos


def lies_csv(pfad: Path) -> list[dict]:
    if not pfad.exists():
        return []
    with pfad.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def bewertungsschema(pfad: Path) -> tuple[str, ...]:
  CSV_SCHREIB_LOCK.bind(pfad.parent)
  with pfad.open("r", encoding="utf-8-sig", newline="") as handle:
    return tuple(csv.DictReader(handle).fieldnames or ())


def schreibe_csv(pfad: Path, spalten, zeilen) -> None:
    """Schreibt eine CSV atomar, damit Leser nie eine Teildatei sehen."""
    pfad.parent.mkdir(parents=True, exist_ok=True)
    temp_pfad: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="", dir=pfad.parent,
            prefix=f".{pfad.name}.", suffix=".tmp", delete=False,
        ) as handle:
            temp_pfad = Path(handle.name)
            writer = csv.DictWriter(handle, fieldnames=list(spalten))
            writer.writeheader()
            writer.writerows(zeilen)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_pfad, pfad)
        temp_pfad = None
    finally:
        if temp_pfad is not None:
            try:
                temp_pfad.unlink()
            except FileNotFoundError:
                pass


def _bewertungswert_gueltig(value: object) -> bool:
    text = "" if value is None else str(value).strip()
    return text == "" or text in NOTEN_TEXT


def _sicherer_dramaturgie_clip(ordner: Path, relativer_pfad: object) -> Path:
    if not isinstance(relativer_pfad, str):
        raise ValueError("Clip-Pfad muss Text sein")
    pfad = Path(relativer_pfad)
    if (
        pfad.is_absolute() or pfad.suffix.casefold() != ".wav"
        or not pfad.parts or pfad.parts[0] != "clips"
        or any(teil in {"", ".", ".."} for teil in pfad.parts)
    ):
        raise ValueError("Dramaturgie-Clip-Pfad ist unsicher")
    ziel = (ordner / pfad).resolve()
    wurzel = (ordner / "clips").resolve()
    if wurzel not in ziel.parents:
        raise ValueError("Dramaturgie-Clip liegt ausserhalb des Satzes")
    return ziel


def _json_object_without_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Doppelter JSON-Schluessel: {key!r}")
        result[key] = value
    return result


def validiere_dramaturgie_satz(ordner: Path, *, pruefe_dateien: bool = True) -> dict:
    """Prueft Manifest, beide CSVs und ihre Referenzen fail-closed."""
    manifest_pfad = ordner / DRAMATURGIE_MANIFEST_NAME
    try:
        manifest = json.loads(
            manifest_pfad.read_text(encoding="utf-8"),
            object_pairs_hook=_json_object_without_duplicates,
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Dramaturgie-Manifest ist nicht lesbar") from exc
    top_keys = {
        "format_version", "contract", "app_version", "algorithm_build",
        "cache", "pool_hash", "ordered_pool_track_ids",
        "candidate_choice_hash", "variants",
    }
    if not isinstance(manifest, dict) or set(manifest) != top_keys:
        raise ValueError("Dramaturgie-Manifest hat kein exaktes Top-Level-Schema")
    version = manifest["format_version"]
    if type(version) is not int or version != DRAMATURGIE_MANIFEST_VERSION:
        raise ValueError("Dramaturgie-Manifestversion stimmt nicht")
    if manifest["contract"] != DRAMATURGIE_CONTRACT:
        raise ValueError("Dramaturgie-Vertrag stimmt nicht")
    if not isinstance(manifest["app_version"], str) or not manifest["app_version"]:
        raise ValueError("App-Version fehlt")
    build = manifest["algorithm_build"]
    cache = manifest["cache"]
    if not isinstance(build, dict) or set(build) != {"scheme", "files", "sha256"}:
        raise ValueError("Algorithmus-Bindung hat kein exaktes Schema")
    if not isinstance(cache, dict) or set(cache) != {"version", "size", "sha256"}:
        raise ValueError("Cache-Bindung hat kein exaktes Schema")
    for digest in (build.get("sha256"), cache.get("sha256"), manifest["pool_hash"], manifest["candidate_choice_hash"]):
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ValueError("Dramaturgie-Bindung enthaelt keinen SHA-256")
    pool = manifest["ordered_pool_track_ids"]
    if (
        not isinstance(pool, list) or len(pool) < 2
        or any(not isinstance(track_id, str) or re.fullmatch(r"[0-9a-f]{64}", track_id) is None for track_id in pool)
        or len(pool) != len(set(pool))
    ):
        raise ValueError("Dramaturgie-Pool ist ungueltig")
    pool_hash = hashlib.sha256(json.dumps(
        pool, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()
    if pool_hash != manifest["pool_hash"]:
        raise ValueError("Dramaturgie-Poolhash stimmt nicht")

    try:
        from hpg_core.playlist import TransitionPlan
        plan_keys = {feld.name for feld in fields(TransitionPlan)}
    except Exception as exc:  # noqa: BLE001 - ohne Produktionsschema kein Start
        raise ValueError("TransitionPlan-Schema ist nicht verfuegbar") from exc

    variants = manifest["variants"]
    if not isinstance(variants, list) or not variants:
        raise ValueError("Dramaturgie-Varianten fehlen")
    variant_ids: list[str] = []
    transition_ids: list[str] = []
    clip_pfade: list[str] = []
    strategien = set()
    for variante in variants:
        if not isinstance(variante, dict) or set(variante) != DRAMATURGIE_VARIANT_KEYS:
            raise ValueError("Dramaturgie-Variante hat kein exaktes Schema")
        variant_id = variante["variant_id"]
        if not isinstance(variant_id, str) or not variant_id:
            raise ValueError("Varianten-ID fehlt")
        variant_ids.append(variant_id)
        strategie = variante["canonical_strategy"]
        if strategie not in DRAMATURGIE_STRATEGIEN:
            raise ValueError("Unbekannte Dramaturgie-Strategie")
        strategien.add(strategie)
        if not isinstance(variante["variant_label"], str):
            raise ValueError("Variantenlabel ist ungueltig")
        for name in ("requested_parameters", "effective_strategy_parameters", "scoring_context"):
            if not isinstance(variante[name], dict):
                raise ValueError(f"{name} muss ein Objekt sein")
        if not isinstance(variante["overridden_parameters"], list):
            raise ValueError("overridden_parameters muss eine Liste sein")
        if variante["pool_hash"] != manifest["pool_hash"]:
            raise ValueError("Varianten-Poolhash weicht ab")
        ordered = variante["ordered_track_ids"]
        if (
            not isinstance(ordered, list) or len(ordered) != len(pool)
            or not all(isinstance(track_id, str) for track_id in ordered)
            or set(ordered) != set(pool)
        ):
            raise ValueError("Varianten-Playlist ist keine Pool-Permutation")
        transitions = variante["transitions"]
        if not isinstance(transitions, list) or not transitions:
            raise ValueError("Variante enthaelt keine Uebergaenge")
        vorige_index = -1
        for transition in transitions:
            if not isinstance(transition, dict) or set(transition) != DRAMATURGIE_TRANSITION_KEYS:
                raise ValueError("Dramaturgie-Uebergang hat kein exaktes Schema")
            transition_id = transition["transition_id"]
            index = transition["index"]
            if not isinstance(transition_id, str) or not transition_id:
                raise ValueError("Transition-ID fehlt")
            if type(index) is not int or index <= vorige_index or not 0 <= index < len(ordered) - 1:
                raise ValueError("Transition-Reihenfolge ist ungueltig")
            vorige_index = index
            if transition["from_track_id"] != ordered[index] or transition["to_track_id"] != ordered[index + 1]:
                raise ValueError("Transition-Trackreferenz stimmt nicht")
            if not isinstance(transition["plan"], dict) or set(transition["plan"]) != plan_keys:
                raise ValueError("TransitionPlan-Schema stimmt nicht")
            clip = transition["clip"]
            if not isinstance(clip, dict) or set(clip) != {"path", "sha256", "size_bytes"}:
                raise ValueError("Clip-Bindung hat kein exaktes Schema")
            ziel = _sicherer_dramaturgie_clip(ordner, clip["path"])
            if type(clip["size_bytes"]) is not int or clip["size_bytes"] <= 0:
                raise ValueError("Clip-Groesse ist ungueltig")
            if not isinstance(clip["sha256"], str) or re.fullmatch(r"[0-9a-f]{64}", clip["sha256"]) is None:
                raise ValueError("Clip-Hash ist ungueltig")
            if pruefe_dateien:
                if not ziel.is_file() or ziel.stat().st_size != clip["size_bytes"]:
                    raise ValueError("Dramaturgie-Clip fehlt oder hat falsche Groesse")
                if hashlib.sha256(ziel.read_bytes()).hexdigest() != clip["sha256"]:
                    raise ValueError("Dramaturgie-Clip-Hash stimmt nicht")
            transition_ids.append(transition_id)
            clip_pfade.append(clip["path"])
    if len(variant_ids) != len(set(variant_ids)) or len(transition_ids) != len(set(transition_ids)):
        raise ValueError("Dramaturgie-IDs sind nicht eindeutig")
    if strategien != set(DRAMATURGIE_STRATEGIEN):
        raise ValueError("Dramaturgie-Satz deckt nicht alle acht Strategien ab")

    transition_schema = bewertungsschema(ordner / "bewertung.csv")
    if transition_schema not in {
        BEWERTUNG_DREINOTEN_SPALTEN, BEWERTUNG_DREINOTEN_CLUSTER_SPALTEN,
    }:
        raise ValueError("Uebergangs-Bewertung hat falsches Schema")
    transition_rows = lies_csv(ordner / "bewertung.csv")
    if [row.get("pair_id") for row in transition_rows] != transition_ids:
        raise ValueError("Uebergangs-Bewertung ist nicht an das Manifest gebunden")
    if any(row.get("clip_id") != row.get("pair_id") for row in transition_rows):
        raise ValueError("pair_id und clip_id muessen transition_id entsprechen")
    for row in transition_rows:
        if set(row) != set(transition_schema):
            raise ValueError("Uebergangs-Bewertungszeile hat falsche Spalten")
        if any(not _bewertungswert_gueltig(row.get(name)) for name in ("track_note", "technik_note", "gesamt_note")):
            raise ValueError("Uebergangsnote ist ungueltig")
        if str(row.get("gewaehlt") or "") not in {"", "0", "1"}:
            raise ValueError("Gewinnerwert ist ungueltig")

    if bewertungsschema(ordner / "dramaturgie_bewertung.csv") != DRAMATURGIE_BEWERTUNG_SPALTEN:
        raise ValueError("Dramaturgie-Bewertung hat falsches Schema")
    dramaturgie_rows = lies_csv(ordner / "dramaturgie_bewertung.csv")
    if [row.get("variant_id") for row in dramaturgie_rows] != variant_ids:
        raise ValueError("Dramaturgie-Bewertung ist nicht an das Manifest gebunden")
    for row in dramaturgie_rows:
        if set(row) != set(DRAMATURGIE_BEWERTUNG_SPALTEN):
            raise ValueError("Dramaturgie-Bewertungszeile hat falsche Spalten")
        if any(not _bewertungswert_gueltig(row.get(name)) for name in (
            "dramaturgie_gesamt", "energieverlauf", "peak_platzierung", "kohaerenz"
        )):
            raise ValueError("Dramaturgienote ist ungueltig")

    if pruefe_dateien:
        vorhanden = sorted(
            path.relative_to(ordner).as_posix()
            for path in (ordner / "clips").rglob("*.wav")
        )
        if vorhanden != sorted(clip_pfade):
            raise ValueError("Clip-Verzeichnis stimmt nicht exakt mit Manifest")
    return manifest


def lade_dramaturgie_daten(ordner: Path, manifest: dict) -> list[dict]:
    transition_rows = {
        row["pair_id"]: row for row in lies_csv(ordner / "bewertung.csv")
    }
    dramaturgie_rows = {
        row["variant_id"]: row for row in lies_csv(ordner / "dramaturgie_bewertung.csv")
    }
    result = []
    for variante in manifest["variants"]:
        sequence_rating = dramaturgie_rows[variante["variant_id"]]
        transitions = []
        for transition in variante["transitions"]:
            rating = transition_rows[transition["transition_id"]]
            transitions.append({
                "transition_id": transition["transition_id"],
                "index": transition["index"],
                "clip": "/" + transition["clip"]["path"],
                "transition_type": transition["plan"].get("transition_type", ""),
                "overlap": transition["plan"].get("overlap", ""),
                "track_note": rating["track_note"],
                "technik_note": rating["technik_note"],
                "gesamt_note": rating["gesamt_note"],
            })
        result.append({
            "variant_id": variante["variant_id"],
            "strategy": variante["canonical_strategy"],
            "label": variante["variant_label"],
            "parameters": variante["effective_strategy_parameters"],
            "overridden_parameters": variante["overridden_parameters"],
            "ratings": {name: sequence_rating[name] for name in (
                "dramaturgie_gesamt", "energieverlauf", "peak_platzierung", "kohaerenz"
            )},
            "transitions": transitions,
        })
    return result


# ===========================================================================
# Seite
# ===========================================================================

_BROWSER_TRANSPORT = """
const sitzung = '__SESSION__';
const sitzungsSuffix = sitzung ? '?session=' + sitzung : '';
let warteschlange = Promise.resolve();
let ausstehend = 0;

function speicherStatus(text) {
  const feld = document.getElementById('fuss') || document.getElementById('status');
  feld.textContent = text;
}

async function ladeDaten(pfad) {
  try {
    const antwort = await fetch(pfad + sitzungsSuffix);
    if (antwort.ok === false) throw new Error();
    return await antwort.json();
  } catch (fehler) {
    speicherStatus('Hörtest nicht verfügbar. Seite neu laden.');
    throw fehler;
  }
}

// Pro Seite nur eine offene Änderung. Die Startkennung bleibt auch bei
// Wiederverwendung desselben Ports fest an das geladene Dokument gebunden.
function sende(pfad, koerper) {
  ausstehend++;
  speicherStatus('Speicherung ausstehend …');
  const ergebnis = warteschlange.then(async () => {
    try {
      const antwort = await fetch(pfad, {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-HPG-Session': sitzung},
        body: JSON.stringify(koerper)
      });
      if (!antwort.ok) {
        speicherStatus(antwort.status === 409
          ? 'Hörtest gewechselt. Nicht gespeichert. Seite neu laden.'
          : 'Speichern fehlgeschlagen: ' + antwort.status);
        return false;
      }
      return true;
    } catch (fehler) {
      speicherStatus('Speicherstand unklar. Verbindung prüfen und Seite neu laden.');
      throw fehler;
    } finally {
      ausstehend--;
    }
  });
  warteschlange = ergebnis.catch(() => {});
  return ergebnis;
}
"""


SEITE = """<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<title>HPG Hoertest</title>
<style>
  :root { color-scheme: dark; }
  body { background:#0f1420; color:#e6e9f0; font:15px/1.5 system-ui,sans-serif;
         margin:0; padding:24px 16px 96px; }
  h1 { font-size:20px; margin:0 0 4px; }
  .hinweis { color:#8b93a7; margin:0 0 24px; }
  .clip { background:#161d2e; border:1px solid #232c42; border-radius:10px;
          padding:14px 16px; margin:0 auto 14px; max-width:820px; }
  .clip.fertig { border-color:#3b6b4a; }
  .clip.aktiv { box-shadow:0 0 0 2px #c8a02e; }
  .kopf { display:flex; justify-content:space-between; gap:12px;
          align-items:baseline; margin-bottom:8px; }
  .id { font-weight:600; }
  .meta { color:#8b93a7; font-size:13px; }
  .filter { position:sticky; top:0; z-index:5; display:flex; flex-wrap:wrap;
            gap:8px; max-width:820px; margin:0 auto 16px; padding:10px 0;
            background:#0f1420; }
  .reiter { padding:7px 12px; font-size:14px; cursor:pointer; color:#c8cede;
            background:#161d2e; border:1px solid #2c3855; border-radius:20px; }
  .reiter:hover { background:#27334f; }
  .reiter.aktiv { background:#c8a02e; color:#101010; font-weight:700;
                  border-color:#c8a02e; }
  .reiter.durch { border-color:#3b6b4a; }
  .reiter .zahl { opacity:0.65; font-size:12px; }
  .spur { position:relative; height:26px; margin:2px 0 4px; border-radius:5px;
          background:#10182a; border:1px solid #2c3855; cursor:pointer;
          overflow:hidden; }
  .mix { position:absolute; top:0; bottom:0;
         background:linear-gradient(90deg,#c8a02e33,#c8a02e66,#c8a02e33);
         border-left:2px solid #c8a02e; border-right:2px solid #c8a02e; }
  .marke-a, .marke-b { position:absolute; top:0; bottom:0; display:flex;
                       align-items:center; padding:0 7px; font-size:11px;
                       font-weight:700; color:#8b93a7; }
  .marke-a { left:0; justify-content:flex-end; }
  .marke-b { right:0; }
  .nadel { position:absolute; top:0; bottom:0; width:2px; background:#e6e9f0;
           display:none; }
  .spurtext { color:#8b93a7; font-size:12px; margin-bottom:10px; }
  .fakten { display:flex; flex-wrap:wrap; gap:6px; margin-bottom:8px; }
  .marke { background:#1d2740; border:1px solid #2c3855; border-radius:5px;
           padding:2px 8px; font-size:12px; color:#c8cede; }
  .titel { color:#a8b0c4; font-size:13px; margin-bottom:8px;
           overflow-wrap:anywhere; }
  audio { width:100%; margin-bottom:10px; }
  .noten { display:flex; gap:8px; }
  .noten button { flex:1; padding:9px 0; font-size:15px; cursor:pointer;
                  background:#1d2740; color:#e6e9f0; border:1px solid #2c3855;
                  border-radius:7px; }
  .noten button:hover { background:#27334f; }
  .noten button.aktiv { background:#c8a02e; color:#101010; font-weight:700;
                        border-color:#c8a02e; }
  .fuss { position:fixed; left:0; right:0; bottom:0; padding:10px 16px;
          background:#0b0f19; border-top:1px solid #232c42; color:#8b93a7; }
</style>
</head>
<body>
<h1>HPG Hoertest</h1>
<p class="hinweis">1 = geht gar nicht, 5 = sehr gut. Jede Note wird sofort in
bewertung.csv geschrieben. Tasten: <b>1</b>&ndash;<b>5</b> bewerten,
<b>Pfeil hoch/runter</b> wechselt den Clip, <b>Leertaste</b> spielt ihn ab.</p>
<div id="filter" class="filter"></div>
<div id="liste"></div>
<div class="fuss" id="fuss">lade ...</div>
<script>
const NACHLAUF = __NACHLAUF__;  // Sekunden Track B hinter der Blende
let daten = [];        // alle Clips, wie vom Server geliefert
let sichtbar = [];     // die aktuell gefilterte Teilmenge
let filter = 'alle';   // Genre-Filter, 'alle' = ohne Einschraenkung
let aktuell = 0;       // Index in sichtbar, nicht in daten

// Ein Uebergang hat zwei Genres. Er zaehlt zu beiden, sonst faellt jeder
// Genrewechsel (Progressive -> Techno) aus beiden Gruppen heraus.
function passt(z) {
  return filter === 'alle' || z.genre_a === filter || z.genre_b === filter;
}

function genreListe() {
  const zaehler = new Map();
  for (const z of daten) {
    for (const g of new Set([z.genre_a, z.genre_b])) {
      if (g) zaehler.set(g, (zaehler.get(g) || 0) + 1);
    }
  }
  return [...zaehler.entries()].sort((a, b) => b[1] - a[1]);
}

function zeichneFilter() {
  const leiste = document.getElementById('filter');
  leiste.innerHTML = '';
  const eintraege = [['alle', daten.length], ...genreListe()];
  for (const [name, anzahl] of eintraege) {
    const menge = name === 'alle' ? daten : daten.filter(
      z => z.genre_a === name || z.genre_b === name);
    const fertig = menge.filter(z => z.bewertung).length;
    const b = document.createElement('button');
    b.className = 'reiter' + (filter === name ? ' aktiv' : '')
                           + (fertig === anzahl ? ' durch' : '');
    b.innerHTML = (name === 'alle' ? 'Alle' : name)
      + ' <span class="zahl">' + fertig + '/' + anzahl + '</span>';
    b.onclick = () => { filter = name; aktuell = 0; zeichne(); window.scrollTo(0, 0); };
    leiste.appendChild(b);
  }
}

function zeichne() {
  zeichneFilter();
  sichtbar = daten.filter(passt);
  const liste = document.getElementById('liste');
  liste.innerHTML = '';
  sichtbar.forEach((z, i) => {
    const box = document.createElement('div');
    box.className = 'clip' + (z.bewertung ? ' fertig' : '')
                           + (i === aktuell ? ' aktiv' : '');
    const dauer = z.crossfade_sek ? z.crossfade_sek + ' s Blende' : '';
    const tempo = (z.bpm_a && z.bpm_b)
      ? z.bpm_a + ' &rarr; ' + z.bpm_b + ' BPM'
      : '';
    const stil = (z.genre_a || z.genre_b)
      ? (z.genre_a === z.genre_b ? z.genre_a : z.genre_a + ' &rarr; ' + z.genre_b)
      : '';
    const tonart = (z.key_a && z.key_b) ? z.key_a + ' &rarr; ' + z.key_b : '';
    box.innerHTML =
      '<div class="kopf"><span class="id">' + z.pair_id + '</span>' +
      '<span class="meta">' + dauer + '</span></div>' +
      '<div class="fakten">' +
        (tempo ? '<span class="marke">' + tempo + '</span>' : '') +
        (stil ? '<span class="marke">' + stil + '</span>' : '') +
        (tonart ? '<span class="marke">' + tonart + '</span>' : '') +
      '</div>' +
      '<div class="titel">' + z.track_a + '<br>&rarr; ' + z.track_b + '</div>' +
      '<audio controls preload="metadata" src="/' + z.clip + sitzungsSuffix + '"></audio>' +
      '<div class="spur" title="Klicken springt an die Stelle">' +
        '<div class="mix"></div>' +
        '<div class="marke-a">A</div><div class="marke-b">B</div>' +
        '<div class="nadel"></div>' +
      '</div>' +
      '<div class="spurtext"></div>';
    const audio = box.querySelector('audio');
    const spur = box.querySelector('.spur');
    audio.addEventListener('loadedmetadata', () => zeichneSpur(box, z, audio));
    audio.addEventListener('timeupdate', () => {
      const nadel = box.querySelector('.nadel');
      nadel.style.left = (100 * audio.currentTime / audio.duration) + '%';
      nadel.style.display = 'block';
    });
    spur.addEventListener('click', ev => {
      if (!audio.duration) return;
      const kasten = spur.getBoundingClientRect();
      audio.currentTime = audio.duration * (ev.clientX - kasten.left) / kasten.width;
    });

    const noten = document.createElement('div');
    noten.className = 'noten';
    for (const n of __NOTES__) {
      const b = document.createElement('button');
      b.textContent = n;
      if (String(z.bewertung) === String(n)) b.className = 'aktiv';
      b.onclick = () => setze(z.pair_id, n);
      noten.appendChild(b);
    }
    box.appendChild(noten);
    box.onclick = () => { aktuell = i; markiere(); };
    liste.appendChild(box);
  });
  zaehleFuss();
}

function zaehleFuss() {
  if (ausstehend) return;
  const fertigAlle = daten.filter(z => z.bewertung).length;
  const fertigHier = sichtbar.filter(z => z.bewertung).length;
  const teil = filter === 'alle' ? ''
    : filter + ': ' + fertigHier + ' von ' + sichtbar.length + '   |   ';
  document.getElementById('fuss').textContent =
    teil + 'gesamt ' + fertigAlle + ' von ' + daten.length + ' bewertet';
}

// Der Clip ist [Vorlauf A | Blende | Nachlauf B]. Die Blendenlaenge kommt aus
// merkmale.csv, der Nachlauf ist fest; der Vorlauf ergibt sich als Rest, weil
// der Renderer ihn kuerzt, wenn der Mix-Out nah am Trackanfang liegt.
function zeichneSpur(box, z, audio) {
  const dauer = audio.duration;
  const blende = parseFloat(z.crossfade_sek);
  if (!dauer || !isFinite(dauer) || !blende) return;
  const vorlauf = Math.max(0, dauer - blende - NACHLAUF);
  const start = 100 * vorlauf / dauer;
  const breite = 100 * blende / dauer;
  const mix = box.querySelector('.mix');
  mix.style.left = start + '%';
  mix.style.width = breite + '%';
  box.querySelector('.marke-a').style.right = (100 - start) + '%';
  box.querySelector('.marke-b').style.left = (start + breite) + '%';
  box.querySelector('.spurtext').textContent =
    'nur A bis ' + zeit(vorlauf) + '   |   Mix ' + zeit(vorlauf) + '–'
    + zeit(vorlauf + blende) + ' (' + blende.toFixed(1) + ' s)   |   nur B ab '
    + zeit(vorlauf + blende);
}

function zeit(s) {
  const m = Math.floor(s / 60);
  const r = Math.round(s % 60);
  return m + ':' + String(r).padStart(2, '0');
}

function markiere() {
  document.querySelectorAll('.clip').forEach((el, i) =>
    el.classList.toggle('aktiv', i === aktuell));
  const box = document.querySelectorAll('.clip')[aktuell];
  if (box) box.scrollIntoView({block: 'nearest'});
}

document.addEventListener('keydown', e => {
  if (__NOTES__.map(String).includes(e.key) && sichtbar[aktuell]) {
    setze(sichtbar[aktuell].pair_id, Number(e.key));
    e.preventDefault();
  } else if (e.key === 'ArrowDown') {
    aktuell = Math.min(sichtbar.length - 1, aktuell + 1); markiere(); e.preventDefault();
  } else if (e.key === 'ArrowUp') {
    aktuell = Math.max(0, aktuell - 1); markiere(); e.preventDefault();
  } else if (e.key === ' ') {
    const audio = document.querySelectorAll('.clip audio')[aktuell];
    if (audio) { audio.paused ? audio.play() : audio.pause(); }
    e.preventDefault();
  }
});

async function setze(pairId, note) {
  if (!await sende('/note', {pair_id: pairId, note: note})) return;
  // Nicht neu zeichnen: ein Neuaufbau wuerde das <audio>-Element ersetzen und
  // damit die laufende Wiedergabe abbrechen. Nur die betroffene Karte anfassen.
  const z = daten.find(x => x.pair_id === pairId);
  if (z) z.bewertung = String(note);
  const i = sichtbar.findIndex(x => x.pair_id === pairId);
  if (i < 0) { zeichneFilter(); zaehleFuss(); return; }
  const box = document.querySelectorAll('.clip')[i];
  box.classList.add('fertig');
  box.querySelectorAll('.noten button').forEach((b, k) =>
    b.classList.toggle('aktiv', k + 1 === note));
  zeichneFilter();
  zaehleFuss();
}

async function laden() {
  daten = await ladeDaten('/daten');
  zeichne();
}
laden();
</script>
</body>
</html>
"""


# Seite fuer den Kandidatenmodus: EIN Paar je Ansicht, alle Clips des Paars in
# der gespeicherten (zufaelligen) Reihenfolge. Einzelclips erhalten nur eine
# Note; bei mehreren Clips gibt es genau einen Sieger oder "kein bester".
# Note 1 kann nie Sieger sein. Kein Score/Schema/Teilwert wird gezeigt.
SEITE_KANDIDATEN = """<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<title>HPG Hoertest — Kandidaten</title>
<style>
  :root { color-scheme: dark; }
  body { background:#0f1420; color:#e6e9f0; font:15px/1.5 system-ui,sans-serif;
         margin:0; padding:24px 16px 96px; }
  h1 { font-size:20px; margin:0 0 4px; }
  .hinweis { color:#8b93a7; margin:0 0 16px; }
  .kopf { position:sticky; top:0; z-index:5; max-width:820px; margin:0 auto 14px;
          padding:10px 0; background:#0f1420; border-bottom:1px solid #232c42; }
  .nav { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
  .nav button { padding:7px 12px; font-size:14px; cursor:pointer; color:#c8cede;
                background:#161d2e; border:1px solid #2c3855; border-radius:20px; }
  .nav button:hover { background:#27334f; }
  .nav .stand { color:#8b93a7; font-size:13px; margin-left:auto; }
  .fakten { display:flex; flex-wrap:wrap; gap:6px; margin:8px 0 0; }
  .marke { background:#1d2740; border:1px solid #2c3855; border-radius:5px;
           padding:2px 8px; font-size:12px; color:#c8cede; }
  .titel { color:#a8b0c4; font-size:13px; margin-top:6px; overflow-wrap:anywhere; }
  .clip { background:#161d2e; border:1px solid #232c42; border-radius:10px;
          padding:14px 16px; margin:0 auto 14px; max-width:820px; }
  .clip.fertig { border-color:#3b6b4a; }
  .clip.aktiv { box-shadow:0 0 0 2px #c8a02e; }
  .clip.bester { border-color:#c8a02e; }
  .clipkopf { display:flex; justify-content:space-between; gap:12px;
              align-items:baseline; margin-bottom:8px; }
  .id { font-weight:600; }
  .meta { color:#8b93a7; font-size:13px; }
  .spur { position:relative; height:26px; margin:2px 0 4px; border-radius:5px;
          background:#10182a; border:1px solid #2c3855; cursor:pointer; overflow:hidden; }
  .mix { position:absolute; top:0; bottom:0; display:grid;
         grid-template-columns:repeat(3,1fr); overflow:hidden;
         border-left:2px solid #38bdf8; border-right:2px solid #f472b6; }
  .mixphase { display:flex; align-items:center; justify-content:center;
              color:#08111d; font-size:10px; font-weight:800;
              text-shadow:0 1px 1px #ffffff55; }
  .mixanfang { background:#38bdf8; }
  .mixmitte { background:#facc15; }
  .mixende { background:#f472b6; }
  .marke-a, .marke-b { position:absolute; top:0; bottom:0; display:flex;
                       align-items:center; padding:0 7px; font-size:11px;
                       font-weight:700; color:#8b93a7; }
  .marke-a { left:0; justify-content:flex-end; }
  .marke-b { right:0; }
  .nadel { position:absolute; top:0; bottom:0; width:2px; background:#e6e9f0; display:none; }
  .spurtext { color:#8b93a7; font-size:12px; margin-bottom:10px; }
  audio { width:100%; margin-bottom:10px; }
  .noten { display:flex; gap:8px; align-items:stretch; }
  .noten button { flex:1; padding:9px 0; font-size:15px; cursor:pointer;
                  background:#1d2740; color:#e6e9f0; border:1px solid #2c3855; border-radius:7px; }
  .noten button:hover { background:#27334f; }
  .noten button.aktiv { background:#c8a02e; color:#101010; font-weight:700; border-color:#c8a02e; }
  .noten button.wahl { flex:1.6; }
  .noten button.wahl.aktiv { background:#3b6b4a; color:#e6e9f0; border-color:#3b6b4a; }
  .fuss { position:fixed; left:0; right:0; bottom:0; padding:10px 16px;
          background:#0b0f19; border-top:1px solid #232c42; color:#8b93a7; }
</style>
</head>
<body>
<h1>HPG Hoertest — Kandidaten</h1>
<p class="hinweis">__ANLEITUNG__</p>
<div class="kopf" id="kopf"></div>
<div id="liste"></div>
<div class="fuss" id="fuss">lade ...</div>
<script>
const NACHLAUF = __NACHLAUF__;  // Sekunden Track B hinter der Blende
const DREINOTEN = __DREINOTEN__;
let paare = [];     // Gruppen vom Server, Clips bereits in gespeicherter Reihenfolge
let pi = 0;         // Index des angezeigten Paars
let aktuell = 0;    // Index des aktiven Clips im Paar

function paarAusUrl() {
  const m = new URLSearchParams(location.search).get('pair');
  const i = paare.findIndex(p => p.pair_id === m);
  return i >= 0 ? i : 0;
}

function fertig(p) {
  const notenFertig = p.clips.every(c => DREINOTEN
    ? c.track_note && c.technik_note && c.gesamt_note : c.note);
  if (DREINOTEN) return notenFertig;
  if (p.clips.length === 1) return notenFertig;
  return notenFertig && (p.clips.some(c => c.gewaehlt === '1') ||
                         p.clips.some(c => c.gewaehlt === '0'));
}

function zeichneKopf() {
  const p = paare[pi];
  const kopf = document.getElementById('kopf');
  const tempo = (p.bpm_a && p.bpm_b) ? p.bpm_a + ' &rarr; ' + p.bpm_b + ' BPM' : '';
  const stil = (p.genre_a || p.genre_b)
    ? (p.genre_a === p.genre_b ? p.genre_a : p.genre_a + ' &rarr; ' + p.genre_b) : '';
  const tonart = (p.key_a && p.key_b) ? p.key_a + ' &rarr; ' + p.key_b : '';
  const n_fertig = paare.filter(fertig).length;
  kopf.innerHTML =
    '<div class="nav">' +
      '<button id="zurueck">&larr; Paar</button>' +
      '<button id="weiter">Paar &rarr;</button>' +
      '<span class="stand">Paar ' + (pi + 1) + ' von ' + paare.length +
      '   |   ' + n_fertig + ' vollstaendig</span>' +
    '</div>' +
    '<div class="fakten">' +
      '<span class="marke">' + p.pair_id + '</span>' +
      (tempo ? '<span class="marke">' + tempo + '</span>' : '') +
      (stil ? '<span class="marke">' + stil + '</span>' : '') +
      (tonart ? '<span class="marke">' + tonart + '</span>' : '') +
      '<span class="marke">' + p.clips.length + ' Kandidaten</span>' +
    '</div>' +
    '<div class="titel">' + p.track_a + '<br>&rarr; ' + p.track_b + '</div>';
  document.getElementById('zurueck').onclick = () => wechsle(-1);
  document.getElementById('weiter').onclick = () => wechsle(1);
}

function zeichne() {
  if (!paare.length) { document.getElementById('fuss').textContent = 'keine Paare'; return; }
  zeichneKopf();
  const p = paare[pi];
  const liste = document.getElementById('liste');
  liste.innerHTML = '';
  p.clips.forEach((c, i) => {
    const box = document.createElement('div');
    const clipFertig = DREINOTEN
      ? c.track_note && c.technik_note && c.gesamt_note : c.note;
    box.className = 'clip' + (clipFertig ? ' fertig' : '') + (c.gewaehlt === '1' ? ' bester' : '')
                           + (i === aktuell ? ' aktiv' : '');
    const dauer = c.crossfade_sek ? c.crossfade_sek + ' s Blende' : '';
    box.innerHTML =
      '<div class="clipkopf"><span class="id">Kandidat ' + (i + 1) + '</span>' +
      '<span class="meta">' + dauer + '</span></div>' +
      '<audio controls preload="metadata" src="/' + c.clip + sitzungsSuffix + '"></audio>' +
      '<div class="spur" title="Klicken springt an die Stelle">' +
        '<div class="mix"><span class="mixphase mixanfang">ANFANG</span>' +
          '<span class="mixphase mixmitte">MITTE</span>' +
          '<span class="mixphase mixende">ENDE</span></div>' +
        '<div class="marke-a">A</div><div class="marke-b">B</div>' +
        '<div class="nadel"></div></div>' +
      '<div class="spurtext"></div>';
    const audio = box.querySelector('audio');
    const spur = box.querySelector('.spur');
    audio.addEventListener('loadedmetadata', () => zeichneSpur(box, c, audio));
    audio.addEventListener('timeupdate', () => {
      const nadel = box.querySelector('.nadel');
      nadel.style.left = (100 * audio.currentTime / audio.duration) + '%';
      nadel.style.display = 'block';
    });
    spur.addEventListener('click', ev => {
      if (!audio.duration) return;
      const kasten = spur.getBoundingClientRect();
      audio.currentTime = audio.duration * (ev.clientX - kasten.left) / kasten.width;
    });
    const noten = document.createElement('div');
    noten.className = 'notenblock';
    const dimensionen = DREINOTEN
      ? [['track_note', 'Track passt'], ['technik_note', 'Technik'], ['gesamt_note', 'Gesamt']]
      : [['note', 'Note']];
    dimensionen.forEach(([feld, label]) => {
      const reihe = document.createElement('div'); reihe.className = 'noten';
      reihe.dataset.dimension = feld;
      const titel = document.createElement('span'); titel.textContent = label; titel.className = 'meta';
      reihe.appendChild(titel);
      for (const n of __NOTES__) {
        const b = document.createElement('button'); b.textContent = n;
        if (String(c[feld]) === String(n)) b.className = 'aktiv';
        b.onclick = () => setzeNote(p.pair_id, c.clip_id, n, feld);
        reihe.appendChild(b);
      }
      noten.appendChild(reihe);
    });
    if (p.clips.length > 1) {
      const w = document.createElement('button');
      w.textContent = 'bester';
      w.className = 'wahl' + (c.gewaehlt === '1' ? ' aktiv' : '');
      w.disabled = !DREINOTEN && Number(c.note || 0) < 2;
      w.onclick = () => setzeBester(p.pair_id, c.clip_id);
      noten.lastElementChild.appendChild(w);
    }
    box.appendChild(noten);
    box.onclick = () => { aktuell = i; markiere(); };
    liste.appendChild(box);
  });
  if (p.clips.length > 1) {
    const kein = document.createElement('button');
    kein.textContent = 'kein bester';
    kein.className = 'wahl' + (p.clips.some(c => c.gewaehlt === '0') ? ' aktiv' : '');
    kein.onclick = () => setzeKeinBester(p.pair_id);
    liste.appendChild(kein);
  }
  zaehleFuss();
}

function zaehleFuss() {
  if (ausstehend) return;
  const p = paare[pi];
  const noten = p.clips.filter(c => DREINOTEN
    ? c.track_note && c.technik_note && c.gesamt_note : c.note).length;
  const wahl = DREINOTEN ? 'Gewinnerwahl optional' : p.clips.length === 1 ? 'kein Vergleich erforderlich' :
    (p.clips.some(c => c.gewaehlt === '1') ? 'bester gewaehlt' :
     (p.clips.some(c => c.gewaehlt === '0') ? 'kein bester' : 'Entscheidung fehlt'));
  document.getElementById('fuss').textContent =
    'Paar ' + p.pair_id + ': ' + noten + ' von ' + p.clips.length + ' benotet, ' + wahl +
    '   |   gesamt ' + paare.filter(fertig).length + ' von ' + paare.length + ' Paaren vollstaendig';
}

function zeichneSpur(box, c, audio) {
  const dauer = audio.duration;
  const blende = parseFloat(c.crossfade_sek);
  if (!dauer || !isFinite(dauer) || !blende) return;
  const vorlauf = Math.max(0, dauer - blende - NACHLAUF);
  const start = 100 * vorlauf / dauer;
  const breite = 100 * blende / dauer;
  const mix = box.querySelector('.mix');
  mix.style.left = start + '%';
  mix.style.width = breite + '%';
  box.querySelector('.marke-a').style.right = (100 - start) + '%';
  box.querySelector('.marke-b').style.left = (start + breite) + '%';
  box.querySelector('.spurtext').textContent =
    'nur A bis ' + zeit(vorlauf) + '   |   Mix ' + zeit(vorlauf) + '–' + zeit(vorlauf + blende) +
    ' (' + blende.toFixed(1) + ' s)   |   nur B ab ' + zeit(vorlauf + blende);
}

function zeit(s) {
  const m = Math.floor(s / 60);
  const r = Math.round(s % 60);
  return m + ':' + String(r).padStart(2, '0');
}

function markiere() {
  document.querySelectorAll('.clip').forEach((el, i) => el.classList.toggle('aktiv', i === aktuell));
  const box = document.querySelectorAll('.clip')[aktuell];
  if (box) box.scrollIntoView({block: 'nearest'});
}

function wechsle(schritt) {
  pi = Math.max(0, Math.min(paare.length - 1, pi + schritt));
  aktuell = 0;
  history.replaceState(null, '', '?pair=' + paare[pi].pair_id);
  zeichne();
  window.scrollTo(0, 0);
}

document.addEventListener('keydown', e => {
  const p = paare[pi];
  if (!p) return;
  if (!DREINOTEN && __NOTES__.map(String).includes(e.key) && p.clips[aktuell]) {
    setzeNote(p.pair_id, p.clips[aktuell].clip_id, Number(e.key)); e.preventDefault();
  } else if ((e.key === 'b' || e.key === 'B') && p.clips[aktuell]) {
    setzeBester(p.pair_id, p.clips[aktuell].clip_id); e.preventDefault();
  } else if (e.key === 'ArrowDown') {
    aktuell = Math.min(p.clips.length - 1, aktuell + 1); markiere(); e.preventDefault();
  } else if (e.key === 'ArrowUp') {
    aktuell = Math.max(0, aktuell - 1); markiere(); e.preventDefault();
  } else if (e.key === 'PageDown') { wechsle(1); e.preventDefault();
  } else if (e.key === 'PageUp') { wechsle(-1); e.preventDefault();
  } else if (e.key === ' ') {
    const audio = document.querySelectorAll('.clip audio')[aktuell];
    if (audio) { audio.paused ? audio.play() : audio.pause(); }
    e.preventDefault();
  }
});

async function setzeNote(pairId, clipId, note, dimension='note') {
  if (!await sende('/note', {pair_id: pairId, clip_id: clipId, dimension: dimension, note: note})) return;
  const p = paare.find(x => x.pair_id === pairId);
  const i = p.clips.findIndex(c => c.clip_id === clipId);
  if (i < 0) return;
  p.clips[i][dimension] = String(note);
  if (!DREINOTEN && p.clips[i].gewaehlt === '1' && note === 1) {
    p.clips.forEach(c => { c.gewaehlt = ''; });
  }
  if (p !== paare[pi]) { zeichneKopf(); zaehleFuss(); return; }  // Paar inzwischen gewechselt
  // Nur die Karte anfassen — ein Neuaufbau wuerde das <audio> ersetzen.
  const box = document.querySelectorAll('.clip')[i];
  box.classList.toggle('fertig', DREINOTEN
    ? Boolean(p.clips[i].track_note && p.clips[i].technik_note && p.clips[i].gesamt_note)
    : Boolean(p.clips[i].note));
  const reihe = Array.from(box.querySelectorAll('.noten'))
    .find(element => element.dataset.dimension === dimension);
  if (reihe) {
    reihe.querySelectorAll('button:not(.wahl)').forEach((button, index) => {
      button.classList.toggle('aktiv', index + 1 === note);
    });
  }
  const wahl = box.querySelector('button.wahl');
  if (wahl && !DREINOTEN) wahl.disabled = note < 2;
  if (!DREINOTEN && note === 1) {
    box.classList.remove('bester');
    if (wahl) wahl.classList.remove('aktiv');
  }
  zaehleFuss();
}

async function setzeBester(pairId, clipId) {
  const p = paare.find(x => x.pair_id === pairId);
  const clip = p.clips.find(c => c.clip_id === clipId);
  if (!clip || (!DREINOTEN && Number(clip.note || 0) < 2)) return;
  if (!await sende('/bester', {pair_id: pairId, clip_id: clipId})) return;
  p.clips.forEach(c => { c.gewaehlt = (c.clip_id === clipId) ? '1' : ''; });
  if (p === paare[pi]) document.querySelectorAll('.clip').forEach((box, k) => {
    const ist = p.clips[k].clip_id === clipId;
    box.classList.toggle('bester', ist);
    const wahl = box.querySelector('button.wahl');
    if (wahl) wahl.classList.toggle('aktiv', ist);
  });
  zeichneKopf(); zaehleFuss();
}

async function setzeKeinBester(pairId) {
  if (!await sende('/bester', {pair_id: pairId, clip_id: ''})) return;
  const p = paare.find(x => x.pair_id === pairId);
  p.clips.forEach(c => { c.gewaehlt = '0'; });
  if (p === paare[pi]) { zeichne(); return; }
  zeichneKopf(); zaehleFuss();
}

async function laden() {
  paare = await ladeDaten('/daten');
  pi = paarAusUrl();
  zeichne();
}
laden();
</script>
</body>
</html>
"""


SEITE_DRAMATURGIE = """<!doctype html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>HPG Dramaturgie-Hörtest</title><style>
:root{color-scheme:dark}body{font:16px system-ui;background:#0d1422;color:#edf3ff;margin:0;padding:18px;max-width:1050px}button{color:#fff;background:#1b2945;border:1px solid #40547a;border-radius:9px;padding:9px 14px;margin:3px}.aktiv{background:#146b48;border-color:#42e09a}.kopf{display:flex;gap:8px;align-items:center;flex-wrap:wrap}.karte{border:2px solid #d6a917;border-radius:14px;padding:16px;margin:14px 0;background:#111a2c}.transition{border-top:1px solid #34425d;padding:14px 0}.transition audio{width:100%}.noten{display:grid;grid-template-columns:150px repeat(5,1fr);align-items:center;gap:4px}.parameter{font-family:ui-monospace,monospace;color:#b7c7e6;white-space:pre-wrap}.fortschritt{margin-left:auto;color:#b7c7e6}.sequenz{background:#9d6d00;border-color:#ffc928;font-weight:700}@media(max-width:650px){.noten{grid-template-columns:90px repeat(5,1fr)}button{padding:8px}.fortschritt{width:100%}}
</style></head><body>
<h1>HPG Hörtest — Playlist und Übergänge</h1>
<p>Oben bewertest du die ganze Playlist-Dramaturgie. Darunter bewertest du jeden Übergang getrennt. „Sequenz abspielen“ spielt die Ausschnitte exakt in Playlist-Reihenfolge.</p>
<div class="kopf"><button onclick="wechsel(-1)">← Variante</button><button onclick="wechsel(1)">Variante →</button><button class="sequenz" onclick="sequenzStart()">▶ Sequenz abspielen</button><span id="status" class="fortschritt"></span></div>
<div id="inhalt"></div>
<script>
let varianten=[],vi=0,spielIndex=-1;
const dimensionen=[['dramaturgie_gesamt','Dramaturgie gesamt'],['energieverlauf','Energieverlauf'],['peak_platzierung','Peak-Platzierung'],['kohaerenz','Kohärenz']];
const transitionDims=[['track_note','Track-Passung'],['technik_note','Technik'],['gesamt_note','Gesamt']];
function esc(x){return String(x).replace(/[&<>\"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
function notenZeile(label,wert,fn){let s='<div>'+esc(label)+'</div>';for(const n of __NOTES__)s+=`<button class="${String(wert)===String(n)?'aktiv':''}" onclick="${fn}(${n})">${n}</button>`;return s;}
function zeichne(){const v=varianten[vi];if(!v)return;history.replaceState(null,'','?variant='+(vi+1));document.getElementById('status').textContent=`Variante ${vi+1} von ${varianten.length}`;let html=`<section class="karte"><h2>${esc(v.strategy)} — ${esc(v.label)}</h2><div class="parameter">${esc(JSON.stringify(v.parameters,null,2))}</div><h3>Ganze Playlist bewerten</h3><div class="noten">`;for(const [d,l] of dimensionen)html+=notenZeile(l,v.ratings[d],`sequenzNote.bind(null,'${d}')`);html+='</div>';
v.transitions.forEach((t,i)=>{html+=`<div class="transition"><b>Übergang ${i+1}</b> · Playlist-Kante ${t.index+1} · ${esc(t.transition_type)} · ${esc(t.overlap)} s Blende<audio id="audio-${i}" controls preload="metadata" src="${esc(t.clip + sitzungsSuffix)}"></audio><div class="noten">`;for(const [d,l] of transitionDims)html+=notenZeile(l,t[d],`transitionNote.bind(null,'${esc(t.transition_id)}','${d}')`);html+='</div></div>';});html+='</section>';document.getElementById('inhalt').innerHTML=html;}
async function sequenzNote(d,n){const v=varianten[vi];if(await sende('/dramaturgie-note',{variant_id:v.variant_id,dimension:d,note:n})){v.ratings[d]=String(n);zeichne();}}
async function transitionNote(id,d,n){const v=varianten[vi],t=v.transitions.find(x=>x.transition_id===id);if(await sende('/transition-note',{transition_id:id,dimension:d,note:n})){t[d]=String(n);zeichne();}}
function wechsel(delta){vi=Math.max(0,Math.min(varianten.length-1,vi+delta));spielIndex=-1;zeichne();}
function sequenzStart(){spielIndex=0;spieleNaechsten();}
function spieleNaechsten(){const v=varianten[vi];if(spielIndex<0||spielIndex>=v.transitions.length){spielIndex=-1;return}const a=document.getElementById('audio-'+spielIndex);a.onended=()=>{spielIndex++;spieleNaechsten()};a.play();}
async function laden(){varianten=await ladeDaten('/daten-dramaturgie');const q=Number(new URLSearchParams(location.search).get('variant')||1);vi=Math.max(0,Math.min(varianten.length-1,q-1));zeichne();}
document.addEventListener('keydown',e=>{if(e.key==='PageDown')wechsel(1);if(e.key==='PageUp')wechsel(-1);});laden();
</script></body></html>"""


SEITE, SEITE_KANDIDATEN, SEITE_DRAMATURGIE = (
    page.replace("<script>", "<script>" + _BROWSER_TRANSPORT).replace("__NOTES__", json.dumps(NOTES, separators=(",", ":")))
    for page in (SEITE, SEITE_KANDIDATEN, SEITE_DRAMATURGIE)
)


def _session_binding(folder, ratings):
    """Nur die Zuordnung binden. Neue Noten ändern die Sitzung nicht."""
    if (folder / "hearing_source_manifest.json").exists():
        return None
    def digest(name):
        path = folder / name
        return hashlib.sha256(path.read_bytes()).digest() if path.exists() else None

    return (
        tuple(ratings[0]) if ratings else (),
        tuple((r.get("pair_id"), r.get("clip_id"), r.get("clip")) for r in ratings),
        digest("merkmale.csv"),
        digest("reihenfolge.json"),
        digest(DRAMATURGIE_MANIFEST_NAME),
    )


def _read_order(folder):
    from hpg_core.hearing_ratings import _unique_json_object
    path = folder / "reihenfolge.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_json_object)


def _validated_candidates(folder):
    """Alte Browsersätze ohne Blindfolge verwenden die Reihenfolge der CSV."""
    from hpg_core.hearing_ratings import _clip, _metadata, _rows, load_session
    root = _metadata(folder)
    features = lies_csv(folder / "merkmale.csv")
    if (folder / "reihenfolge.json").exists():
        if load_session(folder)["mode"] not in ("kandidaten", "dreinoten"):
            raise ValueError("Kandidatenzuordnung während der Prüfung geändert")
        return features, _read_order(folder)

    # Der native Loader verlangt eine Blindfolge. Ohne sie bleiben dieselben
    # Anforderungen an eindeutige Paar-IDs, Merkmale und sichere WAV-Pfade.
    mode, _, rows, _ = _rows(root)
    schema = bewertungsschema(root / "merkmale.csv")
    if (mode not in ("kandidaten", "dreinoten") or len(set(schema)) != len(schema)
            or not {"pair_id", "clip_id", "clip"} <= set(schema)):
        raise ValueError("Kandidatenschema ungültig")
    remaining = {r["clip_id"]: r["pair_id"] for r in rows}
    for feature in features:
        cid = feature.get("clip_id")
        if (None in feature or None in feature.values() or cid not in remaining
                or feature["pair_id"] != remaining.pop(cid)
                or feature["clip"] != f"clips/{cid}.wav"):
            raise ValueError("Merkmale passen nicht zur Bewertung")
        _clip(root, feature["clip"])
    if remaining:
        raise ValueError("Merkmale fehlen")
    return features, {}


class HoertestHandler(BaseHTTPRequestHandler):
    """Bedient die Routen /, /noten, /daten, /reihenfolge, /clips/<name> (GET) und
    /note, /bester (POST). Alles andere ist 404."""

    ordner: Path = Path(".")
    track_infos: dict | None = {}
    track_cache: str | None = None
    _track_lock = threading.Lock()

    @classmethod
    def _track_infos(cls) -> dict:
        # Die Startprüfung benötigt keine Bibliotheksdaten. Erst /daten lädt sie.
        with cls._track_lock:
            if cls.track_infos is None:
                cls.track_infos = lade_track_infos(cls.track_cache)
            return cls.track_infos

    reihenfolge: dict = {}
    dramaturgie_manifest: dict | None = None
    launch_token: str | None = None
    # main() erstellt für jeden Start eine eigene Handlerklasse. Direkt
    # eingebettete Handler behalten den bisherigen Python-Transportvertrag.
    session_id: str | None = None
    session_binding: tuple | None = None
    candidate_features: list[dict] | None = None

    server_version = "HPG-Hoertest"

    def log_message(self, format, *args):  # noqa: A002 - Signatur der Basisklasse
        # Standardausgabe pro Datei-Request waere bei 160 Clips nur Laerm.
        pass

    # --- Hilfen ---------------------------------------------------------
    def _sende(self, status: int, typ: str, koerper: bytes) -> None:
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", typ)
        self.send_header("Content-Length", str(len(koerper)))
        if self.launch_token is not None:
            self.send_header("X-HPG-Launch-Token", self.launch_token)
        self.end_headers()
        self.wfile.write(koerper)

    def _page(self, template):
        page = template.replace("__SESSION__", self.session_id or "")
        self._sende(200, "text/html; charset=utf-8", page.encode("utf-8"))

    def _expired(self):
        self._sende(409, "text/plain; charset=utf-8",
                    b"Hoertest gewechselt. Seite neu laden.")

    def _bewertung_pfad(self) -> Path:
        return self.ordner / "bewertung.csv"

    def _kandidatenmodus(self) -> bool:
        return ist_kandidatensatz(lies_csv(self._bewertung_pfad()))

    def _dramaturgiemodus(self) -> bool:
        return self.dramaturgie_manifest is not None

    def _lies_json(self) -> dict | None:
        """Liest eine kleine JSON-Nutzlast oder sendet eine kontrollierte Antwort."""
        try:
            laenge = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            self._sende(400, "text/plain; charset=utf-8", b"ungueltige Laenge")
            return None
        if laenge < 0:
            self._sende(400, "text/plain; charset=utf-8", b"ungueltige Laenge")
            return None
        if laenge > MAX_POST_BYTES:
            self._sende(413, "text/plain; charset=utf-8", b"Nutzlast zu gross")
            return None
        try:
            daten = json.loads(
                self.rfile.read(laenge) or b"{}",
                object_pairs_hook=_json_object_without_duplicates,
            )
        except (ValueError, UnicodeDecodeError):
            self._sende(400, "text/plain; charset=utf-8", b"ungueltiges JSON")
            return None
        if not isinstance(daten, dict):
            self._sende(400, "text/plain; charset=utf-8", b"JSON-Objekt erwartet")
            return None
        return daten

    # --- Routen ---------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - Name der Basisklasse
        pfad, _, query = self.path.partition("?")
        if (self.session_id is not None
                and (pfad in ("/daten", "/daten-dramaturgie") or pfad.startswith("/clips/"))
                and query != "session=" + self.session_id):
            self._expired()
            return
        if pfad in ("/", "/index.html"):
            if self._dramaturgiemodus():
                self._page(SEITE_DRAMATURGIE)
                return
            try:
                bewertung = lies_csv(self._bewertung_pfad())
                kandidatenmodus = ist_kandidatensatz(bewertung)
            except (OSError, csv.Error):
                self._sende(500, "text/plain; charset=utf-8", b"CSV-Lesen fehlgeschlagen")
                return
            vorlage = SEITE_KANDIDATEN if kandidatenmodus else SEITE
            seite = vorlage.replace("__NACHLAUF__", repr(float(NACHLAUF_SEK)))
            dreinoten = ist_dreinotensatz(bewertung)
            seite = seite.replace("__DREINOTEN__", "true" if dreinoten else "false")
            if dreinoten:
                anleitung = (
                    "Jeden Clip getrennt mit <b>1–5</b> bewerten: "
                    "<b>Track-Passung</b>, <b>Übergangstechnik</b> und "
                    "<b>Gesamteindruck</b>. <b>Leertaste</b> spielt, "
                    "<b>Bild auf/ab</b> wechselt das Paar. Alles wird sofort gespeichert."
                )
            else:
                anleitung = (
                    "Gleiches Paar, andere Mixpunkte. Jeden Clip mit <b>1–5</b> "
                    "benoten <b>und</b> den besten wählen (Taste <b>B</b>). "
                    "<b>Pfeil hoch/runter</b> wechselt den Clip, <b>Leertaste</b> spielt, "
                    "<b>Bild auf/ab</b> wechselt das Paar. Alles wird sofort gespeichert."
                )
            seite = seite.replace("__ANLEITUNG__", anleitung)
            self._page(seite)
            return
        if pfad == "/reihenfolge":
            koerper = json.dumps(self.reihenfolge).encode("utf-8")
            self._sende(200, "application/json; charset=utf-8", koerper)
            return
        if pfad == "/noten":
            # Protokoll des unversionierten Vorlaeufers
            # (Music\HPG-Hoertest-Probe2\hoertest_server.py): pair_id -> Note.
            # Beibehalten, damit die dort liegenden bewerten.html-Seiten nicht
            # gegen ein zweites, abweichendes Protokoll laufen.
            try:
                noten = {
                    str(z.get("pair_id", "")).strip(): int(z["bewertung"])
                    for z in lies_csv(self._bewertung_pfad())
                    if str(z.get("bewertung") or "").strip() in NOTEN_TEXT
                }
            except (OSError, csv.Error):
                self._sende(500, "text/plain; charset=utf-8", b"CSV-Lesen fehlgeschlagen")
                return
            koerper = json.dumps(noten).encode("utf-8")
            self._sende(200, "application/json; charset=utf-8", koerper)
            return
        if pfad == "/daten":
            try:
                bewertung = lies_csv(self._bewertung_pfad())
                if (self.session_binding is not None
                        and _session_binding(self.ordner, bewertung) != self.session_binding):
                    self._expired()
                    return
                if self.candidate_features is not None:
                    merkmale = self.candidate_features
                else:
                    merkmale = lies_csv(self.ordner / "merkmale.csv")
                if ist_kandidatensatz(bewertung):
                    uebersicht = lade_uebersicht_kandidaten(
                        merkmale, bewertung, self.reihenfolge, self._track_infos(),
                    )
                else:
                    uebersicht = lade_uebersicht(
                        merkmale, bewertung, self._track_infos(),
                    )
            except (OSError, csv.Error, ValueError, KeyError):
                self._sende(500, "text/plain; charset=utf-8", b"CSV-Lesen fehlgeschlagen")
                return
            koerper = json.dumps(uebersicht, ensure_ascii=False).encode("utf-8")
            self._sende(200, "application/json; charset=utf-8", koerper)
            return
        if pfad == "/daten-dramaturgie" and self._dramaturgiemodus():
            try:
                if (self.session_binding is not None and
                        _session_binding(self.ordner, lies_csv(self._bewertung_pfad())) != self.session_binding):
                    self._expired()
                    return
                manifest = validiere_dramaturgie_satz(
                    self.ordner, pruefe_dateien=False
                )
                if self.session_binding is not None and manifest != self.dramaturgie_manifest:
                    self._expired()
                    return
                uebersicht = lade_dramaturgie_daten(self.ordner, manifest)
            except (OSError, csv.Error, ValueError):
                self._sende(500, "text/plain; charset=utf-8", b"Dramaturgie-Satz ungueltig")
                return
            koerper = json.dumps(uebersicht, ensure_ascii=False).encode("utf-8")
            self._sende(200, "application/json; charset=utf-8", koerper)
            return
        if pfad.startswith("/clips/"):
            name = pfad[len("/clips/"):]
            if self._dramaturgiemodus() and "/" in name:
                self._sende_dramaturgie_clip("clips/" + name)
            else:
                self._sende_clip(name)
            return
        self._sende(404, "text/plain; charset=utf-8", b"nicht gefunden")

    def _sende_clip(self, name: str) -> None:
        """Liefert einen Clip aus, mit Bereichsanfragen.

        Ein <audio>-Element fordert Bytebereiche an (Range) und bricht die
        Verbindung ab, sobald es genug hat oder der Nutzer weiterspringt. Ohne
        206-Antwort laedt der Browser jede WAV vollstaendig (bis 25 MB) und
        kann nicht spulen; die abgebrochenen Verbindungen erschienen als
        ConnectionAbortedError. Deshalb: Bereiche beantworten und blockweise
        schreiben.
        """
        try:
            datei = sichere_clip_datei(self.ordner / "clips", name)
        except ValueError:
            self._sende(400, "text/plain; charset=utf-8", b"unerlaubter Name")
            return
        if not datei.is_file():
            self._sende(404, "text/plain; charset=utf-8", b"Clip fehlt")
            return

        try:
            groesse = datei.stat().st_size
        except OSError:
            self._sende(500, "text/plain; charset=utf-8", b"Clip nicht lesbar")
            return
        start, ende = lies_range(self.headers.get("Range"), groesse)
        laenge = ende - start + 1

        self.send_response(206 if start or ende != groesse - 1 else 200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(laenge))
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        if start or ende != groesse - 1:
            self.send_header("Content-Range", f"bytes {start}-{ende}/{groesse}")
        self.end_headers()

        try:
            with datei.open("rb") as handle:
                handle.seek(start)
                rest = laenge
                while rest > 0:
                    block = handle.read(min(BLOCK, rest))
                    if not block:
                        break
                    self.wfile.write(block)
                    rest -= len(block)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # Normalfall beim Spulen oder Clipwechsel — kein Fehler des Servers.
            pass

    def _sende_dramaturgie_clip(self, relativer_pfad: str) -> None:
        try:
            manifest = self.dramaturgie_manifest or {}
            erlaubt = {
                transition["clip"]["path"]
                for variante in manifest.get("variants", [])
                for transition in variante.get("transitions", [])
            }
            if relativer_pfad not in erlaubt:
                raise ValueError("Clip ist nicht im Manifest")
            datei = _sicherer_dramaturgie_clip(self.ordner, relativer_pfad)
        except (KeyError, TypeError, ValueError):
            self._sende(400, "text/plain; charset=utf-8", b"unerlaubter Clip")
            return
        if not datei.is_file():
            self._sende(404, "text/plain; charset=utf-8", b"Clip fehlt")
            return
        try:
            groesse = datei.stat().st_size
            start, ende = lies_range(self.headers.get("Range"), groesse)
            laenge = ende - start + 1
            self.send_response(206 if start or ende != groesse - 1 else 200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(laenge))
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
            if start or ende != groesse - 1:
                self.send_header("Content-Range", f"bytes {start}-{ende}/{groesse}")
            self.end_headers()
            with datei.open("rb") as handle:
                handle.seek(start)
                rest = laenge
                while rest > 0:
                    block = handle.read(min(BLOCK, rest))
                    if not block:
                        break
                    self.wfile.write(block)
                    rest -= len(block)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass
        except OSError:
            self._sende(500, "text/plain; charset=utf-8", b"Clip nicht lesbar")

    def do_POST(self) -> None:  # noqa: N802 - Name der Basisklasse
        pfad = self.path.split("?", 1)[0]
        self._save_rating_request(pfad)

    def _save_rating_request(self, pfad: str) -> None:
        if pfad not in ("/note", "/bester", "/transition-note", "/dramaturgie-note"):
            self._sende(404, "text/plain; charset=utf-8", b"nicht gefunden")
            return
        if self.session_id is not None and self.headers.get("X-HPG-Session") != self.session_id:
            self._expired()
            return
        daten = self._lies_json()
        if daten is None:
            return
        from hpg_core.hearing_ratings import RatingError, save_rating
        try:
            with CSV_SCHREIB_LOCK:
                if self.session_binding is not None:
                    CSV_SCHREIB_LOCK.bind(self.ordner)
                    rows = lies_csv(self._bewertung_pfad())
                    if _session_binding(self.ordner, rows) != self.session_binding:
                        self._expired()
                        return
                save_rating(self.ordner, pfad, daten)
        except RatingError as exc:
            self._sende(exc.status, "text/plain; charset=utf-8", str(exc).encode("utf-8"))
            return
        except TimeoutError:
            self._sende(503, "text/plain; charset=utf-8", b"Bewertung belegt. Bitte erneut speichern.")
            return
        except (OSError, csv.Error, UnicodeError):
            self._sende(500, "text/plain; charset=utf-8", b"Speichern oder CSV-Lesen fehlgeschlagen")
            return
        self._sende(200, "application/json; charset=utf-8", b'{"ok":true}')

    def _post_dramaturgie(self, pfad: str) -> None:
        """Kompatibler Transporteinstieg; keine eigene Bewertungslogik."""
        self._save_rating_request(pfad)

    def _post_kandidaten(self, pfad: str) -> None:
        """Kompatibler Transporteinstieg; keine eigene Bewertungslogik."""
        self._save_rating_request(pfad)


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Port muss eine Zahl sein") from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("Port muss zwischen 1 und 65535 liegen")
    return port


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dir", required=True, help="Hoertest-Ordner von prepare")
    parser.add_argument("--port", type=_port, default=8765)
    parser.add_argument("--launch-token", help="Optionale Startkennung des Launchers")
    parser.add_argument("--cache", help="Explizite Cache-Datenbank (nur lesend)")
    args = parser.parse_args(argv)

    ordner = Path(args.dir)

    class SessionHandler(HoertestHandler):
        launch_token = args.launch_token
        session_id = secrets.token_hex(24)

    if (ordner / "hearing_source_manifest.json").exists():
        print("Quellsätze bitte direkt in der App öffnen.")
        return 2
    if not (ordner / "bewertung.csv").exists():
        print(f"Keine bewertung.csv in {ordner} — erst `prepare` laufen lassen.")
        return 2

    try:
        SessionHandler.session_binding = _session_binding(ordner, lies_csv(ordner / "bewertung.csv"))
        if SessionHandler.session_binding is None:
            raise ValueError("Quellsätze bitte direkt in der App öffnen.")
    except (OSError, csv.Error, ValueError) as exc:
        print(f"Bewertungszuordnung nicht lesbar: {exc}")
        return 2
    dramaturgie = (ordner / DRAMATURGIE_MANIFEST_NAME).is_file()
    if dramaturgie:
        try:
            SessionHandler.dramaturgie_manifest = validiere_dramaturgie_satz(
                ordner, pruefe_dateien=True
            )
        except (OSError, csv.Error, ValueError) as exc:
            print(f"Dramaturgie-Satz ist ungueltig: {exc}")
            return 2
    else:
        SessionHandler.dramaturgie_manifest = None

    SessionHandler.ordner = ordner
    SessionHandler.track_cache = args.cache
    SessionHandler.track_infos = {} if dramaturgie else None
    try:
        schema = bewertungsschema(ordner / "bewertung.csv")
    except (OSError, csv.Error, UnicodeError) as exc:
        print(f"bewertung.csv ist nicht lesbar: {exc}")
        return 2
    erlaubte_schemata = {
        BEWERTUNG_SPALTEN, BEWERTUNG_KANDIDATEN_SPALTEN,
        BEWERTUNG_KANDIDATEN_CLUSTER_SPALTEN, BEWERTUNG_DREINOTEN_SPALTEN,
        BEWERTUNG_DREINOTEN_CLUSTER_SPALTEN,
    }
    if schema not in erlaubte_schemata:
        print(f"bewertung.csv hat ein unbekanntes Schema: {schema}")
        return 2
    try:
        if not dramaturgie and "clip_id" in schema:
            SessionHandler.candidate_features, SessionHandler.reihenfolge = _validated_candidates(ordner)
            print("Kandidatenmodus erkannt (Spalte clip_id): Seite je Paar, Note + bester.")
        else:
            SessionHandler.reihenfolge = _read_order(ordner)
            if dramaturgie:
                print("Dramaturgiemodus erkannt: Playlist-Sequenznoten + getrennte Uebergangsnoten.")
        if _session_binding(ordner, lies_csv(ordner / "bewertung.csv")) != SessionHandler.session_binding:
            raise ValueError("Zuordnung während der Prüfung geändert")
    except (OSError, csv.Error, ValueError) as exc:
        print(f"Bewertungszuordnung oder reihenfolge.json ungültig: {exc}")
        return 2
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), SessionHandler)
    except OSError as exc:
        print(f"Server konnte nicht gestartet werden: {exc}")
        return 2
    print(f"Hoertest laeuft: http://127.0.0.1:{args.port}   (Strg+C beendet)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbeendet")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
