"""Ersatztitel fuer ein geladenes Set aus dem vorhandenen Analyse-Cache."""
import json
import logging
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from . import caching
from .genres import resolve_track_genre
from .models import Track, is_valid_bpm

logger = logging.getLogger(__name__)


def _read_only_uri(path: str) -> str:
    uri = Path(path).absolute().as_uri()
    if not uri.startswith("file:///"):  # UNC-Pfad
        uri = "file:////" + uri[len("file://"):]
    return uri + "?mode=ro"


def _style_rows(styles, cancelled):
    """Pfad, Schluessel und Signatur aller Cachezeilen der gesuchten Stile."""
    if not os.path.isfile(caching.CACHE_FILE):
        raise ValueError("Ersatztitel nicht verfügbar: Es gibt noch keinen Analyse-Cache.")
    try:
        connection = sqlite3.connect(_read_only_uri(caching.CACHE_FILE), uri=True, timeout=2.0)
        try:
            marker = connection.execute(
                "SELECT filepath, version, data FROM cache WHERE key = 'version'").fetchone()
            if not caching._cache_marker_is_current(marker):
                raise ValueError("Ersatztitel nicht verfügbar: Der Analyse-Cache gehört zu "
                                 "einer anderen HPG-Version.")
            rows = []
            for key, path, detected, tag, signature in connection.execute(
                "SELECT key, filepath, json_extract(data, '$.detected_genre'),"
                " json_extract(data, '$.genre'), json_extract(data, '$.rekordbox_signature')"
                " FROM cache WHERE key <> 'version'"
                " AND CASE WHEN version = ? THEN json_valid(data) ELSE 0 END ORDER BY rowid",
                (caching.CACHE_VERSION,),
            ):
                cancelled()
                if (isinstance(path, str) and isinstance(signature, str)
                        and resolve_track_genre(SimpleNamespace(
                            detected_genre=detected, genre=tag)) in styles):
                    rows.append((key, path, signature))
            return rows
        finally:
            connection.close()
    except InterruptedError:  # ist selbst ein OSError
        raise
    except (sqlite3.Error, OSError) as error:
        raise ValueError(f"Ersatztitel nicht verfügbar: Analyse-Cache nicht lesbar ({error}).") from error


def load_replacement_library(base, cancel_check=None) -> list[Track]:
    """Alle aktuell gueltig analysierten Titel der Stile von ``base.tracks``.

    Liest nur: keine Analyse, kein Audio, kein Schreiben in den Cache. Enthaelt
    auch Titel des Sets selbst. Veraltete, geaenderte oder fehlende Quellen und
    Analysen eines anderen Producers zaehlen nicht.

    ValueError nennt den Grund, wenn kein Titel ausserhalb des Sets bleibt.
    InterruptedError, sobald ``cancel_check`` True liefert.
    """
    def cancelled():
        if cancel_check is not None and cancel_check():
            raise InterruptedError()

    cancelled()
    styles = {resolve_track_genre(track) for track in base.tracks} - {"Unknown"}
    if not styles:
        raise ValueError("Ersatztitel nicht verfügbar: Das Set enthält keinen Titel mit bekanntem Stil.")
    rows = _style_rows(styles, cancelled)

    from .ai_models import cue_service
    try:
        producer = "|neural:" + cue_service.core_fingerprint()
    except Exception as error:
        raise ValueError(f"Ersatztitel nicht verfügbar: Analyseversion nicht bestimmbar ({error}).") from error

    library = {}
    for key, path, signature in rows:
        cancelled()
        # Guenstige Vorauswahl: Zeile passt zu Producer und heutigem Dateistand.
        if (not signature.endswith(producer) or not os.path.isfile(path)
                or caching.generate_cache_key(path, signature) != key):
            continue
        # Verbindlich ist derselbe Nur-Cache-Weg wie in der Analyse. Er bestimmt
        # die Quellsignatur (Rekordbox, DJ Mix Analyser) neu und prueft die Zeile.
        from .analysis import analyze_track
        track = analyze_track(path, cache_policy="only")
        if (track is not None and is_valid_bpm(track.bpm)
                and resolve_track_genre(track) in styles):
            library[track.track_id] = track
    cancelled()

    names = ", ".join(sorted(styles))
    logger.info("Ersatztitel fuer %s: %d von %d Cachezeilen aktuell", names, len(library), len(rows))
    if not set(library) - {track.track_id for track in base.tracks}:
        raise ValueError(f"Keine aktuell analysierten Ersatztitel für {names} vorhanden.")
    return list(library.values())
