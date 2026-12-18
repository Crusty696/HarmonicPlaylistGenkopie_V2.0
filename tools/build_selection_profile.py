"""Baut aus alten Hörtest-Sätzen ein Auswahlprofil für `rate_transitions prepare --auswahlprofil`.

Nur lesend gegenüber den Sätzen. Alle Noten laufen über die gemeinsame Skala
(`hpg_core.rating_scale`): Prognosen je Dimension auf 1..5 begrenzt, dann 25/35/40.

- Dreinoten-Bewertungen trainieren je Note ein Ridge-Modell auf den Kandidaten-Teilwerten.
- Das Modell zählt nur, wenn es in trackdisjunkten Folds den Mittelwert schlägt;
  sonst bleibt die Prognose konstant (Mittelwert) und nur Ausschluss/Historie wirken.
- Jedes bewertete Paar (auch Einzelnoten) wird ausgeschlossen, seine Tracks zählen als Historie.
"""
from __future__ import annotations

import argparse
import json
import math
import itertools
import os
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from hpg_core.rating_scale import WEIGHTS, bounded_prediction, weighted_grade
from tools.rate_transitions import (
    KANDIDATEN_TEILWERTE, NOTEN_TEXT, komponenten_folds, lies_csv, verbinde_bewertungen_kandidaten,
)

RIDGE = 1.0
MIN_STD = 1e-9


def _pfad(path: str) -> str:
    """Gleicher Schlüssel wie `rate_transitions.track_pfad_schluessel`."""
    return os.path.normcase(os.path.abspath(path))


def heutige_pfade(cache: Path | None) -> dict[str, set[str]] | None:
    """Dateiname -> heutige Cache-Pfade; alte Sätze nennen oft verschobene Pfade."""
    if cache is None:
        return None
    con = sqlite3.connect(f"file:{Path(cache).as_posix()}?mode=ro", uri=True)
    try:
        pfade = [row[0] for row in con.execute("select filepath from cache")]
    finally:
        con.close()
    index: dict[str, set[str]] = defaultdict(set)
    for pfad in pfade:
        index[os.path.basename(pfad).casefold()].add(_pfad(pfad))
    return index


def _umschluesseln(pfad: str, index, stats: Counter) -> set[str]:
    if index is None or os.path.exists(pfad):
        stats["unveraendert"] += 1
        return {pfad}
    treffer = index.get(os.path.basename(pfad).casefold(), set())
    stats["eindeutig" if len(treffer) == 1 else "mehrdeutig" if treffer else "fehlt"] += 1
    return treffer or {pfad}


AUDIO_ENDUNGEN = {".mp3", ".wav", ".aiff", ".aif", ".flac", ".m4a", ".ogg"}


def _echter_pfad(pfad: str) -> bool:
    return bool(pfad) and os.path.isabs(pfad) and Path(pfad).suffix.casefold() in AUDIO_ENDUNGEN


def clip_karte(ordner: Path) -> dict[str, tuple[str, str] | None]:
    """clip_id -> Trackpaar eines Satzes; doppelte clip_id gilt als nicht eindeutig (None)."""
    karte: dict[str, tuple[str, str] | None] = {}
    for roh in lies_csv(Path(ordner) / "merkmale.csv"):
        cid, a, b = roh.get("clip_id", "").strip(), roh.get("track_a", ""), roh.get("track_b", "")
        if cid and _echter_pfad(a) and _echter_pfad(b) and _pfad(a) != _pfad(b):
            karte[cid] = None if cid in karte else tuple(sorted((_pfad(a), _pfad(b))))
    return karte


def lies_satz(ordner: Path, karten: dict | None = None) -> tuple[list[dict], list[tuple[str, str]], int]:
    """Liefert (Dreinoten-Zeilen, bewertete Trackpaare, unerkannte bewertete Clips) eines Satzes.

    Sätze ohne Kandidaten-Merkmale zählen nur für Ausschluss/Historie. Verweise
    "Quelle: <Satz>" werden nur über einen ausdrücklich übergebenen Satz mit eindeutiger
    clip_id aufgelöst; alles andere bleibt unerkannt (keine erfundenen Pfade).
    """
    merkmale_roh, bewertung_roh = lies_csv(ordner / "merkmale.csv"), lies_csv(ordner / "bewertung.csv")
    if merkmale_roh and not set(KANDIDATEN_TEILWERTE) <= set(merkmale_roh[0]):
        noten = {z.get("clip_id", "").strip(): z for z in bewertung_roh}
        bewertet, unerkannt = [], 0
        for roh in merkmale_roh:
            b = noten.get(roh.get("clip_id", "").strip(), {})
            if not any(str(b.get(k, "")).strip() in NOTEN_TEXT for k in ("note", "bewertung", *WEIGHTS)):
                continue
            a_, b_ = roh.get("track_a", "").strip(), roh.get("track_b", "").strip()
            paar = None
            if _echter_pfad(a_) and _echter_pfad(b_) and _pfad(a_) != _pfad(b_):
                paar = tuple(sorted((_pfad(a_), _pfad(b_))))
            elif b_.casefold().startswith("quelle:"):
                paar = (karten or {}).get(b_.split(":", 1)[1].strip(), {}).get(a_)
            if paar:
                bewertet.append(paar)
            else:
                unerkannt += 1
        return [], bewertet, unerkannt
    zeilen, _ohne, _verworfen = verbinde_bewertungen_kandidaten(merkmale_roh, bewertung_roh)
    drei, bewertet = [], []
    for zeile in zeilen:
        a, b = zeile["tracks"]
        if not _echter_pfad(a) or not _echter_pfad(b) or _pfad(a) == _pfad(b):
            continue
        paar = tuple(sorted((_pfad(a), _pfad(b))))
        noten = [zeile[k] for k in WEIGHTS]
        if all(n is not None for n in noten):
            merkmale = zeile["merkmale"]
            if any(not math.isfinite(v) or not 0.0 <= v <= 1.0 for v in merkmale.values()):
                raise ValueError(f"{ordner}: Merkmal ausserhalb 0..1 in Clip {zeile['clip_id']}")
            drei.append({"tracks": paar, "merkmale": merkmale,
                         **{k: zeile[k] for k in WEIGHTS}})
            bewertet.append(paar)
        elif zeile["note"] is not None or any(n is not None for n in noten):
            bewertet.append(paar)
    return drei, bewertet, 0


def _identitaet(pfad: str) -> str:
    """Trackidentität fürs Training: Dateiname. Verschobene oder doppelt abgelegte Dateien
    desselben Tracks landen so in derselben Fold-Komponente (kein Leck über Pfade)."""
    return os.path.basename(pfad).casefold()


def kanonisiere(zeilen: list[dict]) -> list[dict]:
    """Ersetzt Pfade vor Aggregation und Folds durch Trackidentitäten."""
    ergebnis = []
    for zeile in zeilen:
        a, b = (_identitaet(t) for t in zeile["tracks"])
        if a != b:
            ergebnis.append({**zeile, "tracks": tuple(sorted((a, b))), "pfade": zeile["tracks"]})
    return ergebnis


def je_trackpaar(zeilen: list[dict]) -> list[dict]:
    """Eine Beobachtung je ungerichtetem Trackpaar (Mittel über Varianten und Sätze)."""
    gruppen: dict[tuple[str, str], list[dict]] = {}
    for zeile in zeilen:
        gruppen.setdefault(zeile["tracks"], []).append(zeile)
    return [{
        "tracks": paar,
        "merkmale": {n: float(np.mean([z["merkmale"][n] for z in g])) for n in KANDIDATEN_TEILWERTE},
        **{k: float(np.mean([z[k] for z in g])) for k in WEIGHTS},
    } for paar, g in sorted(gruppen.items())]


def _fit(X: np.ndarray, Y: np.ndarray):
    mittel = X.mean(axis=0)
    streuung = np.maximum(X.std(axis=0), MIN_STD)
    Z = (X - mittel) / streuung
    y_mittel = Y.mean(axis=0)
    coef = np.linalg.solve(Z.T @ Z + RIDGE * np.eye(Z.shape[1]), Z.T @ (Y - y_mittel))
    return mittel, streuung, y_mittel, coef


def _noten(werte) -> dict:
    return {k: bounded_prediction(float(v)) for k, v in zip(WEIGHTS, werte, strict=True)}


def bewerte(paare: list[dict], seed: int) -> dict:
    """Trackdisjunkte Kreuzvalidierung: Modell gegen Mittelwert, auf der Gesamtnote."""
    folds = komponenten_folds(paare, seed)
    if not folds:
        return {"folds": 0, "mae_modell": None, "mae_mittelwert": None, "skill": False}
    X = np.array([[p["merkmale"][n] for n in KANDIDATEN_TEILWERTE] for p in paare])
    Y = np.array([[p[k] for k in WEIGHTS] for p in paare])
    fehler_modell, fehler_mittel = [], []
    alle = set(range(len(paare)))
    for hold in folds:
        train = sorted(alle - set(hold))
        mittel, streuung, y_mittel, coef = _fit(X[train], Y[train])
        for i in hold:
            ist = weighted_grade(dict(zip(WEIGHTS, Y[i], strict=True)))
            prognose = y_mittel + ((X[i] - mittel) / streuung) @ coef
            fehler_modell.append(abs(ist - weighted_grade(_noten(prognose))))
            fehler_mittel.append(abs(ist - weighted_grade(_noten(y_mittel))))
    mae_m, mae_b = float(np.mean(fehler_modell)), float(np.mean(fehler_mittel))
    return {"folds": len(folds), "mae_modell": mae_m, "mae_mittelwert": mae_b, "skill": mae_m < mae_b}


def baue_profil(saetze: list[Path], seed: int = 31, cache: Path | None = None,
                zusatzpaare: list | None = None) -> dict:
    zeilen, bewertet, herkunft = [], [], {}
    zusatz = [tuple(sorted((_pfad(a), _pfad(b)))) for a, b in (zusatzpaare or []) if _pfad(a) != _pfad(b)]
    bewertet.extend(zusatz)
    if zusatz:
        herkunft["zusatzpaare"] = {"dreinoten": 0, "einzelnote_nur_ausschluss": len(zusatz), "skala": "nur_ausschluss"}
    karten = {Path(o).name: clip_karte(Path(o)) for o in saetze}
    unerkannt_gesamt = 0
    for ordner in saetze:
        drei, paare, unerkannt = lies_satz(Path(ordner), karten)
        unerkannt_gesamt += unerkannt
        zeilen.extend(drei)
        bewertet.extend(paare)
        herkunft[str(ordner)] = {"dreinoten": len(drei), "einzelnote_nur_ausschluss": len(paare) - len(drei),
                                 "skala": "dreinoten" if drei else "nur_ausschluss", "unerkannt": unerkannt}
    paare = je_trackpaar(kanonisiere(zeilen))
    if len(paare) < 2:
        raise ValueError("Zu wenige Dreinoten-Trackpaare für ein Profil")
    pruefung = bewerte(paare, seed)
    X = np.array([[p["merkmale"][n] for n in KANDIDATEN_TEILWERTE] for p in paare])
    Y = np.array([[p[k] for k in WEIGHTS] for p in paare])
    mittel, streuung, y_mittel, coef = _fit(X, Y)
    if not pruefung["skill"]:
        coef = np.zeros_like(coef)  # kein belegter Vorteil: konstante Prognose
    mehrfach = Counter(bewertet)
    index, stats, ausschluss = heutige_pfade(cache), Counter(), set()
    alt_zu_neu = {t: _umschluesseln(t, index, stats) for t in sorted({t for p in mehrfach for t in p})}
    mehrdeutig_training = sum(
        1 for z in zeilen
        if index is not None and any(len(index.get(_identitaet(t), ())) > 1 for t in z["tracks"]))
    for a, b in mehrfach:
        ausschluss.update(tuple(sorted(x)) for x in itertools.product(alt_zu_neu[a], alt_zu_neu[b]) if x[0] != x[1])
    tracks = Counter(t for alt in alt_zu_neu for t in alt_zu_neu[alt])
    return {
        "purpose": "selection_only", "product_weights_changed": False,
        "features": list(KANDIDATEN_TEILWERTE),
        "feature_mean": {n: float(v) for n, v in zip(KANDIDATEN_TEILWERTE, mittel, strict=True)},
        "feature_std": {n: float(v) for n, v in zip(KANDIDATEN_TEILWERTE, streuung, strict=True)},
        "models": {k: {"intercept": float(y_mittel[j]),
                       "coefficients": {n: float(coef[i, j]) for i, n in enumerate(KANDIDATEN_TEILWERTE)}}
                   for j, k in enumerate(WEIGHTS)},
        "excluded_undirected_pairs": [list(p) for p in sorted(ausschluss)],
        "historical_track_counts": dict(sorted(tracks.items())),
        "diagnose": {"saetze": herkunft, "trackpaare_dreinoten": len(paare),
                     "dreinoten_zeilen": len(zeilen), "bewertungen_gesamt": len(bewertet),
                     "paare_eindeutig": len(mehrfach),
                     "paare_mehrfach_bewertet": sum(1 for n in mehrfach.values() if n > 1),
                     "trackpfade": dict(stats),
                     "bewertete_clips_unerkannt": unerkannt_gesamt,
                     "training_zeilen_mit_mehrdeutigem_track": mehrdeutig_training,
                     "trackidentitaet": "dateiname",
                     "mittlere_gesamtnote_gewichtet": weighted_grade(dict(zip(WEIGHTS, y_mittel, strict=True))),
                     **pruefung},
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--satz", action="append", required=True, type=Path,
                        help="Hörtest-Ordner mit merkmale.csv und bewertung.csv (mehrfach)")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=31)
    parser.add_argument("--zusatzpaare", type=Path, default=None,
                        help="JSON-Liste [[track_a, track_b], ...]: bewertete Paare nur für Ausschluss/Historie")
    parser.add_argument("--cache", type=Path, default=None,
                        help="Cache-Datenbank: verschobene Trackpfade über den Dateinamen neu zuordnen")
    args = parser.parse_args(argv)
    zusatz = json.loads(args.zusatzpaare.read_text(encoding="utf-8")) if args.zusatzpaare else None
    profil = baue_profil(args.satz, args.seed, args.cache, zusatz)
    with args.output.open("x", encoding="utf-8") as datei:
        json.dump(profil, datei, ensure_ascii=False, indent=1, allow_nan=False)
    d = profil["diagnose"]
    print(f"Trackpaare {d['trackpaare_dreinoten']}, ausgeschlossen {len(profil['excluded_undirected_pairs'])}, "
          f"MAE Modell {d['mae_modell']} vs Mittelwert {d['mae_mittelwert']}, Skill {d['skill']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
