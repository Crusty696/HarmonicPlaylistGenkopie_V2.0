"""Auswahl und Exportrotation fuer begrenzte Playlists.

Die Auswahl laeuft vor der bestehenden Playlist-Strategie. Sie aendert weder
Scoring noch Paar-Gates und schreibt Exporthistorie erst nach Erfolg.
"""
from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from functools import lru_cache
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
from .models import is_valid_bpm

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


_ARTIST_SEPARATOR = re.compile(r"[,;&/]|\b(?:feat|ft|vs)\b\.?|(?<=\s)x(?=\s)")
_ANONYMOUS = {"", "unknown", "unknownartist", "various", "variousartist", "variousartists", "va", "unbekannt"}


@lru_cache(maxsize=16384)
def _artist_names(raw: str) -> frozenset[str]:
    # X-NoiZe und Channel X bleiben ganz. Nur ein X zwischen Leerzeichen verbindet Namen.
    # Sub 6/Sub6, T.S.P./TSP und Two_Suspects_/Two Suspects sind je derselbe Künstler.
    text = normalize("NFC", raw).casefold().replace("_", " ")
    names = ("".join(re.findall(r"\w+", part)) for part in _ARTIST_SEPARATOR.split(text))
    return frozenset(name for name in names if name not in _ANONYMOUS)


def track_artists(track: object) -> frozenset[str]:
    return _artist_names(str(getattr(track, "artist", "") or ""))


def artist_issues(tracks, before=None):
    """Nur dieselben zwei unveränderten Titel dürfen einen Altfehler behalten."""
    issues = set()
    previous = track_artists(before)
    for track in tracks:
        current = track_artists(track)
        if not previous.isdisjoint(current):
            issues.add((id(before), id(track)))
        previous, before = current, track
    return issues


def song_key(track: object) -> str:
    """Derselbe Song in jeder Datei: Interpret und Titel, sonst der Dateipfad.

    Gemessen an 2524 Titeln: 99 Songs liegen mehrfach vor, meist als MP3 und
    AIFF. Interpret und Titel erkennen sie alle, eine Dateiprüfsumme nur 6.
    """
    # Vor der Wortzerlegung normalisieren, sonst trennt z. B. ein
    # kombinierendes Trema den Namen Björk in „bjo rk“.
    names = []
    for name in ("artist", "title"):
        text = normalize("NFC", str(getattr(track, name, "") or ""))
        names.append(" ".join(re.findall(r"\w+", text.casefold())))
    if (not all(names) or names[0] in {"unknown", "unknown artist"}
            or names[1] in {"unknown", "unknown title", "unknown track"}):
        return _track_id(track)
    return " - ".join(names)


def required_new(length: int) -> int:
    """Mindestens die Hälfte der neuen Liste (Vorgabe von David, 2026-12-24)."""
    return (length + 1) // 2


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
    songs = [song_key(track) for track in tracks]
    if len(songs) != length or len(set(songs)) != length:
        raise ValueError(f"Nur {len(set(songs))} von {length} verschiedenen Titeln gefunden.")
    if previous:
        check_new_songs(length, sum(song not in previous for song in songs))


def direction_fits(first, second, mode: str) -> bool:
    """Warm-Up wird nie langsamer, Cool-Down nie schneller."""
    if math.isclose(first.bpm, second.bpm, abs_tol=1e-9):
        return True
    if mode == "Warm-Up":
        return first.bpm <= second.bpm
    if mode == "Cool-Down":
        return first.bpm >= second.bpm
    return True


def song_pool(tracks: Sequence[object], *, anchored: bool = False) -> list[object]:
    """Jeden Song einmal, bei Kopien zuerst die Datei mit nutzbarem Taktanker.

    ``anchored`` lässt Titel ohne Taktanker weg; für sie gibt es keinen Übergang.
    """
    from .pair_candidates import _phrase_points_usable

    songs: dict[str, object] = {}
    for track in _eligible_unique(tracks):
        usable = _phrase_points_usable(track)
        if anchored and not usable:
            continue
        key = song_key(track)
        if key not in songs or (usable and not _phrase_points_usable(songs[key])):
            songs[key] = track
    return list(songs.values())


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
        retained.append(matches.pop(0))
    return retained


def empty_history() -> dict:
    return {"version": HISTORY_VERSION, "last_exported": {}, "last_set": []}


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


def load_last_songs(path: str | os.PathLike[str], *, before: bool = False) -> tuple[str, ...]:
    """Songs der zuletzt erzeugten Liste mit fester Länge, mit ``before`` der Liste davor."""
    def unique_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Doppelte Felder")
        return fields

    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    except FileNotFoundError:
        return ()
    except (ValueError, RecursionError) as exc:
        raise ValueError("Letzte Titelliste ist nicht lesbar") from exc
    # Nur eine fehlende Datei bedeutet Erststart. V1 kannte anfangs kein before.
    if (not isinstance(data, dict) or type(data.get("version")) is not int
            or data["version"] != 1 or not data.get("songs")):
        raise ValueError("Letzte Titelliste ist nicht lesbar")
    for group in (data["songs"], data.get("before", [])):
        if not isinstance(group, list) or not all(isinstance(s, str) and s.strip() for s in group):
            raise ValueError("Letzte Titelliste ist nicht lesbar")
    songs = data.get("before", []) if before else data["songs"]
    # Nur erhaltene Zeichen alter Interpret-Titel-Schlüssel zusammenführen.
    # Pfadidentitäten bleiben unverändert, verlorene Akzente sind mehrdeutig.
    return tuple(normalize("NFC", song) if re.fullmatch(r"[\w ]+ - [\w ]+", song) else song
                 for song in songs)


class SongHistoryError(ValueError):
    """Der aktuelle Vorgänger fehlt oder die Auswahl verletzt seine Quote."""


@contextmanager
def checked_song_history(path, tracks, expected):
    """Die zuletzt gültige Liste bis zur Veröffentlichung gegen andere HPG-Schreiber sichern."""
    with ExitStack() as stack:
        try:
            stack.enter_context(file_lock(f"{path}.lock", timeout=_LOCK_TIMEOUT))
            current = load_last_songs(path)
        except (OSError, ValueError) as exc:
            raise SongHistoryError(f"Quote neuer Titel nicht prüfbar. Titelliste {path}: {exc}") from exc
        if expected and not current:
            raise SongHistoryError(f"Quote neuer Titel nicht prüfbar. Titelliste fehlt: {path}")
        if frozenset(current) != expected:
            try:
                check_song_list(tracks, len(tracks), frozenset(current))
            except ValueError as exc:
                raise SongHistoryError(f"Titelliste geändert. Quote neuer Titel nicht erfüllt. {exc}") from exc
        yield current


def record_last_songs(path: str | os.PathLike[str], tracks: Sequence[object], *,
                      keep: Collection[str] = (), before: Collection[str] = (),
                      _lock_held: bool = False) -> None:
    """Merkt die Songs der aktuellen Liste; ``keep`` zählt weiter als bekannt.

    ``before`` sind die Songs der Liste davor. Der Austausch einzelner Titel
    braucht sie, damit die Hälfte der Liste neu bleibt.
    """
    target = Path(path)
    songs = dict.fromkeys((*(song_key(track) for track in tracks), *keep))
    with nullcontext() if _lock_held else file_lock(f"{target}.lock", timeout=_LOCK_TIMEOUT):
        # Auch ein Austausch darf eine inzwischen beschädigte Datei nie ersetzen.
        load_last_songs(target)
        _atomic_write(target, {"version": 1, "songs": list(songs), "before": list(before)})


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

    ``previous`` sind die Songs der letzten Liste (song_key). Höchstens die
    Hälfte der neuen Liste darf daraus stammen.
    """
    requested = validate_playlist_length(requested)
    if requested is None:
        return list(tracks), SelectionReport(
            requested=None, eligible=len(tracks), selected=len(tracks),
            avoided_previous_set=False,
        )
    eligible = _eligible_unique(tracks)
    checked_history = validate_history(history if history is not None else empty_history())
    limit = min(requested, len(eligible))
    known = [song_key(track) in previous for track in eligible]
    if any(known):
        check_new_songs(limit, known.count(False))
    old_left = limit - required_new(limit) if any(known) else limit
    if limit >= len(eligible):
        selected = list(eligible)
        avoided = False
    else:
        generator = rng or random.SystemRandom()
        identities = [_track_id(track) for track in eligible]
        weights = _weights(identities, checked_history)
        remaining = list(zip(eligible, weights, known))
        selected = []
        # Die Hälfte-Regel schließt eine gleiche Auswahl bereits aus.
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
