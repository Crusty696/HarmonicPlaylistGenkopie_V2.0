"""Einmalige Zusammenführung der HPG-Historien verschiedener Qt-Startnamen."""
from __future__ import annotations

import json
from pathlib import Path

from .caching import file_lock
from .hearing_ratings import TRANSITION_RATINGS_FORMAT, TRANSITION_RATINGS_KEYS
from .playlist_selection import (
    _atomic_write, load_last_songs, load_transition_rotation, validate_history,
)

_RATINGS = "transition_ratings.json"
_PAIRS = "playlist_transition_history.json"
_SONGS = "playlist_last_songs.json"
_EXPORTS = "playlist_export_history.json"
_FILES = (_RATINGS, _PAIRS, _SONGS, _EXPORTS)
_DONE = {"version": 1, "complete": True}


def _read(path: Path) -> dict:
    def unique(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError(f"Doppelter Schlüssel in {path}")
        return result

    try:
        data = json.loads(path.read_bytes().decode("utf-8"), object_pairs_hook=unique)
        if not isinstance(data, dict):
            raise ValueError("JSON-Objekt erwartet")
        # Python akzeptiert im JSON auch NaN und unendliche Werte.
        json.dumps(data, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError) as error:
        raise ValueError(f"Historie nicht lesbar: {path}") from error
    return data


def _merge(name: str, directories: list[Path]) -> dict | None:
    # Bei gleichem Zeitstempel gewinnt das bereits vorhandene Ziel.
    sources = []
    for directory in directories:
        path = directory / name
        try:
            modified = path.stat().st_mtime_ns
        except FileNotFoundError:
            continue
        sources.append((modified, path))
    if not sources:
        return None
    sources.sort(key=lambda row: row[0])
    ratings, pairs, exported = {}, {}, {}
    for modified, path in sources:
        data = _read(path)
        if name == _RATINGS:
            if (set(data) != TRANSITION_RATINGS_KEYS
                    or data["format"] != TRANSITION_RATINGS_FORMAT
                    or not isinstance(data["ratings"], dict)):
                raise ValueError(f"Unbekanntes Bewertungsformat: {path}")
            for key, record in data["ratings"].items():
                if not isinstance(record, dict) or (key in ratings and ratings[key] != record):
                    raise ValueError(f"Ungültige oder widersprüchliche Bewertung: {path}")
                ratings[key] = record
            result = {"format": TRANSITION_RATINGS_FORMAT, "ratings": ratings}
        elif name == _PAIRS:
            counts, order = load_transition_rotation(path)
            for pair, count in counts.items():
                pairs[pair] = max(pairs.get(pair, 0), count)
            result = {"version": 1, "last_order": order,
                      "pairs": [[*a, *b, count] for (a, b), count in sorted(pairs.items())]}
        elif name == _SONGS:
            load_last_songs(path)
            # Auch alte Schlüssel, die der Leser normalisiert, im Original behalten.
            result = data
        else:
            checked = validate_history(data)
            for key, timestamp in checked["last_exported"].items():
                exported[key] = max(exported.get(key, 0), timestamp)
            result = {**checked, "last_exported": exported}
        if path.stat().st_mtime_ns != modified:
            raise OSError(f"Historie während der Übernahme geändert: {path}")
    return result


def migrate_history(root: Path, *, legacy_dir: Path | None = None) -> Path:
    """Alle HPG-Einstiege warten auf denselben Abschluss vor dem ersten Zugriff.

    Die Zwischenfassung fixiert den vollständigen Stand vor dem ersten Austausch.
    Nach einem Abbruch schreibt der nächste Start exakt denselben Stand zu Ende.
    """
    target = Path(root) / "HPG"
    marker = target / ".history-v1.json"
    with file_lock(str(target / ".history-v1.lock"), timeout=15):
        try:
            state = _read(marker)
        except FileNotFoundError:
            directories = [Path(root) / app for app in ("python", "pythonw", "HarmonicPlaylistGenerator")]
            if legacy_dir is not None:
                directories.append(Path(legacy_dir))
            directories = list(dict.fromkeys(d for d in directories if d != target)) + [target]
            pending = {name: value for name in _FILES
                       if (value := _merge(name, directories)) is not None}
            state = {"version": 1, "pending": pending}
            _atomic_write(marker, state)
        if state == _DONE:
            return target
        pending = state.get("pending")
        if (set(state) != {"version", "pending"} or state["version"] != 1
                or not isinstance(pending, dict) or not pending.keys() <= set(_FILES)
                or any(not isinstance(data, dict) for data in pending.values())):
            raise ValueError(f"Unbekannter Übernahmestand: {marker}")
        for name, data in pending.items():
            _atomic_write(target / name, data)
        _atomic_write(marker, _DONE)
    return target
