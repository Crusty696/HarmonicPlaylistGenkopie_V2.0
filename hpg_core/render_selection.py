"""Begrenzte Renderreserve mit gemeinsamem Playlist-Plan und RAM-Ergebnis.

Ein Erfolg liefert den gesamten neu aufgebauten Playlistzustand. Aufrufer
duerfen nicht nur das Audio uebernehmen und alte Mixpunkte anzeigen.
"""
from dataclasses import asdict, dataclass, field, replace
from collections.abc import Mapping
from collections import Counter
import json

from .playlist import (PlaylistGenerationResult, rebuild_result_for_order,
                       _resolve_track_genre, _normalize_energy_direction,
                       calculate_playlist_quality, legacy_transition_metrics_for_snapshot,
                       _build_generation_result, _candidate_timing)
from .candidate_path import _candidate_link_consistent, _select_snapshot_path, _snapshot_flag
from .pair_candidates import rank_pair_candidates, MAX_RESERVE_COMBINATIONS
from .candidate_choices import schluessel
from .transition_renderer import (TransitionClipSpec, TransitionRejectedError,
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
    failed_timings: dict = field(default_factory=dict)  # Mixpunkt -> Grund


@dataclass(frozen=True)
class RejectedVariants:
    """Geprüfte Mixpunkte im offenen Set, für genau zwei bekannte Quellzustände.

    Nicht bestandene lässt die Automatik aus. Von Hand bleiben sie wählbar.
    """
    sources: tuple
    timings: dict = field(default_factory=dict)  # nicht bestandener Mixpunkt -> Grund
    passed: frozenset = frozenset()

    def blocks(self, candidate):
        return _candidate_timing(candidate) in self.timings


def add_rejections(records, pair, sources, timings, passed=None):
    """Ergänzt Prüfergebnisse eines Paars, alte gelten nur bei gleichen Quellen weiter.

    ``passed`` ist ein jetzt bestandener Mixpunkt. Er verliert seine Ablehnung.
    """
    old = records.pop(pair, None)
    if old is None or old.sources != sources:
        old = RejectedVariants(sources)
    known = {**old.timings, **timings}
    known.pop(passed, None)
    good = (old.passed | ({passed} if passed is not None else set())) - known.keys()
    if known or good:
        records[pair] = RejectedVariants(sources, known, good)


def forget_replaced_plans(records, old, new):
    """Verwirft Ergebnisse von Plänen einer geladenen Liste, die ``new`` nicht behält.

    Eine gespeicherte Liste kann eine frühere Mischart enthalten. Deren Ergebnis
    gilt nicht für den heute gebauten Plan mit denselben Zeiten.
    """
    def plans(result):
        return {(e.from_occurrence_id, e.to_occurrence_id): (e.recommendation.plan, _candidate_timing(e.selected))
                for e in result.boundaries if e.selected is not None and e.recommendation.plan is not None}

    kept = plans(new)
    for pair, plan in plans(old).items():
        if pair in records and kept.get(pair) != plan:
            record, (_, timing) = records[pair], plan
            records[pair] = replace(record, passed=record.passed - {timing},
                                    timings={t: r for t, r in record.timings.items() if t != timing})


def plain_reason(reason):
    """Grund einer nicht bestandenen Audioprüfung in Alltagssprache."""
    text = reason.lower()
    if "kick" in text and "messbar" in text or "deck-a-fenster" in text:
        return "Takt nicht bestätigt, kein klarer Bass-Schlag messbar"
    if "6 ms" in text or "taktphase" in text:
        return "Takt nicht bestätigt, die Bass-Schläge liegen nicht genau aufeinander"
    return reason


def short_reason(reason):
    """Derselbe Grund, kurz genug für eine Tabellenspalte."""
    plain = plain_reason(reason)
    if plain.startswith("Takt nicht bestätigt"):
        return "kein Bass-Schlag messbar" if "messbar" in plain else "Bass-Schläge versetzt"
    return "nicht bestanden"


def current_rejections(result, records):
    """Ordnet weiter benachbarte Vorkommen nach einem Edit ihren neuen Positionen zu."""
    from .transition_renderer import _source_state

    current = {}
    if records:
        for edge in result.boundaries:
            record = records.get((edge.from_occurrence_id, edge.to_occurrence_id))
            if record is None:
                continue
            pair = result.tracks[edge.index:edge.index + 2]
            sources = tuple(_source_state(t.filePath, probe=True) for t in pair)
            if None not in sources and sources == record.sources:
                current[edge.index] = record
    return current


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


def _fits_neighbors(base, index, choice):
    if choice is None:
        return False
    previous = base.boundaries[index-1].selected if index else None
    following = base.boundaries[index+1].selected if index+1 < len(base.boundaries) else None
    return ((previous is None or _candidate_link_consistent(
                previous, choice, base.tracks[index], base.tracks[index-1].bpm))
            and (following is None or _candidate_link_consistent(
                choice, following, base.tracks[index+1], base.tracks[index].bpm)))


def _pair_path(base, index, pair, checkpoint, neighbors, blocked):
    """Prüft die Kette vor dem Rendern, bei Bedarf mit frischen Nachbarrängen."""
    from .playlist import _rank_fixed_boundaries
    edges = base.boundaries
    choice = pair.boundaries[0].selected
    if choice is None:
        return None
    selected = [edge.selected for edge in edges]
    selected[index] = choice
    checks = sum(0 <= i < len(edges) and selected[i] is not None for i in (index-1, index+1))
    states = pair.path_stats.states_retained
    if _fits_neighbors(base, index, choice):
        return selected, checks, states, {}

    options = [edge.snapshots for edge in edges]
    options[index] = (choice,)
    for refresh in (False, True):
        if refresh:
            for i in (index-1, index+1):
                if not 0 <= i < len(edges):
                    continue
                if i not in neighbors:
                    neighbors[i] = _rank_fixed_boundaries(
                        base.occurrences[i:i+2], base.bpm_tolerance, base.scoring_context_dict(),
                        base.candidate_choice_snapshot_dict(), checkpoint, preferred={0: edges[i].selected})
                options[i] = neighbors[i][0][0]
        for position, record in blocked.items():
            options[position] = tuple(c for c in options[position] if not record.blocks(c))
        selected, _, checks, _, states = _select_snapshot_path(tuple(options), base.occurrences, checkpoint)
        if selected[index] == choice and all(not e.selected or c for e, c in zip(edges, selected)):
            return selected, checks, states, neighbors if refresh else {}
    return None


def _with_pair(base, index, pair, checkpoint, path):
    """Übernimmt die geprüfte Kette und baut nur geänderte Nachbarpläne neu."""
    edges = list(base.boundaries)
    selected, checks, states, neighbors = path
    for i, candidate in enumerate(selected):
        if i == index:
            updated = pair.boundaries[0]
        elif candidate == edges[i].selected:
            continue
        else:
            updated = _build_generation_result(
                run_id=base.run_id, mode=base.mode, occurrences=base.occurrences[i:i+2],
                input_tracks=2, invalid_bpm_excluded=0, bpm_tolerance=base.bpm_tolerance,
                context=base.scoring_context_dict(), choice_snapshot=base.candidate_choice_snapshot_dict(),
                preferred={0: candidate}, cancel_check=checkpoint,
                ranked_boundaries=neighbors.get(i)).boundaries[0]
            if updated.selected is None:
                return None
        edges[i] = replace(updated, index=i, recommendation=replace(updated.recommendation, index=i))

    metrics = tuple(edge.metrics for edge in edges)
    quality = calculate_playlist_quality(list(base.tracks), base.bpm_tolerance,
        base.scoring_context_dict(), transition_metrics=[legacy_transition_metrics_for_snapshot(m) for m in metrics])
    active = [edge.selected for edge in edges]
    present = sum(bool(edge.snapshots) for edge in edges)
    planned = sum(c is not None for c in active)
    segments = sum(c is not None and (i == 0 or active[i-1] is None) for i, c in enumerate(active))
    graph = replace(base.graph_stats, boundaries_with_candidates=present,
                    boundaries_without_candidates=len(edges)-present,
                    candidate_snapshots=sum(len(e.snapshots) for e in edges))
    path = replace(base.path_stats, with_candidates=present, planned=planned, unplanned=len(edges)-planned,
                   saved_honored=sum(bool(_snapshot_flag(c, "gespeicherte_wahl")) for c in active if c),
                   segments=segments, segment_restarts=max(0, segments-1), consistent_links=planned-segments,
                   link_checks=checks, states_retained=states, total_score=sum(c.score for c in active if c))
    return replace(base, boundaries=tuple(edges), metrics=metrics, graph_stats=graph, path_stats=path,
                   recommendations=tuple(edge.recommendation for edge in edges),
                   quality=tuple(sorted(quality.items())))


def render_with_reserve(result, index, sources, checkpoint, *, render=render_wav_bytes,
                        weighted_preview=False, preserve_neighbors=False, rejections=None):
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
    blocked = current_rejections(result, rejections)
    tried, rejected = set(), []
    failed_windows = set()
    reasons = {}
    failed_timings = {}
    neighbors = {}

    def by_hand(i):
        edge = result.boundaries[i] if 0 <= i < len(result.boundaries) else None
        return edge is not None and edge.selected is not None and bool(
            _snapshot_flag(edge.selected, "gespeicherte_wahl"))

    def attempt(candidate_result, *, pair_only=False, accept=False):
        checkpoint()
        plan = candidate_result.recommendations[0 if pair_only else index].plan
        if plan is None:
            return None
        spec = TransitionClipSpec.from_plan(plan, a, b)
        identity = json.dumps(asdict(spec), sort_keys=True, allow_nan=False)
        window = deck_a_window_key(spec)
        if identity in tried or window in failed_windows:
            return None
        if pair_only:
            path = _pair_path(result, index, candidate_result, checkpoint, neighbors, blocked)
            if path is None:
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
            failed_timings.pop((plan.mix_out_a, plan.mix_in_b, plan.overlap), None)
        except TransitionRejectedError as error:
            if window is not None and isinstance(error, ReferenceDeckABeatSyncError):
                failed_windows.add(window)
            rejected.append((identity, str(error)))
            reasons.setdefault(type(error), str(error))
            failed_timings[plan.mix_out_a, plan.mix_in_b, plan.overlap] = str(error)
            checkpoint()
            if not accept:
                return None
            spec = replace(spec, strict_beat_sync=False)
            audio = render(asdict(spec), sources, keep_cue=True)
        checkpoint()
        if not isinstance(audio, bytes) or not 0 < len(audio) <= MAX_PLAYBACK_BYTES:
            raise ValueError('Ungueltige RAM-Ausgabe der Renderreserve')
        if pair_only:
            candidate_result = _with_pair(result, index, candidate_result, checkpoint, path)
            if candidate_result is None:
                return None
        if preserve_neighbors and candidate_result is not result:
            # Gespeicherte Sets führen Pläne auch an den Kanten. Maßgeblich
            # sind die bisher angezeigten Empfehlungen, auch leere Positionen.
            updated = candidate_result.recommendations
            if len(updated) != len(result.recommendations) or any(
                old.plan != updated[i].plan
                for i, old in enumerate(result.recommendations) if i != index
            ):
                return None
        return RenderSelection(candidate_result, index, spec, audio, tuple(rejected), diagnostic_summary,
                               dict(failed_timings))

    # Eine Wahl von Hand gilt auch ohne bestandene Prüfung.
    selected = attempt(result, accept=by_hand(index))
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

    pair_only = len(result.boundaries) > 1

    def rebuild(candidate, *, preserve):
        checkpoint()
        # Eine automatische Reserve fixiert nur den Plan, nie die Nutzerwahl.
        timing = _candidate_timing(candidate)
        if not pair_only:
            offered = next((c for c in result.boundaries[index].snapshots
                            if _candidate_timing(c) == timing and c.blend_bars == candidate.blend_bars), None)
            updated = rebuild_result_for_order(
                result, order, choices, cancel_check=checkpoint,
                fixed_candidate=(index, offered) if offered is not None else None,
                reserve_index=index if preserve else None)
            # Die normale Kurzliste enthält nicht jede qualifizierte Reserve.
            plan = updated.recommendations[index].plan
            if plan is None or (plan.mix_out_a, plan.mix_in_b, plan.overlap) != timing:
                updated = _build_generation_result(
                    run_id=result.run_id, mode=result.mode, occurrences=result.occurrences,
                    input_tracks=result.graph_stats.input_tracks,
                    invalid_bpm_excluded=result.graph_stats.invalid_bpm_excluded,
                    bpm_tolerance=result.bpm_tolerance, context=context, choice_snapshot=choices,
                    preferred={index: candidate}, cancel_check=checkpoint)
        else:
            updated = _build_generation_result(
                run_id=result.run_id, mode=result.mode, occurrences=result.occurrences[index:index+2],
                input_tracks=2, invalid_bpm_excluded=0, bpm_tolerance=result.bpm_tolerance,
                context=context, choice_snapshot=choices, preferred={0: candidate}, cancel_check=checkpoint)
            if preserve and not _fits_neighbors(result, index, updated.boundaries[0].selected):
                return None
        if not pair_only and not _neighbors_compatible(result.recommendations, updated.recommendations,
                                                       index, preserve=preserve):
            return None
        plan = updated.recommendations[0 if pair_only else index].plan
        if (plan is None or abs(plan.mix_out_a-candidate.t_out) > 1e-9
                or abs(plan.mix_in_b-candidate.t_in) > 1e-9
                or abs(plan.overlap-candidate.overlap_sec) > 1e-9):
            return None  # Die spielbare Playlistkette hat Vorrang vor Einzelwahl.
        return updated

    # Die Vorschau prüft nur dieses Paar. In audiogeprüften Sets darf sie
    # daher keinen zweiten Durchlauf mit geänderten Nachbarplänen starten.
    passes = (True,) if preserve_neighbors else (True, False)
    for preserve in passes:
        deferred = []
        for candidate in candidates:
            if index in blocked and blocked[index].blocks(candidate):
                continue
            updated = rebuild(candidate, preserve=preserve)
            if updated is None:
                if preserve and len(result.recommendations) > 1:
                    deferred.append(candidate)
                continue
            selected = attempt(updated, pair_only=pair_only)
            if selected is not None:
                return selected
        candidates = deferred
    active = result.boundaries[index].selected
    warned = active is not None and index in blocked and blocked[index].blocks(active)
    if warned or any(map(by_hand, range(len(result.boundaries)))):
        # Mit Warnung übernommen oder an eine Wahl im Set gebunden: der bisherige Plan ist hörbar.
        tried.clear()
        failed_windows.clear()
        selected = attempt(result, accept=True)
        if selected is not None:
            return selected
    error_type = next(iter(reasons)) if len(reasons) == 1 else TransitionRejectedError
    detail = " / ".join(dict.fromkeys(reasons.values())) or "Kein passender Plan in der Übergangskette"
    raise error_type(f"Kein Kandidat bestand die Audioprüfung in der begrenzten Reserve "
                     f"({len(tried)} Specs). {detail}")
