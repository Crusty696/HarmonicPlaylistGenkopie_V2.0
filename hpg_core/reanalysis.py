"""Vom Benutzer ausgelöster Rekordbox-Vergleich und gezielter Austausch einzelner Analysen."""
from __future__ import annotations

import logging
import os
from contextlib import ExitStack
from dataclasses import dataclass, replace

from . import analysis, caching
from .ai_models import cue_service
from .ai_models.native_track_beats import needs_refiner_repair
from .genres import resolve_track_genre
from .parallel_analyzer import ParallelAnalyzer
from .playlist_search import key_code
from .rekordbox_importer import RekordboxImporter, is_rekordbox_running
from .rekordbox_readonly import ReadOnlyRekordboxError, open_rekordbox_readonly
from .ui.display_status import track_usability_reason

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RekordboxChange:
    path: str
    title: str
    reasons: tuple[str, ...]
    selectable: bool


@dataclass(frozen=True)
class RekordboxCheck:
    available: bool
    changes: tuple[RekordboxChange, ...]
    unchanged: int
    not_analyzed: int
    errors: tuple[str, ...]
    cancelled: bool


@dataclass(frozen=True)
class ReanalysisResult:
    path: str
    title: str
    status: str
    before: dict | None
    after: dict | None
    message: str


def rekordbox_readable() -> bool:
    """Eine echte, begrenzte Leseprobe ohne den möglicherweise alten App-Reader."""
    if os.environ.get("HPG_DISABLE_REKORDBOX") or is_rekordbox_running():
        return False
    try:
        with open_rekordbox_readonly() as db:
            db.get_content(ID="0")
        return True
    except Exception:
        return False


def _progress(callback, done, total, path):
    if callback:
        try:
            callback(done, total, path)
        except Exception:
            logger.warning("Fortschritt konnte nicht angezeigt werden.")


def _saved(path):
    return analysis._reuse_saved_analysis(
        path, cue_service.core_fingerprint(), analysis.read_collection_metadata(path), read_only=True)


def _change(reader, path, old):
    title = old.title or os.path.basename(path)
    previous = old.rekordbox_signature.partition("|")[0]
    record = reader.get_track_data(path)
    if record is None:
        if previous:
            return RekordboxChange(path, title, ("Nicht mehr in Rekordbox gefunden",), False)
        return None
    if not previous:
        return RekordboxChange(path, title, ("neu in Rekordbox",), True)
    digest = reader.get_track_signature(path)
    if not digest or (record.content_id and any(
            status not in ("ok", "missing") for status in reader.get_track_read_status(path).values())):
        # Unlesbare ANLZ-Details sind kein Beleg für verschwundene Phrasen.
        # Cues stammen direkt aus der Datenbank und bleiben vergleichbar.
        cues_only = replace(record, content_id=None)
        if not analysis._current_mix_inputs_match(old, cues_only, reader, path):
            return RekordboxChange(path, title, ("Cues",), True)
        raise ValueError("Rekordbox-Details dieses Titels sind nicht vollständig lesbar.")
    # Im Hash fehlen automatische und unbenannte Cues sowie die Phrasen
    # zwischen der gerundeten Rekordbox-Dauer und dem echten Dateiende.
    if not analysis._current_mix_inputs_match(old, record, reader, path):
        cues = analysis.normalize_cues(record.cue_points, duration=old.duration)
        if old.grid_time_offset_ms:
            cues = analysis.shift_cues(cues, old.grid_time_offset_ms, duration=old.duration)
        reason = "Cues" if cues != old.cue_points else "Raster/Phrasen"
        return RekordboxChange(path, title, (reason,), True)
    if previous == digest:
        return None
    display = getattr(old, "_rb_display", None)
    if previous in analysis._compatible_rb_keys(
            reader, path, record, digest, allow_rating=True, previous=(display,)):
        return None
    return RekordboxChange(path, title, ("Rekordbox-Daten geändert",), True)


def find_rekordbox_changes(paths, *, cancel, progress=None) -> RekordboxCheck:
    paths = tuple(dict.fromkeys(map(os.fspath, paths)))
    changes, errors = [], []
    unchanged = not_analyzed = 0
    unavailable = RekordboxCheck(False, (), 0, 0, ("Bitte Rekordbox schließen und erneut versuchen.",), False)
    if cancel.is_set():
        return RekordboxCheck(False, (), 0, 0, (), True)
    if not rekordbox_readable():
        return unavailable
    reader = None
    try:
        reader = RekordboxImporter()
        if reader.db is None:
            return unavailable
        for done, path in enumerate(paths, 1):
            if cancel.is_set():
                break
            try:
                old = _saved(path)
                if old is None:
                    not_analyzed += 1
                else:
                    change = _change(reader, path, old)
                    if change is None:
                        unchanged += 1
                    else:
                        changes.append(change)
            except Exception as error:
                if isinstance(error, ReadOnlyRekordboxError):
                    if not rekordbox_readable():
                        return unavailable
                    # Ein gesperrter ANLZ-Pfad schließt ebenfalls den Reader.
                    # Diesen Titel überspringen, die folgenden separat lesen.
                    if reader.db is None:
                        reader = RekordboxImporter()
                errors.append(f"{os.path.basename(path)} konnte nicht verglichen werden.")
            if reader.db is None:
                return unavailable
            _progress(progress, done, len(paths), path)
    except Exception:
        return unavailable
    finally:
        if reader is not None:
            reader.close()
    return RekordboxCheck(True, tuple(changes), unchanged, not_analyzed, tuple(errors), cancel.is_set())


def _summary(track):
    if track is None:
        return None
    reason = track_usability_reason(track)
    return dict(bpm=track.bpm, key=key_code(track), genre=resolve_track_genre(track),
                usable=reason is None, reason=reason, grid_source=track.beatgrid_source)


def _replace(path, track, status, cancel, previous=None):
    if track is None:
        if status.startswith("[TIMEOUT]"):
            raise TimeoutError()
        raise ValueError("Die Analyse ist fehlgeschlagen.")
    if (track.filePath != path or getattr(track, "analysis_origin", None) != "fresh"
            or getattr(track, "_analysis_cacheable", False) is not True
            or track.analysis_mode not in caching.VALID_ANALYSIS_MODES
            or needs_refiner_repair(track.native_beat_analysis)):
        raise ValueError("Die neue Analyse ist unvollständig.")
    key = getattr(track, "_analysis_cache_key", None)
    if (not key or key != caching.generate_cache_key(path, track.rekordbox_signature)
            or not track.rekordbox_signature.endswith("|neural:" + cue_service.core_fingerprint())
            or not caching.saved_measurements_match(
                track.rekordbox_signature, analysis.read_collection_metadata(path))):
        raise ValueError("Die Datei oder ihre Analysedaten haben sich geändert.")
    after = _summary(track)
    if previous and previous["usable"] and not after["usable"]:
        # Davids Entscheidung: Ein nutzbarer Titel wird durch Neurechnen nie gesperrt.
        raise ValueError(f"Die neue wäre gesperrt ({after['reason']}).")
    if not caching.cache_track(key, track, replace_cancel=cancel):
        raise ValueError("Die neue Analyse konnte nicht sicher gespeichert werden.")
    return after


def reanalyze(paths, *, cancel, progress=None, use_rekordbox: bool) -> tuple[ReanalysisResult, ...]:
    """Nur der Elternprozess darf ein fertig geprüftes Einzelergebnis ersetzen."""
    paths = tuple(dict.fromkeys(map(os.fspath, paths)))
    results = {}
    before = {}
    titles = {path: os.path.basename(path) for path in paths}

    source_lost = False
    reader = None
    unavailable = "Rekordbox ist nicht mehr lesbar. Bitte Rekordbox schließen und erneut versuchen."

    def check_source(path, track):
        nonlocal source_lost, reader
        if use_rekordbox and (source_lost or not rekordbox_readable()):
            source_lost = True
            raise ValueError(unavailable)
        if track is None:
            return
        has_record = bool(track.rekordbox_signature.partition("|")[0])
        if not use_rekordbox:
            if has_record:
                raise ValueError("Die Analyse enthält unerwartet Rekordbox-Daten.")
        elif not has_record:
            # Auch ein ausgefallener Worker-Reader kann ein reines Audioergebnis
            # liefern. Nur übernehmen, wenn der Titel wirklich keinen Treffer hat.
            if reader is None:
                reader = RekordboxImporter()
                resources.callback(reader.close)
            record = reader.get_track_data(path)
            if reader.db is None:
                source_lost = True
                raise ValueError(unavailable)
            if record is not None:
                raise ValueError("Die Rekordbox-Daten dieses Titels fehlen in der neuen Analyse.")

    def finished(path, track=None, status="", failure=""):
        if path in results or path not in titles:
            return
        after = None
        if not failure and not cancel.is_set():
            try:
                check_source(path, track)
                after = _replace(path, track, status, cancel, before.get(path))
            except TimeoutError:
                failure = "Die Zeit für diesen Titel ist abgelaufen."
            except ValueError as error:
                failure = str(error)
            except Exception:
                failure = "Die neue Analyse konnte nicht geprüft oder gespeichert werden."
        if after is not None:
            state, message = "replaced", "Neue Analyse gespeichert."
        else:
            kept = "Alte Analyse behalten." if before.get(path) is not None else "Keine neue Analyse gespeichert."
            if cancel.is_set():
                state, message = "cancelled", "Abgebrochen. " + kept
            else:
                state, message = "kept", kept + " " + failure
        results[path] = ReanalysisResult(path, titles[path], state, before.get(path), after, message)
        _progress(progress, len(results), len(paths), path)

    pending = []
    failure = "Die Analyse lieferte kein Ergebnis."
    try:
        for path in paths:
            if cancel.is_set():
                break
            try:
                old = _saved(path)
                before[path] = _summary(old)
                if old and old.title:
                    titles[path] = old.title
                pending.append(path)
            except Exception:
                finished(path, failure="Die bisherige Analyse konnte nicht gelesen werden.")
        if pending and not cancel.is_set():
            source_lost = use_rekordbox and not rekordbox_readable()
            if not source_lost:
                with ExitStack() as resources:
                    ParallelAnalyzer().analyze_files(
                        pending, cache_policy="fresh", use_rekordbox=use_rekordbox,
                        result_callback=finished, cancel_callback=lambda: cancel.is_set() or source_lost)
    except TimeoutError:
        failure = "Die Zeit für die Analyse ist abgelaufen."
    except Exception:
        failure = "Die Analyse wurde unterbrochen."
    for path in paths:
        if path not in results:
            finished(path, failure=unavailable if source_lost else failure)
    return tuple(results[path] for path in paths)
