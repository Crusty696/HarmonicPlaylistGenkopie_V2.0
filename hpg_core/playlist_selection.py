"""Auswahl und Exportrotation fuer begrenzte Playlists.

Die Auswahl laeuft vor der bestehenden Playlist-Strategie. Sie aendert weder
Scoring noch Paar-Gates und schreibt Exporthistorie erst nach Erfolg.
"""
from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
import json
import os
from pathlib import Path
import math
import random
import re
import tempfile
import time
from unicodedata import normalize

from .caching import file_lock
from .genres import resolve_track_genre
from .json_validation import json_object_without_duplicates
from .models import is_nonnegative_finite, is_valid_bpm

HISTORY_VERSION = 1
MAX_PLAYLIST_LENGTH = 1000
_LOCK_TIMEOUT = 15.0


@dataclass(frozen=True)
class SelectionReport:
    requested: int | None
    eligible: int
    selected: int
    avoided_previous_set: bool


def validate_playlist_length(value: object) -> int | None:
    """Liefert None fuer Alle oder eine gueltige ganzzahlige Trackzahl."""
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= MAX_PLAYLIST_LENGTH:
        raise ValueError("Playlist-Laenge muss Alle oder eine ganze Zahl von 1 bis 1000 sein")
    return None if value == 0 else value


def _track_id(track: object) -> str:
    value = getattr(track, "track_id", None)
    if not isinstance(value, str) or not value.strip():
        path = getattr(track, "filePath", None)
        if not isinstance(path, str) or not path.strip():
            raise ValueError("Track hat keine stabile Datei-Identitaet")
        value = os.path.normcase(os.path.abspath(os.path.normpath(path)))
    return value


_GUEST = r"\b(?:feat\.|ft\.|featuring\b)"


def _artist_title_key(artist: str, title: str) -> str:
    return " ".join(sorted(artist.split())) + " - " + title


def song_key(track: object) -> str:
    """Derselbe Song in jeder Datei: Interpret und Titel, sonst der Dateipfad.

    Für Kopien mit abweichenden Tags prüft song_groups zusätzlich die
    Identität des dekodierten Tons. Der bisherige Historienschlüssel bleibt lesbar.
    Ein Gast im Titel zählt nicht, wenn er klar bis zur nächsten Klammer reicht,
    ein Besitz-s nicht in einer Klammer, die auf „Mix“ oder „Remix“ endet.
    Sonst bleibt die Schreibweise.
    """
    # Vor der Wortzerlegung normalisieren, sonst trennt z. B. ein
    # kombinierendes Trema den Namen Björk in „bjo rk“.
    names = []
    for name in ("artist", "title"):
        text = normalize("NFC", str(getattr(track, name, "") or "")).casefold()
        if name == "artist":
            short = re.sub(_GUEST, " ", text)
        else:
            short = re.sub(_GUEST + r"(?:(?!\s[-–—]\s|\b(?:re)?mix\b)[^()\[\]])*(?=[()\[\]])", " ", text)
            short = re.sub(r"(?<=\w)['’]s\b(?=[^()\[\]]*\b(?:re)?mix\s*[)\]])", "", short)
        names.append(" ".join(re.findall(r"\w+", short) or re.findall(r"\w+", text)))
    if (not all(names) or names[0] in {"unknown", "unknown artist"}
            or names[1] in {"unknown", "unknown title", "unknown track"}):
        return _track_id(track)
    return _artist_title_key(*names)


def song_identities(track: object) -> frozenset[str]:
    """Bisheriger Titelschlüssel und gegebenenfalls der Beleg für identisches PCM."""
    identities = {song_key(track)}
    digest = getattr(track, "_pcm_identity", None)
    if isinstance(digest, str) and re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        identities.add("pcm:" + digest.lower())
    return frozenset(identities)


def song_groups(tracks: Sequence[object]) -> list[list[object]]:
    """Verbinde alle Kopien, auch wenn eine Datei zwei bisher getrennte Gruppen verknüpft."""
    parent = list(range(len(tracks)))
    first: dict[str, int] = {}

    def root(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for index, track in enumerate(tracks):
        for identity in song_identities(track):
            left, right = root(index), root(first.setdefault(identity, index))
            parent[max(left, right)] = min(left, right)

    # Erst nach allen Verknüpfungen sammeln, damit auch bei Gleichstand die
    # Reihenfolge der Eingabe entscheidet.
    groups: dict[int, list[object]] = {}
    for index, track in enumerate(tracks):
        groups.setdefault(root(index), []).append(track)
    return list(groups.values())


def expand_song_keys(tracks: Sequence[object], keys: Collection[str]) -> frozenset[str]:
    """Erweitert bekannte Titel um alle Varianten im aktuellen Bestand, nur im Speicher."""
    expanded = set(keys)
    if expanded:
        for group in song_groups(tracks):
            aliases = {key for track in group for key in song_identities(track)}
            if not expanded.isdisjoint(aliases):
                expanded.update(aliases)
    return frozenset(expanded)


def required_new(length: int, available: int = 0) -> int:
    """Eine Folgeliste bekommt nur neue Titel (Vorgabe von David, 2026-12-28).

    Reichen die ``available`` neuen Titel nicht für alle Plätze, kommen alle
    hinein, mindestens aber die Hälfte der Liste (Vorgabe vom 2026-12-24).
    """
    return max((length + 1) // 2, min(length, available))


def check_new_songs(length: int, new: int) -> None:
    """Meldet früh und mit Zahlen, dass die Sammlung für die Regel zu klein ist."""
    missing = required_new(length) - new
    if missing > 0:
        raise ValueError(
            f"Zu wenig neue Titel: {length} Titel brauchen mindestens {required_new(length)}, "
            f"die nicht in der letzten Liste waren. Es gibt {new}, es fehlen {missing}. "
            + (f"Möglich sind höchstens {2 * new} Titel. Wähle eine kürzere Liste, " if new else "Wähle ")
            + "mehr Musik oder die Länge „Alle“."
        )


def check_song_list(tracks: Sequence[object], length: int, previous: Collection[str]) -> None:
    """Letzte Kontrolle der fertigen Liste gegen die Regeln für neue Listen."""
    distinct = len(song_groups(tracks))
    if len(tracks) != length or distinct != length:
        raise ValueError(f"Nur {distinct} von {length} verschiedenen Titeln gefunden.")
    if previous:
        check_new_songs(length, sum(song_identities(track).isdisjoint(previous) for track in tracks))


def direction_fits(first, second, mode: str) -> bool:
    """Warm-Up wird nie langsamer, Cool-Down nie schneller."""
    if math.isclose(first.bpm, second.bpm, abs_tol=1e-9):
        return True
    if mode == "Warm-Up":
        return first.bpm <= second.bpm
    if mode == "Cool-Down":
        return first.bpm >= second.bpm
    return True


def _usable_anchor(track: object) -> bool:
    from .pair_candidates import _phrase_points_usable

    try:
        return _phrase_points_usable(track)
    except AttributeError:
        # Die Auswahl akzeptiert auch reine Dateieinträge ohne Analysefelder.
        if hasattr(track, "bar_position_usage_blocked"):
            raise
        return False


def _copy_rank(track: object) -> tuple:
    """Vergleicht vorhandene Messungen, ohne neue Mixpunkte freizugeben."""
    from .downbeat import BEATGRID_MAX_PHASE_ERROR_SECONDS, BEATGRID_MIN_WINDOWS

    def confidence(field):
        value = getattr(track, field, None)
        return value if is_nonnegative_finite(value) and value <= 1 else 0.0

    error = getattr(track, "beatgrid_max_phase_error_ms", None)
    if not is_nonnegative_finite(error):
        error = math.inf
    windows = getattr(track, "beatgrid_windows_checked", 0)
    measured = (type(windows) is int and windows >= BEATGRID_MIN_WINDOWS
                and error <= BEATGRID_MAX_PHASE_ERROR_SECONDS * 1000.0)
    sides = sum(bool(getattr(track, field, None)) for field in ("mix_in_candidates", "mix_out_candidates"))
    return (
        _usable_anchor(track), measured, getattr(track, "beatgrid_status", None) == "verified",
        sides, getattr(track, "outro_covered", False) is True,
        confidence("downbeat_confidence"), confidence("phrase_confidence"),
        confidence("key_confidence"), -error,
    )


def song_pool(tracks: Sequence[object], *, anchored: bool = False,
              catalog: Sequence[object] | None = None) -> list[object]:
    """Jeden Song einmal, bei Kopien zuerst die am besten belegte nutzbare Datei.

    ``anchored`` lässt Titel ohne Taktanker weg; für sie gibt es keinen Übergang.
    """
    songs = []
    eligible = _eligible_unique(tracks)
    # Eine nicht spielbare Kopie kann über Tags mit A und über das
    # Tonsignal mit B verbunden sein. Nur die Kandidaten dürfen gewinnen.
    candidates = {id(track) for track in eligible}
    links = [track for track in (tracks if catalog is None else catalog)
             if id(track) not in candidates and (
                 getattr(track, "filePath", None) or getattr(track, "track_id", None))]
    for connected in song_groups([*eligible, *links]):
        group = [track for track in connected if id(track) in candidates]
        if not group:
            continue
        best = group[0] if len(group) == 1 else max(group, key=_copy_rank)
        if not anchored or _usable_anchor(best):
            songs.append(best)
    return songs


def _eligible_unique(tracks: Sequence[object]) -> list[object]:
    result = []
    seen = set()
    for track in tracks:
        if not is_valid_bpm(getattr(track, "bpm", None)):
            continue
        identity = _track_id(track)
        if identity in seen:
            continue
        seen.add(identity)
        result.append(track)
    return result


def retain_membership(source_tracks: Sequence[object], current_tracks: Sequence[object]) -> list[object]:
    """Nutzt aktualisierte Trackobjekte bei gleicher Playlist-Mitgliedschaft."""
    available: dict[str, list[object]] = {}
    for track in source_tracks:
        available.setdefault(_track_id(track), []).append(track)
    retained = []
    for current in current_tracks:
        identity = _track_id(current)
        matches = available.get(identity)
        if not matches:
            raise ValueError(f"Playlist-Track fehlt im aktuellen Analyselauf: {identity}")
        # Eine Datei kann im gespeicherten Set an mehreren Stellen stehen,
        # auch wenn der aktuelle Lauf sie nur einmal analysiert hat.
        retained.append(matches.pop(0) if len(matches) > 1 else matches[0])
    return retained


def empty_history() -> dict:
    return {"version": HISTORY_VERSION, "last_exported": {}, "last_set": []}


def song_export_history(tracks, pool, history):
    """Übertrage die letzte Exportzeit jeder Kopie nur für die aktuelle Auswahl."""
    exported = history.get("last_exported", {})
    last = history.get("last_set", ())
    if len(pool) == len(tracks) or not (exported or last):
        return history
    selected = {_track_id(track) for track in pool}
    aliases = {}
    timestamps = dict(exported)
    for group in song_groups(tracks):
        if len(group) < 2:
            continue
        ids = {_track_id(track) for track in group}
        representatives = ids & selected
        if len(representatives) != 1:
            continue
        representative = representatives.pop()
        aliases.update(dict.fromkeys(ids, representative))
        if not ids.isdisjoint(exported):
            timestamps[representative] = max(exported.get(key, 0) for key in ids)
    return {**history, "last_exported": timestamps,
            "last_set": list(dict.fromkeys(aliases.get(key, key) for key in last))}


def validate_history(value: object) -> dict:
    if not isinstance(value, Mapping) or set(value) != {"version", "last_exported", "last_set"}:
        raise ValueError("Playlist-Exporthistorie hat ein ungueltiges Schema")
    if type(value["version"]) is not int or value["version"] != HISTORY_VERSION:
        raise ValueError("Playlist-Exporthistorie hat eine unbekannte Version")
    exported = value["last_exported"]
    last_set = value["last_set"]
    if not isinstance(exported, Mapping) or not isinstance(last_set, list):
        raise ValueError("Playlist-Exporthistorie hat ungueltige Werte")
    for identity, timestamp in exported.items():
        if (not isinstance(identity, str) or not identity.strip()
                or type(timestamp) is not int or timestamp < 0):
            raise ValueError("Playlist-Exporthistorie enthaelt einen ungueltigen Trackeintrag")
    if (any(not isinstance(identity, str) or not identity.strip() for identity in last_set)
            or len(last_set) != len(set(last_set))):
        raise ValueError("Playlist-Exporthistorie enthaelt eine ungueltige letzte Playlist")
    return {
        "version": HISTORY_VERSION,
        "last_exported": dict(exported),
        "last_set": list(last_set),
    }


def load_history(path: str | os.PathLike[str]) -> dict:
    target = Path(path)
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return empty_history()
    try:
        value = json.loads(raw)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Playlist-Exporthistorie ist nicht lesbares JSON") from exc
    return validate_history(value)


def _atomic_write(path: Path, history: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(history, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def record_successful_export(
    path: str | os.PathLike[str], tracks: Sequence[object], *, timestamp: int | None = None,
) -> dict:
    """Speichert Trackzeiten atomar; ungueltige Historie bleibt unangetastet."""
    target = Path(path)
    identities = list(dict.fromkeys(_track_id(track) for track in tracks))
    if not identities:
        raise ValueError("Leere Playlist kann nicht in die Exporthistorie aufgenommen werden")
    if timestamp is None:
        timestamp = time.time_ns()
    if type(timestamp) is not int or timestamp < 0:
        raise ValueError("Exportzeitpunkt muss eine nichtnegative Ganzzahl sein")
    with file_lock(f"{target}.lock", timeout=_LOCK_TIMEOUT):
        history = load_history(target)
        for identity in identities:
            history["last_exported"][identity] = timestamp
        history["last_set"] = identities
        _atomic_write(target, history)
        return history


def load_song_history(path: str | os.PathLike[str], *, include_pcm=True) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Beide Listen aus demselben Dateistand lesen, auch bei parallelem Export."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"),
                          object_pairs_hook=json_object_without_duplicates)
    except FileNotFoundError:
        return (), ()
    except (ValueError, RecursionError) as exc:
        raise ValueError("Letzte Titelliste ist nicht lesbar") from exc
    # Nur eine fehlende Datei bedeutet Erststart. V1 kannte anfangs kein before.
    if (not isinstance(data, dict) or type(data.get("version")) is not int
            or data["version"] != 1 or not data.get("songs")):
        raise ValueError("Letzte Titelliste ist nicht lesbar")
    for group in (data["songs"], data.get("before", [])):
        if not isinstance(group, list) or not all(isinstance(s, str) and s.strip() for s in group):
            raise ValueError("Letzte Titelliste ist nicht lesbar")
    for field in ("songs_pcm", "before_pcm"):
        values = data.get(field, [])
        if not isinstance(values, list) or not all(
                isinstance(s, str) and re.fullmatch(r"pcm:[a-f0-9]{64}", s) for s in values):
            raise ValueError("Letzte Titelliste ist nicht lesbar")
    # Nur erhaltene Zeichen alter Interpret-Titel-Schlüssel zusammenführen.
    # Pfadidentitäten bleiben unverändert, verlorene Akzente sind mehrdeutig.
    def current_key(song):
        match = re.fullmatch(r"([\w ]+) - ([\w ]+)", normalize("NFC", song))
        return _artist_title_key(*match.groups()) if match else song

    def group(name):
        keys = tuple(current_key(song) for song in data.get(name, []))
        return keys + tuple(data.get(name + "_pcm", ())) if include_pcm else keys

    return group("songs"), group("before")


def load_last_songs(path: str | os.PathLike[str], *, before: bool = False,
                    include_pcm: bool = False) -> tuple[str, ...]:
    """Standardmäßig nur die bisherigen Titelschlüssel zurückgeben."""
    current, previous = load_song_history(path, include_pcm=include_pcm)
    return previous if before else current


class SongHistoryError(ValueError):
    """Der aktuelle Vorgänger fehlt oder die Auswahl verletzt seine Quote."""


@contextmanager
def checked_song_history(path, tracks, expected, *, library=()):
    """Die zuletzt gültige Liste bis zur Veröffentlichung gegen andere HPG-Schreiber sichern."""
    with ExitStack() as stack:
        try:
            stack.enter_context(file_lock(f"{path}.lock", timeout=_LOCK_TIMEOUT))
            current = load_last_songs(path, include_pcm=True)
        except (OSError, ValueError) as exc:
            raise SongHistoryError(f"Quote neuer Titel nicht prüfbar. Titelliste {path}: {exc}") from exc
        if expected and not current:
            raise SongHistoryError(f"Quote neuer Titel nicht prüfbar. Titelliste fehlt: {path}")
        if frozenset(current) != expected:
            try:
                check_song_list(tracks, len(tracks), expand_song_keys(library, current))
            except ValueError as exc:
                raise SongHistoryError(f"Titelliste geändert. Quote neuer Titel nicht erfüllt. {exc}") from exc
        yield current


def record_last_songs(path: str | os.PathLike[str], tracks: Sequence[object], *,
                      keep: Collection[str] = (), before: Collection[str] | None = (),
                      replacing: Sequence[object] | None = None,
                      _lock_held: bool = False) -> None:
    """Merkt die Songs der aktuellen Liste; ``keep`` zählt weiter als bekannt.

    ``before`` sind die Songs der Liste davor. Der Austausch einzelner Titel
    braucht sie, damit keine Titel von dort zurückkommen.
    """
    target = Path(path)
    with nullcontext() if _lock_held else file_lock(f"{target}.lock", timeout=_LOCK_TIMEOUT):
        current, previous = load_song_history(target)
        if replacing is not None:
            # Abgleich, Übernahme der Vorgängerliste und Schreiben unter einem Lock.
            if not {song_key(track) for track in replacing} <= set(current):
                return
            keep, before = current, previous
        elif before is None:
            before = current
        songs = dict.fromkeys(key for track in tracks for key in song_identities(track))
        songs.update(dict.fromkeys(keep))
        data = {"version": 1}
        for name, keys in (("songs", songs), ("before", before)):
            data[name] = []
            for key in keys:
                if re.fullmatch(r"pcm:[a-f0-9]{64}", key):
                    data.setdefault(name + "_pcm", []).append(key)
                else:
                    data[name].append(key)
        _atomic_write(target, data)


def transition_history_key(first, second):
    """Bindet ein gerichtetes Paar an die Musikrichtung beider Tracks."""
    return tuple((resolve_track_genre(track), _track_id(track)) for track in (first, second))


def load_transition_rotation(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, ()
    if (type(data) is not dict or set(data) not in ({"version", "pairs"}, {"version", "pairs", "last_order"})
            or type(data["version"]) is not int or data["version"] != 1
            or type(data["pairs"]) is not list):
        raise ValueError("Übergangsrotation hat ein ungültiges Format.")
    history = {}
    for row in data["pairs"]:
        if (type(row) is not list or len(row) != 5
                or any(not isinstance(value, str) or not value for value in row[:4])
                or type(row[4]) is not int or row[4] <= 0):
            raise ValueError("Übergangsrotation enthält ein ungültiges Paar.")
        key = (tuple(row[:2]), tuple(row[2:4]))
        if key in history:
            raise ValueError("Übergangsrotation enthält ein doppeltes Paar.")
        history[key] = row[4]
    last_order = data.get("last_order", [])
    if (type(last_order) is not list
            or any(type(row) is not list or len(row) != 2
                   or any(not isinstance(value, str) or not value for value in row)
                   for row in last_order)):
        raise ValueError("Übergangsrotation enthält eine ungültige letzte Reihenfolge.")
    return history, tuple(tuple(row) for row in last_order)


def load_transition_history(path):
    return load_transition_rotation(path)[0]


def record_generated_transitions(path, result, *, unchanged=()):
    """Zählt ausschließlich veröffentlichte und tatsächlich geplante Grenzen.

    Nach einer Reparatur zählen Paare aus ``unchanged`` (Titel vorher) nicht noch einmal.
    """
    counted = {transition_history_key(a, b) for a, b in zip(unchanged, unchanged[1:])}
    pairs = [
        key for rec, first, second in zip(result.recommendations, result.tracks, result.tracks[1:])
        if rec.plan is not None and (key := transition_history_key(first, second)) not in counted
    ]
    if not pairs:
        return
    target = Path(path)
    with file_lock(f"{target}.lock", timeout=_LOCK_TIMEOUT):
        history = load_transition_history(target)
        for key in pairs:
            history[key] = history.get(key, 0) + 1
        _atomic_write(target, {
            "version": 1,
            "pairs": [[*first, *second, count] for (first, second), count in sorted(history.items())],
            "last_order": [(resolve_track_genre(track), _track_id(track)) for track in result.tracks],
        })


def _weights(identities: list[str], history: dict) -> list[int]:
    exported = history["last_exported"]
    ordered = sorted(enumerate(identities), key=lambda item: (exported.get(item[1], 0), item[0]))
    by_identity = {identity: len(identities) - rank for rank, (_, identity) in enumerate(ordered)}
    return [by_identity[identity] for identity in identities]


def select_tracks(
    tracks: Sequence[object], requested: int | None, history: Mapping | None = None,
    *, rng: random.Random | random.SystemRandom | None = None,
    compatibility: Callable[[object, object], int] | None = None,
    transition_score: Callable[[object, object], int] | None = None,
    previous: Collection[str] = (), cancel_check: Callable[[], bool] | None = None,
) -> tuple[list[object], SelectionReport]:
    """Waehlt ohne Zuruecklegen; die existierende Strategie sortiert danach.

    ``previous`` sind die Songs der letzten Liste (song_key). Sie kommen nur
    dran, wenn es zu wenig neue Titel gibt.
    """
    requested = validate_playlist_length(requested)
    if requested is None:
        eligible = song_pool(tracks)
        return eligible, SelectionReport(
            requested=None, eligible=len(eligible), selected=len(eligible),
            avoided_previous_set=False,
        )
    eligible = song_pool(tracks)
    checked_history = validate_history(history if history is not None else empty_history())
    checked_history = song_export_history(tracks, eligible, checked_history)
    limit = min(requested, len(eligible))
    previous = expand_song_keys(tracks, previous)
    known = [not song_identities(track).isdisjoint(previous) for track in eligible]
    if any(known):
        check_new_songs(limit, known.count(False))
    old_left = limit - required_new(limit, known.count(False)) if any(known) else limit
    if limit >= len(eligible):
        selected = list(eligible)
        avoided = False
    else:
        generator = rng or random.SystemRandom()
        identities = [_track_id(track) for track in eligible]
        weights = _weights(identities, checked_history)
        remaining = list(zip(eligible, weights, known))
        selected = []
        # Die Regel für neue Titel schließt eine gleiche Auswahl bereits aus.
        last_set = set() if previous else set(checked_history["last_set"])
        avoided = False
        while remaining and len(selected) < limit:
            if cancel_check is not None and cancel_check():
                raise InterruptedError
            candidates = list(range(len(remaining)))
            if old_left <= 0:
                candidates = [i for i in candidates if not remaining[i][2]]
                avoided = True
            if (transition_score is not None and len(last_set) == limit
                    and len(selected) == limit - 1
                    and all(_track_id(t) in last_set for t in selected)):
                candidates = [i for i in candidates if _track_id(remaining[i][0]) not in last_set]
                avoided = True
            if compatibility is not None and selected:
                scores = {i: compatibility(selected[-1], remaining[i][0]) for i in candidates}
                if transition_score is None:
                    strongest = max(scores.values())
                    candidates = [i for i in candidates if scores[i] == strongest]
                else:
                    # Explizite API-Aufrufe vergleichen alle zugelassenen lokalen Fenster.
                    # Der Worker sucht direkt über den gesamten Pool.
                    ranked = {}
                    for i in candidates:
                        if cancel_check is not None and cancel_check():
                            raise InterruptedError
                        ranked[i] = transition_score(selected[-1], remaining[i][0])
                    strongest = max(ranked.values())
                    candidates = [i for i in candidates if ranked[i] == strongest]
            index = generator.choices(
                candidates, weights=[remaining[i][1] for i in candidates], k=1
            )[0]
            track, _, old = remaining.pop(index)
            selected.append(track)
            old_left -= old
        selected_ids = {_track_id(track) for track in selected}
        if (selected_ids == last_set and last_set
                and len(eligible) > limit and limit > 0):
            remaining_ids = {_track_id(track) for track, *_ in remaining}
            replacements = [track for track in eligible if _track_id(track) in remaining_ids]
            replacement = min(
                replacements,
                key=lambda track: (checked_history["last_exported"].get(_track_id(track), 0), _track_id(track)),
            )
            replace_index = max(
                range(len(selected)),
                key=lambda index: (
                    checked_history["last_exported"].get(_track_id(selected[index]), 0),
                    index,
                ),
            )
            selected[replace_index] = replacement
            avoided = True
    return selected, SelectionReport(
        requested=requested, eligible=len(eligible), selected=len(selected),
        avoided_previous_set=avoided,
    )
