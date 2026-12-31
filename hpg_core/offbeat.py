"""Optionale Offbeat-Messung im Analyse-Worker, getrennt von der Track-Datenbank."""
from __future__ import annotations

from collections import Counter
from contextlib import ExitStack
import logging
import sqlite3

from .genres import PSYTRANCE_WORLD, genre_world
from .track_filter import filter_tracks

logger = logging.getLogger(__name__)
LABELS = {"offbeat": "Offbeat", "mixed": "Gemischt", "other": "Anderes Muster", "unknown": "Unklar"}
FILTER_MODES = ("strict", "mixed")
MODES = ("off", "show", *FILTER_MODES)
_CACHE_ERRORS = (sqlite3.Error, OSError, ValueError)
_UNKNOWN = ("unknown", ())


def summary(tracks) -> str:
    counts = Counter(t._offbeat_result[0] for t in tracks if getattr(t, "_offbeat_result", None))
    return " · ".join(f"{name} {counts[key]}" for key, name in LABELS.items())


def selection(tracks, mode):
    """Unbekannte Ergebnisse nie als Ersatz für fehlende Treffer nachziehen."""
    if mode in ("off", "show"):
        return tracks
    if mode not in FILTER_MODES:
        raise ValueError("Unbekannter Offbeat-Filter")
    allowed = ("offbeat", "mixed") if mode == "mixed" else ("offbeat",)
    return [t for t in tracks if genre_world(t) == PSYTRANCE_WORLD
            and getattr(t, "_offbeat_result", _UNKNOWN)[0] in allowed]


def analyze(tracks, settings, cancelled, status):
    """Nur neue Playlistläufe. Kein weiterer Scan, kein Schreiben der Trackobjekte in den Audio-Cache."""
    for track in tracks:
        if hasattr(track, "_offbeat_result"):
            del track._offbeat_result
    if settings.get("offbeat_mode", "off") == "off":
        return ""
    from .offbeat_cache import OffbeatCache
    from .offbeat_dsp import classify

    candidates = filter_tracks(
        tracks, genres=settings.get("genre_filter", ()),
        bpm_values=settings.get("bpm_values", ()), bpm_range=settings.get("bpm_range"),
    )
    psy = [t for t in candidates if genre_world(t) == PSYTRANCE_WORLD]
    if not psy:
        return "Keine Psytrance-Titel in der Auswahl."
    hits = failures = 0
    with ExitStack() as stack:
        def cache_error(error):
            logger.warning("Offbeat-Cache nicht verfügbar: %s", error)
            status("Offbeat-Ergebnisse können in diesem Lauf nicht gespeichert werden.")

        try:
            cache = stack.enter_context(OffbeatCache())
        except _CACHE_ERRORS as error:
            cache_error(error)
            cache = None
        for i, track in enumerate(psy, 1):
            if cancelled():
                raise InterruptedError("Offbeat-Analyse abgebrochen")
            if i == 1 or i % 5 == 0 or i == len(psy):
                status(f"Psytrance-Offbeat · {i} von {len(psy)} · {hits} aus Cache")
            key = OffbeatCache.key(track)
            track._offbeat_result = _UNKNOWN
            if key is None:
                continue
            result = None
            if cache is not None:
                try:
                    result = cache.get(key)
                except _CACHE_ERRORS as error:
                    cache_error(error)
                    cache = None
            hit = result is not None
            if not hit:
                try:
                    result = classify(track, cancelled)
                except InterruptedError:
                    raise
                except (ValueError, OSError, RuntimeError, ArithmeticError) as error:
                    logger.warning("Offbeat-Messung nicht möglich: %s", error)
                    failures += 1
                    continue
            if cancelled():
                raise InterruptedError("Offbeat-Analyse abgebrochen")
            if OffbeatCache.key(track) != key:
                failures += 1
                continue
            if hit:
                hits += 1
            elif cache is not None:
                try:
                    cache.put(key, result)
                except _CACHE_ERRORS as error:
                    cache_error(error)
                    cache = None
            track._offbeat_result = result
        note = f"{summary(psy)} · {hits} aus Cache"
        if cache is None:
            note += " · Offbeat-Speicherung nicht verfügbar"
        if failures:
            note += f" · {failures} Messfehler"
        logger.info("Psytrance-Offbeat: %s", note)
        return note
