"""Begrenzte Renderreserve mit gemeinsamem Playlist-Plan und RAM-Ergebnis.

Ein Erfolg liefert den gesamten neu aufgebauten Playlistzustand. Aufrufer
duerfen nicht nur das Audio uebernehmen und alte Mixpunkte anzeigen.
"""
from dataclasses import asdict, dataclass
from collections.abc import Mapping
from collections import Counter
import json

from .playlist import (PlaylistGenerationResult, rebuild_result_for_order,
                       _resolve_track_genre, _normalize_energy_direction)
from .pair_candidates import rank_pair_candidates, MAX_RESERVE_COMBINATIONS
from .candidate_choices import schluessel
from .transition_renderer import (TransitionClipSpec, BeatSyncError, TransitionLoudnessError, TransitionHarmonyError,
                                  ReferenceDeckABeatSyncError, deck_a_window_key)
from .hearing_playback import render_wav_bytes, MAX_PLAYBACK_BYTES


@dataclass(frozen=True)
class RenderSelection:
    playlist: PlaylistGenerationResult
    boundary_index: int
    spec: TransitionClipSpec
    audio: bytes
    rejected: tuple[tuple[str, str], ...]
    diagnostic_summary: dict | None = None


def summarize_preview_diagnostics(diagnostics):
    """Kompakte Diagnose, keine Freigabe und keine ungeprueften Nullwerte."""
    raw = diagnostics.get('local_blend_harmony')
    weighted = diagnostics.get('weighted_blend_harmony')
    proof = diagnostics.get('local_proof') or {}
    summary = {'technical_source_pcm_checked': (proof.get('source_binding') == 'current'
               and proof.get('technical_audio_gate_passed') is True
               and all((proof.get(side) or {}).get('pcm_sha256') for side in ('a','b'))),
               'musical_clearance': False}
    if isinstance(raw, list) and raw:
        summary['raw_counts'] = dict(Counter(w.get('status', 'unknown') for w in raw))
    if isinstance(weighted, dict):
        summary['weighted_status'] = weighted.get('status', 'unavailable')
        if weighted.get('status') in ('diagnostic_only_unconfirmed', 'not_needed_no_raw_uncertain_windows'):
            windows = weighted.get('windows')
            requested, covered = weighted.get('requested_frames'), weighted.get('covered_frames')
            if isinstance(windows, list) and type(requested) is int and type(covered) is int and 0 <= covered <= requested:
                summary['weighted_counts'] = dict(Counter(w.get('status', 'unknown') for w in windows))
                summary['requested_frames'], summary['covered_frames'] = requested, covered
    return summary


def _reserve_priority(candidate, original):
    """Gleiche Mixpunkte zuerst, bei anderen Punkten die Rangfolge behalten."""
    if (candidate.t_out, candidate.t_in) == (original.mix_out_a, original.mix_in_b):
        return 0, abs(candidate.overlap_sec - original.overlap)
    return 1, 0


def _neighbors_compatible(previous, updated, index, *, preserve):
    """Alle geplanten Kanten erhalten, im ersten Durchgang auch deren Pläne."""
    for position, recommendation in enumerate(previous):
        if position == index or recommendation.plan is None:
            continue
        if position >= len(updated) or updated[position].plan is None:
            return False
        if preserve and updated[position].plan != recommendation.plan:
            return False
    return True


def render_with_reserve(result, index, sources, checkpoint, *, render=render_wav_bytes, weighted_preview=False):
    """Beat- oder Lautheitsfehler erlauben Alternativen; IO/Abbruch bleiben Fehler.

    Standardplan zuerst, danach maximal 30 qualifizierte Kombinationen.
    Kein Persistieren von Kandidatenwahlen, kein Audio auf Datentraeger.
    Der Aufrufer muss seinen Worker gegen veraenderte GUI-Zustaende binden.
    """
    if (not isinstance(result, PlaylistGenerationResult) or type(index) is not int
            or not 0 <= index < len(result.recommendations)
            or not callable(checkpoint) or not callable(render)):
        raise ValueError('Ungueltiger Renderreserve-Auftrag')
    sources = tuple(dict(source) for source in sources)
    checkpoint()
    a, b = result.tracks[index:index+2]
    context = result.scoring_context_dict()
    genre = _resolve_track_genre(a)
    def profile(name):
        values = context.get(name, {})
        return values.get(genre, values.get('Unknown', {})) if isinstance(values, Mapping) else None
    choices = result.candidate_choice_snapshot_dict()
    pair_key = schluessel(a.filePath, b.filePath)
    order = [item.occurrence_id for item in result.occurrences]
    tried, rejected = set(), []
    failed_windows = set()

    def attempt(candidate_result):
        checkpoint()
        plan = candidate_result.recommendations[index].plan
        if plan is None:
            return None
        spec = TransitionClipSpec.from_plan(plan, a, b)
        identity = json.dumps(asdict(spec), sort_keys=True, allow_nan=False)
        window = deck_a_window_key(spec)
        if identity in tried or window in failed_windows:
            return None
        tried.add(identity)
        try:
            diagnostic_summary = None
            if weighted_preview:
                audio, diagnostics = render(asdict(spec), sources, capture_diagnostics=True,
                                            weighted_harmony_scope='unconfirmed')
                diagnostic_summary = summarize_preview_diagnostics(diagnostics)
            else:
                audio = render(asdict(spec), sources)
        except (BeatSyncError, TransitionLoudnessError, TransitionHarmonyError) as error:
            if window is not None and isinstance(error, ReferenceDeckABeatSyncError):
                failed_windows.add(window)
            rejected.append((identity, str(error)))
            checkpoint()
            return None
        checkpoint()
        if not isinstance(audio, bytes) or not 0 < len(audio) <= MAX_PLAYBACK_BYTES:
            raise ValueError('Ungueltige RAM-Ausgabe der Renderreserve')
        return RenderSelection(candidate_result, index, spec, audio, tuple(rejected), diagnostic_summary)

    selected = attempt(result)
    if selected is not None:
        return selected
    candidates = rank_pair_candidates(a, b, bpm_tolerance=result.bpm_tolerance,
        energy_direction=_normalize_energy_direction(context.get('energy_direction')),
        harmonic_strictness=context.get('harmonic_strictness', 7),
        allow_experimental=context.get('allow_experimental', True),
        tolerances=profile('candidate_tolerances_by_genre'),
        schema_rang=profile('candidate_schema_ranks_by_genre'),
        wahl=choices.get(pair_key, {}), max_combinations=MAX_RESERVE_COMBINATIONS,
        render_reserve=True)
    original = result.recommendations[index].plan
    if original is not None:
        candidates = sorted(candidates, key=lambda c: _reserve_priority(c, original))

    def rebuild(candidate, *, preserve):
        checkpoint()
        updated_choices = dict(choices)
        updated_choices[pair_key] = dict(t_out=candidate.t_out, t_in=candidate.t_in,
                                         blend_bars=candidate.blend_bars)
        updated = rebuild_result_for_order(result, order, updated_choices,
                                            cancel_check=checkpoint,
                                            reserve_index=index if preserve else None)
        if not _neighbors_compatible(result.recommendations, updated.recommendations,
                                     index, preserve=preserve):
            return None
        plan = updated.recommendations[index].plan
        if (plan is None or abs(plan.mix_out_a-candidate.t_out) > 1e-9
                or abs(plan.mix_in_b-candidate.t_in) > 1e-9
                or abs(plan.overlap-candidate.overlap_sec) > 1e-9):
            return None  # Die spielbare Playlistkette hat Vorrang vor Einzelwahl.
        return updated

    # Nur zurückgestellte Kandidaten erneut planen, keine Audiofehler wiederholen.
    for preserve in (True, False):
        deferred = []
        for candidate in candidates:
            updated = rebuild(candidate, preserve=preserve)
            if updated is None:
                if preserve and len(result.recommendations) > 1:
                    deferred.append(candidate)
                continue
            selected = attempt(updated)
            if selected is not None:
                return selected
        candidates = deferred
    raise BeatSyncError(
        f'Kein Kandidat bestand die Audioprüfung in der begrenzten Reserve ({len(tried)} Specs)'
    )
