"""Reine Anzeige- und Statuslogik fuer Punkte 1, 4, 6 und 7 ohne Qt-Widgets."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence

from .. import genre_sound as _genre_sound
from ..downbeat import DOWNBEAT_RELIABLE_MIN
from ..genres import genre_world as _genre_world
from ..models import is_valid_bpm
from ..pair_candidates import _phrase_points_usable
from ..playlist_results import PlaylistGenerationResult
from ..rating_scale import NOTES


@dataclass(frozen=True)
class BlockedTrackInfo:
    title: str
    file_path: str
    reason: str


@dataclass(frozen=True)
class TrackUsabilitySummary:
    total: int
    usable: int
    blocked: int
    blocked_items: tuple[BlockedTrackInfo, ...]


def _bar_block_reason(diagnostics: dict) -> str:
    if isinstance(diagnostics, dict):
        anchor = diagnostics.get("anchor")
        comp = anchor.get("bar_position_comparison") if isinstance(anchor, dict) else None
        if isinstance(comp, dict):
            status = str(comp.get("status") or "").strip().lower()
            reason = str(comp.get("reason") or "").strip().lower()
            if status == "candidate_rotation" or reason == "candidate_rotation":
                return "Taktposition weicht von Modellprüfung ab (Taktrotation)"
            if reason in {"rotation_disagreement", "bar_conflict"} or status in {"rotation_disagreement", "bar_conflict"}:
                return "Taktposition widersprüchlich"
    return "Taktposition nicht sicher bestätigt"


def track_usability_reason(track) -> str | None:
    """Prueft mit derselben Regel wie die Suche, ob ein Titel nutzbar ist.

    Gibt ``None`` zurueck, wenn der Titel nutzbar ist, sonst einen Grund in
    Alltagssprache ohne Aufforderung zu Rekordbox-Aktionen.
    """
    if not is_valid_bpm(getattr(track, "bpm", None)):
        return "Tempo (BPM) ungültig oder nicht erkannt"

    if not hasattr(track, "bar_position_usage_blocked"):
        return "Takt noch nicht analysiert"

    if _phrase_points_usable(track):
        return None

    if getattr(track, "bar_position_usage_blocked", False):
        return _bar_block_reason(getattr(track, "measurement_diagnostics", None) or {})

    status = str(getattr(track, "beatgrid_status", "unknown") or "unknown").strip().lower()
    downbeat_conf = float(getattr(track, "downbeat_confidence", 0.0) or 0.0)
    if status in {"mismatch", "phasemismatch", "unverifiable"}:
        return "Takt nicht sicher erkannt (Taktraster nicht bestätigt)"
    if downbeat_conf < DOWNBEAT_RELIABLE_MIN:
        return "Takt nicht sicher erkannt"
    return "Kein sicherer Taktanfang erkannt"


def summarize_track_usability(tracks: Iterable[object]) -> TrackUsabilitySummary:
    total = 0
    usable = 0
    blocked_items: list[BlockedTrackInfo] = []
    for track in tracks:
        total += 1
        reason = track_usability_reason(track)
        if reason is None:
            usable += 1
        else:
            title = str(getattr(track, "title", "") or getattr(track, "fileName", "") or "Unbekannt")
            file_path = str(getattr(track, "filePath", "") or "")
            blocked_items.append(BlockedTrackInfo(title=title, file_path=file_path, reason=reason))
    return TrackUsabilitySummary(
        total=total,
        usable=usable,
        blocked=len(blocked_items),
        blocked_items=tuple(blocked_items),
    )


def format_usability_line(summary: TrackUsabilitySummary) -> str:
    if summary.total == 0:
        return "Noch keine Titel geladen."
    return f"{summary.usable} nutzbar · {summary.blocked} gesperrt (von {summary.total} Titeln)"


def genre_source_label(track) -> str:
    """Gibt die sichtbare Herkunft der Genre-Angabe zurueck (nie 'automatisch erkannt')."""
    source = str(getattr(track, "genre_source", "") or "").strip().lower()
    if source == "id3_tag":
        return "aus Datei"
    if source == "audio_analysis":
        return "am Ton erkannt"
    return ""


def format_genre_with_source(effective_genre: str, track) -> str:
    genre_text = str(effective_genre or "").strip()
    source_text = genre_source_label(track)
    if not genre_text:
        return source_text
    if source_text:
        return f"{genre_text} ({source_text})"
    return genre_text


def genre_contradiction_world(track) -> str | None:
    """Liest den Genre-Widerspruch aus hpg_core.genre_sound ohne das Genre zu aendern."""
    return _genre_sound.genre_contradiction(track)


def genre_contradiction_message(file_world: str, sound_world_name: str) -> str:
    world_text = str(file_world or "").strip() or "Unbekannt"
    return (
        f"Nach der Datei gehört der Titel zu {world_text}, der Klang ähnelt eher {sound_world_name}. "
        "Die App benutzt weiter das Genre aus der Datei."
    )


def format_genre_display(
    effective_genre: str,
    track,
    contradiction: str | None = None,
) -> tuple[str, str]:
    """Liefert (Anzeigetext, Tooltip) fuer ein Genre inkl. optionalem Warnzeichen."""
    base = format_genre_with_source(effective_genre, track)
    if contradiction:
        file_world = _genre_world(track, by_tempo=False) or effective_genre
        return (
            f"⚠ {base}" if base else "⚠",
            genre_contradiction_message(file_world, contradiction),
        )
    source_hint = genre_source_label(track)
    tooltip = f"Genre: {effective_genre} ({source_hint})" if source_hint else ""
    return base, tooltip


def _norm_path(path: object) -> str:
    text = str(path or "").strip()
    if not text:
        return ""
    return os.path.normcase(os.path.normpath(text))


def default_transition_ratings_path() -> Path | None:
    """Liest den Standardpfad der gespeicherten Uebergangsbewertungen."""
    try:
        from PyQt6.QtCore import QCoreApplication, QStandardPaths

        app = QCoreApplication.instance()
        base = (app.property("hpgHistoryDirectory") if app else None) or (
            QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        )
        if base:
            return Path(base) / "transition_ratings.json"
    except Exception:
        pass
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        return Path(appdata) / "HPG" / "transition_ratings.json"
    return None


def load_heard_transition_notes(data_path: Path | None = None) -> dict[tuple[str, str, str], int]:
    """Liest gespeicherte Hoernoten (1..5) je (from_path, to_path, repr(plan)) nur lesend."""
    path = data_path if data_path is not None else default_transition_ratings_path()
    if path is None or not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    ratings = raw.get("ratings")
    if not isinstance(ratings, dict):
        return {}
    from ..transition_index import rating_source_matches

    heard: dict[tuple[str, str, str], int] = {}
    latest = {}
    for pair_id, record in ratings.items():
        if not isinstance(record, dict):
            continue
        note = record.get("note")
        if type(note) is not int or note not in NOTES:
            continue
        source = record.get("source")
        if not isinstance(source, dict):
            continue
        if not rating_source_matches(pair_id, source):
            continue
        from_key = _norm_path(source.get("from_path"))
        to_key = _norm_path(source.get("to_path"))
        plan_key = str(source.get("plan") or "").strip()
        if from_key and to_key and plan_key and plan_key != "None":
            # Verschiedene Renderings desselben Plans haben eigene IDs.
            # Die JSON-Datei ist nach ID sortiert, nicht nach Bewertungszeit.
            key = (from_key, to_key, plan_key)
            try:
                stamp = datetime.fromisoformat(record.get("rated_at"))
                stamp = stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError, OverflowError):
                stamp = datetime.min.replace(tzinfo=timezone.utc)
            if key not in latest or stamp >= latest[key]:
                latest[key] = stamp
                heard[key] = note
    return heard


def heard_note_for_transition(rec, heard_notes: dict[tuple[str, str, str], int]) -> int | None:
    if rec is None or not heard_notes:
        return None
    plan = getattr(rec, "plan", None)
    if plan is None:
        return None
    from_track = getattr(rec, "from_track", None)
    to_track = getattr(rec, "to_track", None)
    if from_track is None or to_track is None:
        return None
    key = (
        _norm_path(getattr(from_track, "filePath", "")),
        _norm_path(getattr(to_track, "filePath", "")),
        repr(plan),
    )
    return heard_notes.get(key)


def count_heard_transitions(recommendations: Sequence[object], heard_notes: dict[tuple[str, str, str], int]) -> tuple[int, int]:
    """Liefert (geplante_uebergaenge, davon_durch_hoeren_bewertet)."""
    planned = [rec for rec in (recommendations or ()) if getattr(rec, "plan", None) is not None]
    rated = sum(1 for rec in planned if heard_note_for_transition(rec, heard_notes) is not None)
    return len(planned), rated


def score_hearing_notice(total_transitions: int, rated_transitions: int) -> str:
    """Einheitlicher Hinweis zu berechneten vs. durch Hoeren bestaetigten Noten."""
    if total_transitions <= 0 or rated_transitions <= 0:
        return "Übergangsnoten: berechnet, nicht durch Hören bestätigt."
    if rated_transitions >= total_transitions:
        return f"Übergangsnoten: alle {total_transitions} durch Hören bewertet."
    return (
        f"Übergangsnoten: {rated_transitions} von {total_transitions} durch Hören bewertet, "
        "übrige berechnet, nicht durch Hören bestätigt."
    )


def format_search_summary(result: PlaylistGenerationResult | None) -> str:
    """Formatiert die Such- und Strategie-Ergebnisfelder aus PlaylistGenerationResult."""
    if result is None:
        return ""
    if not isinstance(result, PlaylistGenerationResult):
        raise TypeError("result muss ein PlaylistGenerationResult sein")

    sentences: list[str] = []

    if result.strategy_met is True:
        sentences.append("Strategieverlauf eingehalten.")
    elif result.strategy_met is False:
        reason = result.strategy_reason.strip().rstrip(".")
        if reason:
            sentences.append(f"Strategieverlauf nicht eingehalten: {reason}.")
        else:
            sentences.append("Strategieverlauf nicht eingehalten.")
    elif result.strategy_reason.strip():
        # Ohne vorgegebene Grenze nur beschreiben, nicht urteilen.
        sentences.append(f"Verlauf: {result.strategy_reason.strip().rstrip('.')}.")

    if result.key_violations == 1:
        sentences.append("1 Verstoß gegen die Tonartregel.")
    elif result.key_violations > 1:
        sentences.append(f"{result.key_violations} Verstöße gegen die Tonartregel.")

    if result.unknown_keys == 1:
        sentences.append("1 Titel ohne Tonart.")
    elif result.unknown_keys > 1:
        sentences.append(f"{result.unknown_keys} Titel ohne Tonart.")

    if result.lists_compared > 0 or result.search_seconds > 0.0:
        sec_text = f"{result.search_seconds:.1f}".replace(".", ",")
        list_word = "ganze Liste" if result.lists_compared == 1 else "ganze Listen"
        sentences.append(f"{result.lists_compared} {list_word} verglichen ({sec_text} s).")

    return " ".join(sentences)
