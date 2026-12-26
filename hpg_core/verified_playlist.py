"""Build a cue-consistent set, preferring the selected strategy's track order."""
from collections import deque
from concurrent.futures import ProcessPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import logging
import time
from types import SimpleNamespace

import numpy as np
import soundfile as sf

from .candidate_path import (
    _candidate_link_consistent, _check_cancel, _middle_window_fits,
)
from .config import MAX_TRANSITION_OVERLAP_SECONDS, SECURITY_MAX_PLAYLIST_SIZE
from .genres import genre_world
from .models import QUANTIZE_TOLERANCE_SEC, is_nonnegative_finite, is_valid_bpm
from .playlist import (
    _build_generation_result, _candidate_timing, _rank_fixed_boundaries, calculate_compatibility,
)
from .playlist_results import TrackOccurrence, TransitionPlan
from .playlist_selection import (
    _eligible_unique, check_new_songs, check_song_list, direction_fits, required_new,
    song_key, song_pool, transition_history_key,
)
from .theme import MIN_PASSEND_PERCENT
from .transition_renderer import (
    ReferenceDeckABeatSyncError, TransitionClipSpec, TransitionRejectedError, TransitionSourceError, deck_a_window_key,
)


MAX_SEARCH_STATES = 5000
MAX_SEARCH_SECONDS = 90.
MAX_TOTAL_SEARCH_SECONDS = 300.  # Bis 20 Titel, längere Listen anteilig mehr.
MAX_ROTATION_SECONDS = 30.  # Steht eine Kette, so lange noch nach weniger Wiederholungen suchen.
MAX_IMPROVE_SECONDS = 30.
MAX_AUDIO_REJECTIONS_BEFORE_ROTATION = 2


class _MissingAudioSource(TransitionSourceError):
    """Eine analysierte Quelldatei ist inzwischen nicht mehr verfügbar."""


class RejectedSelection(ValueError):
    """Die ausdrücklich gewählte Variante wurde bei unveränderten Quellen abgelehnt."""

    def __init__(self, message, sources):
        super().__init__(message)
        self.sources = sources


@contextmanager
def _render_session(enabled, cancel_check):
    from .app_workers import TransitionRenderWorker, _render_clip_subprocess_wrapper
    executor = ProcessPoolExecutor(max_workers=1) if enabled else None

    def render(spec, destination):
        for path in (spec.track_a_path, spec.track_b_path):
            if not Path(path).is_file():
                raise _MissingAudioSource(f"Audioquelle fehlt: {path}")
        future = executor.submit(_render_clip_subprocess_wrapper, (spec, destination, True))
        expires = time.monotonic() + 60.
        while not wait((future,), timeout=.1).done:
            _check_cancel(cancel_check)
            if time.monotonic() >= expires:
                raise TimeoutError("Zeitlimit beim Rendern des Übergangs erreicht")
        return future.result()

    try:
        yield render
    finally:
        if executor is not None:
            TransitionRenderWorker._terminate_executor(executor)


def _latest_usable_exit(track, cancel_check):
    """Obergrenze für den nächsten Mix-Out, unabhängig vom Nachbartrack."""
    from . import pair_candidates as pairs
    if not track.outro_covered or not pairs._phrase_points_usable(track):
        return float('-inf')
    outs = [pairs.MixCandidate.from_dict(raw) if isinstance(raw, dict) else raw
            for raw in track.mix_out_candidates or ()]
    outro = pairs._get_outro_start_from_sections(track.sections, float(track.duration))
    spb = pairs.seconds_per_bar(track.bpm)
    regions = pairs._known_mix_regions(track)
    for out in sorted(pairs._trusted_candidates(track, outs), key=lambda c: -c.t):
        _check_cancel(cancel_check)
        if (out.t >= outro - pairs.QUANTIZE_TOLERANCE_SEC
                or not pairs._candidate_context(track, out.t)[0]
                or not pairs._auf_gitter(track, out.t, "out")):
            continue
        lengths = {bars for relation in ("direct", "half")
                   for bars in pairs.blend_bars_options(track, out, relation)}
        if lengths:
            lengths.add(pairs.MIN_TRANSITION_BARS)  # Kurze Reserve der Audiosuche.
        for bars in sorted(lengths):
            overlap = pairs._effective_overlap_sec(bars, spb, out.t, outro)
            if (overlap <= pairs.MAX_TRANSITION_OVERLAP_SECONDS
                    and pairs._within_mix_region(regions, out.t, out.t + overlap)
                    and not pairs._blenden_gate(track, out, bars)
                    and pairs._native_blend_supported(track, out.t, overlap)):
                return out.t
    return float('-inf')


def _source_b_rate(a, b):
    from .pair_candidates import _renderer_source_b_rate
    from .transition_renderer import _half_double_relation
    relation = _half_double_relation(a.bpm, b.bpm) or "direct"
    return _renderer_source_b_rate(a.bpm, b.bpm, relation)


def _source_end_b(plan, a, b):
    """Ende auf B bei gültigen Quellfenstern. Dauer 0 bedeutet unbekannt."""
    values = (plan.mix_out_a, plan.mix_in_b, plan.overlap, a.duration, b.duration)
    if not is_valid_bpm(a.bpm) or not is_valid_bpm(b.bpm) or not all(map(is_nonnegative_finite, values)):
        return None
    if not 0 < plan.overlap <= MAX_TRANSITION_OVERLAP_SECONDS:
        return None
    end_a = plan.mix_out_a + plan.overlap
    end_b = plan.mix_in_b + plan.overlap * _source_b_rate(a, b)
    if a.duration and end_a > a.duration + QUANTIZE_TOLERANCE_SEC:
        return None
    if b.duration and end_b > b.duration + QUANTIZE_TOLERANCE_SEC:
        return None
    return end_b


def weak_transition_count(result):
    """Zaehlt ungeplante, fehlende oder zu schwache Uebergaenge eines Sets."""
    expected = max(0, len(result.tracks) - 1)
    good = 0
    incoming = None
    for index, rec in enumerate(result.recommendations[:expected]):
        previous, incoming = incoming, None
        if isinstance(rec.plan, TransitionPlan):
            end_b = _source_end_b(rec.plan, result.tracks[index], result.tracks[index + 1])
            if end_b is None:
                continue
            incoming = rec.plan.mix_in_b, end_b
            if previous is not None and not _middle_window_fits(
                result.tracks[index], *previous, rec.plan.mix_out_a
            ):
                continue
        if rec.plan is None or not rec.compatibility_score >= MIN_PASSEND_PERCENT:
            continue
        good += 1
    return max(expected, len(result.recommendations)) - good


def transitions_fit(result):
    return weak_transition_count(result) == 0


def _skip_dead_deck_a_windows(render_clip):
    """Skip only a known independent A failure at identical source state.

    A decoded PCM preflight in the renderer is content-bound. This outer
    per-search negative hint is usable only on the same canonical file and
    stable source snapshot (Windows NTFS ChangeTime required); no unreliable
    path-only memo, no B/relative/loudness/harmony error is cached.
    """
    from .transition_renderer import _source_state
    dead = set()

    def render(spec, destination):
        window = deck_a_window_key(spec)
        source_state = _source_state(spec.track_a_path) if window is not None else None
        key = (window, source_state) if source_state is not None else None
        if key is not None and key in dead:
            raise ReferenceDeckABeatSyncError("Deck-A-Fenster bereits abgelehnt")
        try:
            return render_clip(spec, destination)
        except ReferenceDeckABeatSyncError:
            if key is not None and _source_state(spec.track_a_path) == source_state:
                dead.add(key)
            raise

    return render


def _renders_audibly(render_clip, clip, plan, first, second):
    """Rendert einen geplanten Uebergang und prueft das Ergebnis auf hoerbares, gueltiges Audio."""
    try:
        render_clip(TransitionClipSpec.from_plan(plan, first, second), str(clip))
        audio, _ = sf.read(clip, dtype="float32", always_2d=True)
    except TransitionRejectedError:
        return False
    return bool(audio.size and np.isfinite(audio).all() and .01 < np.max(np.abs(audio)) <= 1.0001)


def _local_candidate_scope(track, cue, nominal_end, side):
    """Legacy candidate geometry is an expected scope, not a measured proof."""
    from .config import KANDIDATEN_FENSTER_PHRASEN
    bpm = getattr(track, "bpm", None)
    unit = getattr(track, "phrase_unit", None)
    duration = getattr(track, "duration", None)
    candidates = getattr(track, "mix_out_candidates" if side == "a" else "mix_in_candidates", ()) or ()
    if (not is_valid_bpm(bpm) or not is_nonnegative_finite(unit)
            or unit <= 0 or not is_nonnegative_finite(cue)
            or not is_nonnegative_finite(nominal_end)
            or not is_nonnegative_finite(duration)):
        return {"status": "unknown_legacy_scope"}
    window = 240.0 / bpm * unit * KANDIDATEN_FENSTER_PHRASEN
    def field(candidate, name):
        return candidate.get(name) if isinstance(candidate, dict) else getattr(candidate, name, None)

    selected = min((c for c in candidates if is_nonnegative_finite(t := field(c, "t"))
                    and abs(t-cue) <= QUANTIZE_TOLERANCE_SEC),
                   key=lambda c: abs(field(c, "t")-cue), default=None)
    matched = selected is not None
    center = field(selected, "t") if matched else cue
    low, high = max(0., center-window), min(duration, center+window)
    local_fields = ("camelot_lokal", "key_confidence_lokal", "energy_lokal", "lufs_lokal",
                    "kick_aktiv", "traegt_allein", "vocal_aktiv_lokal")
    return {"status": "legacy_expected_geometry_only",
            "candidate_time_matched": matched,
            "expected_shortfall_s": max(0., nominal_end-high) if matched else None,
            "stored_local_fields_present": [name for name in local_fields
                                            if matched and field(selected, name) is not None], "expected_source_span_s": [low, high],
            "required_nominal_source_span_s": [cue, nominal_end],
            "required_within_expected_scope": bool(matched and nominal_end >= cue
                and cue >= low-QUANTIZE_TOLERANCE_SEC and nominal_end <= high+QUANTIZE_TOLERANCE_SEC)}


def _audio_candidate_priority(c, first, second):
    """Try covered windows first, keeping every other candidate as a fallback."""
    entry = getattr(c, "t_in", float("inf"))
    score = getattr(c, "score", 0.)
    overlap = getattr(c, "overlap_sec", None) or float("inf")
    start = getattr(c, "t_out", None)
    covered = (is_nonnegative_finite(start) and is_nonnegative_finite(entry)
               and is_nonnegative_finite(overlap)
               and _local_candidate_scope(first, start, start + overlap, "a").get("required_within_expected_scope")
               and _local_candidate_scope(second, entry, entry + overlap * _source_b_rate(first, second),
                                          "b").get("required_within_expected_scope"))
    # CandidateSnapshot.score uses 0..1, unlike the displayed percentage.
    return not covered, entry, -int(score * 20), overlap, -score


def _local_origin_status(track, cue, nominal_end, source_bound):
    """Period, bar origin and phrase origin are independent evidence claims."""
    bar_status = getattr(track, "bar_position_status", "unknown")
    bar_reference = bool(source_bound and bar_status == "reference_verified"
                         and getattr(track, "reference_bar_position_verified", False))
    basis = getattr(track, "phrase_unit_source", "unknown")
    period = {"genre_prior": "genre_prior",
              "audio_novelty": "audio_period_estimate",
              "configured": "configured_prior"}.get(basis, "unknown")
    # Existing PSSI availability alone is not a verified origin. Only an
    # independently aligned, current reference with both actual cue boundaries
    # matching its labelled phrase grid is a reference-supported local span.
    # This is technical reference evidence, not human listening ground truth.
    phrase_grid = getattr(track, "phrase_grid", ()) or ()
    phrase_reference = bool(bar_reference and getattr(track, "verified_pssi_phrase_grid", False))
    def matches(value):
        return is_nonnegative_finite(value) and any(
            is_nonnegative_finite(boundary) and abs(boundary-value) <= .006
            for boundary in phrase_grid)
    phrase_origin = phrase_reference and matches(cue)
    phrase_span = phrase_origin and matches(nominal_end)
    return {"bar_origin_status": ("reference_verified" if bar_reference else
                                   "reference_unbound" if bar_status=="reference_verified" else bar_status),
            "bar_origin_confirmed": bar_reference,
            "phrase_period_status": "reference_span_verified" if phrase_span else period,
            "phrase_period_confirmed": bool(phrase_span),
            "phrase_origin_status": "reference_boundary_verified" if phrase_origin else "unconfirmed",
            "phrase_origin_confirmed": bool(phrase_origin)}


def _source_index(error, first, second):
    """Only attribute a failure when the renderer identifies one source."""
    message = str(error)
    if "A-Messung" in message:
        return 0
    matches = [i for i, track in enumerate((first, second))
               if repr(str(track.filePath)) in message or message == str(track.filePath)
               or message.endswith(": " + str(track.filePath))]
    return matches[0] if len(matches) == 1 else None


def _source_message(error, first, second):
    index = _source_index(error, first, second)
    tracks = (first, second) if index is None else ((first, second)[index],)
    return " und ".join(str(t.filePath) for t in tracks) + f" — {error}"


def _source_evidence_current(first, second, evidence):
    """Reuse only a bound source snapshot; a proven change aborts stale analysis."""
    from .transition_renderer import _source_state
    before = evidence.get("source_state_before")
    after = evidence.get("source_state_after")
    if not (isinstance(before, (tuple, list)) and len(before) == 2
            and isinstance(after, (tuple, list)) and len(after) == 2):
        return False
    current = (_source_state(first.filePath), _source_state(second.filePath))
    for track, old, measured, now in zip((first, second), before, after, current):
        if ((old is not None and old != measured)
                or (measured is not None and measured != now)):
            raise TransitionSourceError(f"Audioquelle seit Uebergangsmessung geaendert: {track.filePath}")
    return all(old is not None and old == measured == now
               for old, measured, now in zip(before, after, current))


def search_time_limit(length):
    """Zeit für ein ganzes Set in Sekunden; lange Listen brauchen mehr Audioprüfungen."""
    return MAX_TOTAL_SEARCH_SECONDS * max(1., length / 20)


def _chainable(ranked, tracks):
    """Nur Kandidaten, zu denen es für alle anderen Übergänge einen passenden Plan gibt."""
    def fits(i, before, after):
        return _candidate_link_consistent(before, after, tracks[i], tracks[i-1].bpm)

    lists = [[c for c in edge if hasattr(c, "t_out")] for edge in ranked]
    for i in range(1, len(lists)):
        lists[i] = [c for c in lists[i] if any(fits(i, p, c) for p in lists[i-1])]
    for i in range(len(lists)-1, 0, -1):
        lists[i-1] = [p for p in lists[i-1] if any(fits(i, p, c) for c in lists[i])]
    return lists


def offer_candidates(result, ranked):
    """Zeigt neben dem geprüften Plan auch die übrigen wählbaren Kandidaten."""
    boundaries = []
    eligible = [
        [c for c in edge if round(c.score * 100) >= MIN_PASSEND_PERCENT
         and _source_end_b(SimpleNamespace(mix_out_a=c.t_out, mix_in_b=c.t_in,
                                          overlap=c.overlap_sec), first, second) is not None]
        for edge, first, second in zip(ranked, result.tracks, result.tracks[1:])]
    for boundary, candidates in zip(result.boundaries, _chainable(eligible, result.tracks)):
        chosen, shown = boundary.selected, []
        for c in candidates:
            if c is chosen or c.key == chosen.key:
                shown.append(chosen)
            elif len(shown) < 12 and _candidate_timing(c) != _candidate_timing(chosen):
                shown.append(c)
        if chosen not in shown:
            shown.append(chosen)
        # Die aktive Reserve kann aus einer anderen Rangliste stammen.
        # Nur bei Kollision ihren Angebotsrang nutzen, sonst Luecken belassen.
        occupied = {c.rang for c in shown if c is not chosen}
        if chosen.rang in occupied:
            rank = next((c.rang for c in candidates
                         if c.rang not in occupied and _candidate_timing(c) == _candidate_timing(chosen)),
                        max(occupied) + 1)
            position = shown.index(chosen)
            chosen = replace(chosen, rang=rank)
            shown[position] = chosen
        shown = tuple(shown)
        boundaries.append(replace(
            boundary, snapshots=shown, selected=chosen,
            recommendation=replace(boundary.recommendation, candidates=shown)))
    return replace(
        result, boundaries=tuple(boundaries),
        recommendations=tuple(b.recommendation for b in boundaries),
        graph_stats=replace(result.graph_stats,
                            candidate_snapshots=sum(len(b.snapshots) for b in boundaries)))


def _assert_observation_count(result, observations):
    expected = max(0, len(result.tracks) - 1)
    if (len(observations) != expected or len(result.recommendations) != expected
            or (hasattr(result, "boundaries") and len(result.boundaries) != expected)):
        raise ValueError("Anzahl der Audionachweise und Übergänge passt nicht zur Titelliste.")


def _assert_current_observations(result, observations):
    _assert_observation_count(result, observations)
    # Earlier edges may have waited while later edges were being measured.
    # Unknown snapshots remain explicitly unconfirmed, never cached as bound.
    for first, second, evidence in zip(result.tracks, result.tracks[1:], observations):
        _source_evidence_current(first, second, evidence)


def _render_with_evidence(render_clip, clip, plan, first, second):
    """Retain exact renderer diagnostics, never promote period to origin."""
    from dataclasses import asdict, is_dataclass
    from .transition_renderer import _source_state
    evidence = {"phrase_basis_a": getattr(first, "phrase_unit_source", "unknown"),
                "phrase_basis_b": getattr(second, "phrase_unit_source", "unknown"),
                "phrase_reference_a": bool(getattr(first, "verified_pssi_phrase_grid", False)),
                "phrase_reference_b": bool(getattr(second, "verified_pssi_phrase_grid", False))}
    def observe(spec, destination):
        before = (_source_state(spec.track_a_path), _source_state(spec.track_b_path))
        def measured_sources():
            paths = spec.track_a_path, spec.track_b_path
            after = tuple(_source_state(path) for path in paths)
            for path, old, new in zip(paths, before, after):
                if old is not None and old != new:
                    raise TransitionSourceError(f"Audioquelle waehrend Uebergangsmessung geaendert: {path}")
            return after

        try:
            response = render_clip(spec, destination)
        except TransitionSourceError:
            measured_sources()  # Der Kindprozess kennt nicht immer die betroffene Seite.
            raise
        except TransitionRejectedError as error:
            after = measured_sources()
            if None not in before and before == after:
                evidence["rejected_sources"] = before
            evidence["rejection"] = str(error)
            raise
        after = measured_sources()
        source_bound = all(a is not None and a==b for a,b in zip(before, after))
        if isinstance(response, dict) and isinstance(response.get("diagnostics"), dict):
            evidence.update(response["diagnostics"])
        evidence["plan_snapshot"] = asdict(plan) if is_dataclass(plan) else None
        evidence["source_state_before"] = before
        evidence["source_state_after"] = after
        proof = evidence.get("local_proof", {})
        def matches_renderer_state(side, parent_index):
            import json
            renderer = proof.get(side, {})
            if not isinstance(renderer, dict):
                return False
            digest = renderer.get("pcm_sha256")
            return bool(isinstance(digest, str) and len(digest)==64
                        and all(ch in "0123456789abcdefABCDEF" for ch in digest)
                        and json.dumps(renderer.get("source_before"), sort_keys=True)==json.dumps(before[parent_index], sort_keys=True)
                        and json.dumps(renderer.get("source_after"), sort_keys=True)==json.dumps(after[parent_index], sort_keys=True))
        pcm_bound = bool(isinstance(proof, dict) and proof.get("source_binding") == "current"
                         and proof.get("technical_audio_gate_passed") is True
                         and matches_renderer_state("a", 0) and matches_renderer_state("b", 1))
        evidence["source_proof_status"] = ("source_and_pcm_bound" if source_bound and pcm_bound
            else "source_state_bound_pcm_unreported" if source_bound else "unconfirmed")
        cue_a = getattr(plan, "mix_out_a", None)
        cue_b = getattr(plan, "mix_in_b", None)
        overlap = getattr(plan, "overlap", None)
        end_a = cue_a+overlap if is_nonnegative_finite(cue_a) and is_nonnegative_finite(overlap) else None
        # Planned B mapping is nominal for non-unit stretch. Renderer PCM proof
        # is the actual authority when available.
        end_b = _source_end_b(plan, first, second) if isinstance(plan, TransitionPlan) else None
        for side, track, cue, end in (("a", first, cue_a, end_a), ("b", second, cue_b, end_b)):
            evidence[f"bar_phase_reliable_{side}"] = bool(getattr(spec, f"bar_phase_reliable_{side}", False))
            evidence[f"candidate_scope_{side}"] = _local_candidate_scope(track, cue, end, side)
            for name, value in _local_origin_status(track, cue, end, source_bound).items():
                evidence[f"{name}_{side}"] = value
        return response
    ok = _renders_audibly(observe, clip, plan, first, second)
    return ok, evidence


def audio_evidence_summary(records, expected):
    """Technical passes, period estimates and musical origins stay distinct."""
    from collections import Counter
    counts = Counter()
    unknown_transitions = 0
    unconfirmed_barphase = 0
    unconfirmed_period = 0
    unconfirmed_phrase_origin = 0
    unconfirmed_source_proof = 0
    incomplete_candidate_scope = 0
    for rec in records or ():
        windows = rec.get("local_blend_harmony", ())
        if not windows:
            unknown_transitions += 1
        counts.update(w.get("status", "unknown") for w in windows)
        if not all(rec.get(f"bar_origin_confirmed_{side}") is True for side in ("a", "b")):
            unconfirmed_barphase += 1
        if not all(rec.get(f"phrase_period_confirmed_{side}") is True for side in ("a", "b")):
            unconfirmed_period += 1
        if not all(rec.get(f"phrase_origin_confirmed_{side}") is True for side in ("a", "b")):
            unconfirmed_phrase_origin += 1
        if rec.get("source_proof_status") != "source_and_pcm_bound":
            unconfirmed_source_proof += 1
        if not all(rec.get(f"candidate_scope_{side}", {}).get("required_within_expected_scope") is True
                   for side in ("a", "b")):
            incomplete_candidate_scope += 1
    qualified = {"measured_compatible"}
    unconfirmed = sum(n for status,n in counts.items() if status not in qualified)
    return dict(rendered_transitions=len(records or ()), expected_transitions=expected,
                unknown_harmony_transitions=unknown_transitions, harmony_windows=dict(counts),
                unconfirmed_harmony_windows=unconfirmed, unconfirmed_barphase_transitions=unconfirmed_barphase,
                unconfirmed_phraseperiod_transitions=unconfirmed_period,
                unconfirmed_phraseorigin_transitions=unconfirmed_phrase_origin,
                unconfirmed_source_proof_transitions=unconfirmed_source_proof,
                candidate_scope_incomplete_transitions=incomplete_candidate_scope,
                technically_confirmed=(expected > 0 and len(records or ())==expected
                                       and not unconfirmed_source_proof),
                fully_confirmed=(expected > 0 and len(records or ())==expected and not unknown_transitions
                                 and not unconfirmed and not unconfirmed_barphase
                                 and not unconfirmed_period and not unconfirmed_phrase_origin
                                 and not unconfirmed_source_proof and not incomplete_candidate_scope))


def change_verified_order(base, ordered_ids, choices, cancel_check=None, selection=None, *, rejected_timings=None):
    """Baut die gewünschte Reihenfolge und ändert nur, was sich ändern muss.

    Weiter benachbarte Titel behalten ihren Plan. Neue Nachbarn bekommen den
    ersten Plan, der in die Kette passt und die Audioprüfung besteht.
    ``selection`` ist eine Wahl von Hand (Kante, Kandidat) und gilt genau so.
    """
    ordered_ids = tuple(map(tuple, ordered_ids))
    by_id = {item.occurrence_id: item for item in base.occurrences}
    if len(ordered_ids) != len(by_id) or set(ordered_ids) != set(by_id):
        raise ValueError("Die Reihenfolge muss genau die Titel des bisherigen Sets enthalten.")
    items = tuple(by_id[item] for item in ordered_ids)
    tracks = [item.track for item in items]
    context = base.scoring_context_dict()
    deadline = time.monotonic() + search_time_limit(len(items))

    def stop():
        if cancel_check is not None and cancel_check():
            return True
        if time.monotonic() >= deadline:
            raise ValueError("Zeitlimit der Audioprüfung erreicht.")
        return False

    fixed = selection[0] if selection is not None else None
    plans = {(edge.from_occurrence_id, edge.to_occurrence_id): edge.selected
             for edge in base.boundaries if edge.selected is not None}
    keep = {i: plans[pair] for i, pair in enumerate(zip(ordered_ids, ordered_ids[1:]))
            if pair in plans and i != fixed}
    ranked, maps, saved = _rank_fixed_boundaries(
        items, base.bpm_tolerance, context, choices, stop, 30, render_reserve=True, preferred=keep)
    for edge, a, b in zip(ranked, tracks, tracks[1:]):
        if not edge:
            names = " und ".join(f"„{t.title or t.fileName}“" for t in (a, b))
            raise ValueError(f"{names} haben zusammen keinen passenden Mixpunkt. Die bisherige Liste bleibt erhalten.")
    lists = [sorted(edge, key=lambda c: (not _is_saved_choice(c), *_audio_candidate_priority(c, a, b)))
             for edge, a, b in zip(ranked, tracks, tracks[1:])]
    if selection is not None:
        lists[fixed] = [c for c in ranked[fixed] if c.blend_bars == selection[1].blend_bars
                        and _candidate_timing(c) == _candidate_timing(selection[1])][:1]

    def candidates(i):
        # Nur aus der Suche ausschließen. Das Angebot behält seine Ränge.
        options = lists[i]
        if rejected_timings:
            excluded = rejected_timings.get(ordered_ids[i:i+2])
            if excluded:
                options = [c for c in options if _candidate_timing(c) not in excluded]
        if i in keep:
            return tuple(c for c in options if _candidate_timing(c) == _candidate_timing(keep[i]))[:1]
        return tuple(c for c in options
                     if (i-1 not in keep or _candidate_link_consistent(
                         keep[i-1], c, tracks[i], tracks[i-1].bpm))
                     and (i+1 not in keep or _candidate_link_consistent(
                         c, keep[i+1], tracks[i+1], tracks[i].bpm)))

    def build(options, notes):
        return _build_generation_result(
            run_id=base.run_id, mode=base.mode, occurrences=items,
            input_tracks=base.graph_stats.input_tracks,
            invalid_bpm_excluded=base.graph_stats.invalid_bpm_excluded,
            bpm_tolerance=base.bpm_tolerance, context=context, choice_snapshot=choices,
            cancel_check=stop, ranked_boundaries=(options, maps, saved), include_dj_notes=notes)

    def unfit(rec):
        return (rec.plan is None or rec.compatibility_score < MIN_PASSEND_PERCENT
                or _source_end_b(rec.plan, tracks[rec.index], tracks[rec.index+1]) is None)

    rejected = {}

    def failure(i, reason):
        names = " und ".join(f"„{t.title or t.fileName}“" for t in tracks[i:i+2])
        return ValueError(f"Übergang {i+1}→{i+2} zwischen {names} {reason}")

    def discard(i, chosen, reason):
        rejected[i] = reason
        keep.pop(i, None)
        if i != fixed:
            lists[i] = [c for c in lists[i] if _candidate_timing(c) != _candidate_timing(chosen)]
        if i == fixed or not lists[i]:
            raise failure(i, reason)

    proofs = {}
    with TemporaryDirectory(prefix="hpg-verified-edit-") as directory, _render_session(True, stop) as renderer:
        render_clip = _skip_dead_deck_a_windows(renderer)
        clip = Path(directory) / "transition.wav"
        while True:
            _check_cancel(stop)
            options = tuple(map(candidates, range(len(lists))))
            linked = _chainable(options, tracks)
            proposed = build(tuple(map(tuple, linked)) if all(linked) else options, False)
            blocked = [rec for rec in proposed.recommendations if unfit(rec)]
            if blocked:
                rec = blocked[0]
                # Erst die nächsten Übergänge neu planen lassen, dann weiter entfernte.
                # Nur eine zerrissene Kette kann an weiter entfernten Plänen liegen.
                reach = min((abs(j - rec.index) for j in keep), default=None)
                if reach is not None and (reach <= 1 or rec.plan is None):
                    for j in (rec.index - reach, rec.index + reach):
                        keep.pop(j, None)
                    continue
                if rec.plan is None:
                    raise failure(rec.index, rejected.get(rec.index, "passt nicht in die Übergangskette."))
                reason = (f"liegt mit {rec.compatibility_score} % unter {MIN_PASSEND_PERCENT} %."
                          if rec.compatibility_score < MIN_PASSEND_PERCENT else "überschreitet das Quellfenster.")
                discard(rec.index, proposed.boundaries[rec.index].selected, reason)
                continue
            for rec, edge in zip(proposed.recommendations, proposed.boundaries):
                if proofs.get(rec.index, (None,))[0] == rec.plan:
                    continue
                _check_cancel(stop)
                first, second = tracks[rec.index:rec.index+2]
                try:
                    passed, evidence = _render_with_evidence(render_clip, clip, rec.plan, first, second)
                except TransitionSourceError as error:
                    raise TransitionSourceError(_source_message(error, first, second)) from error
                if not passed:
                    detail = evidence.get("rejection", "kein gültiges hörbares Audio")
                    reason = f"hat die Audioprüfung nicht bestanden ({detail})."
                    if rec.index == fixed and evidence.get("rejected_sources"):
                        raise RejectedSelection(str(failure(rec.index, reason)), evidence["rejected_sources"])
                    discard(rec.index, edge.selected, reason)
                    break
                proofs[rec.index] = rec.plan, evidence
            else:
                break
    result = build(tuple((edge.selected,) for edge in proposed.boundaries), True)
    if [rec.plan for rec in result.recommendations] != [proofs[i][0] for i in range(len(lists))]:
        raise RuntimeError("Geprüfte Übergangskette konnte nicht publiziert werden.")
    observations = [proofs[i][1] for i in range(len(lists))]
    _assert_current_observations(result, observations)
    if fixed is not None:
        lists[fixed] = ranked[fixed]
    return offer_candidates(result, lists), observations


def propose_transition_repair(base, index, action, library, cancel_check=None, *, verify_audio=False,
                              excluded=(), previous=(), transition_history=None, audio_diagnostics=None):
    """Return a proposal using the current set's analyses, choices and tolerances.

    ``excluded`` sind schon ausgetauschte Songs, ``previous`` die der Liste davor.
    Paarungen aus ``transition_history`` kommen erst nach unbenutzten.
    ``audio_diagnostics`` erhält bei geprüften Vorschlägen je Übergang den
    Nachweis oder ein leeres Dict für unverändert übernommene Übergänge.
    """
    if not 0 <= index < len(base.tracks) - 1:
        raise ValueError("Der Übergang ist in der aktuellen Playlist nicht vorhanden.")
    if action not in {"insert", "reorder", "replace"}:
        raise ValueError("Unbekannte Reparaturaktion.")
    _check_cancel(cancel_check)
    if library is None and action != "reorder":
        from .replacement_library import load_replacement_library
        library = load_replacement_library(base, cancel_check)
    if action == "insert":
        deadline = time.monotonic() + MAX_TOTAL_SEARCH_SECONDS
    context = base.scoring_context_dict()
    choices = base.candidate_choice_snapshot_dict()
    prefix = base.occurrences[:index + 1]
    suffix = base.occurrences[index + 1:]
    songs = [song_key(track) for track in base.tracks]
    blocked = {*songs, *excluded}
    after = len(songs) + 1
    if action == "insert" and previous:
        new_with_bridge = after - sum(song in previous for song in songs)
        check_new_songs(after, new_with_bridge)
        if new_with_bridge == required_new(after):
            blocked.update(previous)
    worlds = {genre_world(track) for track in base.tracks}
    extras = [] if action == "reorder" else [
        track for track in song_pool(library, anchored=verify_audio)
        if song_key(track) not in blocked and genre_world(track) in worlds
    ]
    next_ordinal = max(item.ordinal for item in base.occurrences) + 1
    added = {track.track_id: TrackOccurrence(base.run_id, next_ordinal + i, track)
             for i, track in enumerate(extras)}
    ranked = {}

    def rank(left, right, *, exhaustive=False):
        key = left.occurrence_id, right.occurrence_id, exhaustive
        if key not in ranked:
            ranked[key] = _rank_fixed_boundaries(
                (left, right), base.bpm_tolerance, context, choices, cancel_check, 30,
                exhaustive=exhaustive, **({"render_reserve": True} if exhaustive or verify_audio else {}),
            )
        return ranked[key]

    offers = {i: edge.snapshots for i, edge in enumerate(base.boundaries[:index])}
    measured = {}

    def finish(proposal):
        from .track_filter import mixed_message, mixed_worlds

        # Ein ungeplanter Abschnitt eines Altsets kann vor der Reparatur
        # liegen und wird dann von der lokalen Paarprüfung nicht erfasst.
        if mixed := mixed_worlds(proposal.tracks):
            raise ValueError(mixed_message(mixed))
        if verify_audio:
            observations = [{} for _ in proposal.boundaries]
            end = index + 2 if action == "insert" else len(observations)
            for i in range(index, end):
                plan, evidence = measured[i]
                if plan != proposal.recommendations[i].plan:
                    raise ValueError("Der vorgeschlagene Plan weicht von der Audioprüfung ab.")
                observations[i] = evidence
            _assert_current_observations(proposal, observations)
            if audio_diagnostics is not None:
                audio_diagnostics.extend(observations)
        return proposal

    def build(sequence, pinned, required, audible=None):
        snapshots, maps = [], []
        saved = 0
        for position, (left, right) in enumerate(zip(sequence, sequence[1:])):
            _check_cancel(cancel_check)
            candidates, pair_maps, pair_saved = rank(left, right)
            options = candidates[0]
            if position in pinned:
                previous = pinned[position]
                options = ()
                if previous is not None:
                    def matches(candidate):
                        return _candidate_timing(candidate) == _candidate_timing(previous)

                    options = tuple(candidate for candidate in candidates[0] if matches(candidate))
                    if not options:
                        # Die verifizierte Suche kann Kandidaten ausserhalb der Kurzliste waehlen.
                        # Auch die kurze Reserve gehört zu einer bereits geprüften Kette.
                        candidates, pair_maps, pair_saved = rank(left, right, exhaustive=True)
                        options = tuple(candidate for candidate in candidates[0] if matches(candidate))
                    if not options:
                        return None
            elif position in required:
                options = tuple(candidate for candidate in options
                                if round(candidate.score * 100) >= MIN_PASSEND_PERCENT)
                if not options:
                    return None
            snapshots.append(options)
            maps.append(pair_maps[0])
            saved += pair_saved
        while True:
            linked = _chainable(snapshots, [item.track for item in sequence])
            options = tuple(map(tuple, linked)) if all(linked) else tuple(snapshots)
            proposed = _build_generation_result(
                run_id=base.run_id, mode=base.mode, occurrences=sequence,
                input_tracks=max(base.graph_stats.input_tracks, len(sequence)),
                invalid_bpm_excluded=base.graph_stats.invalid_bpm_excluded,
                bpm_tolerance=base.bpm_tolerance, context=context, choice_snapshot=choices,
                cancel_check=cancel_check, ranked_boundaries=(options, tuple(maps), saved),
            )
            _check_cancel(cancel_check)
            if any(proposed.recommendations[i].plan is None
                   or proposed.recommendations[i].compatibility_score < MIN_PASSEND_PERCENT for i in required):
                return None
            if any(proposed.boundaries[i].selected is None for i, previous in pinned.items()
                   if previous is not None):
                return None
            failed = None
            for i in sorted(required):
                plan = proposed.recommendations[i].plan
                first, second = sequence[i].track, sequence[i + 1].track
                if _source_end_b(plan, first, second) is None or (
                    audible is not None and not audible(i, plan, first, second)
                ):
                    failed = i
                    break
            if failed is None:
                _check_cancel(cancel_check)
                if any(boundary.selected is None for boundary in proposed.boundaries):
                    return proposed
                return offer_candidates(proposed, [
                    offers.get(i, edge) for i, edge in enumerate(snapshots)])
            # Den nächsten Kandidaten desselben Paars versuchen.
            selected = proposed.boundaries[failed].selected
            remaining = tuple(c for c in snapshots[failed] if c.key != selected.key)
            if not remaining or len(remaining) == len(snapshots[failed]):
                return None
            snapshots[failed] = remaining

    pinned = {i: boundary.selected for i, boundary in enumerate(base.boundaries[:index])}
    if action == "insert":
        if len(base.tracks) >= SECURITY_MAX_PLAYLIST_SIZE:
            raise ValueError("Die maximale Playlist-Länge ist bereits erreicht.")
        pinned.update({i + 1: boundary.selected
                       for i, boundary in enumerate(base.boundaries) if i > index})
        offers.update({i + 1: edge.snapshots for i, edge in enumerate(base.boundaries) if i > index})
        anchor, following = prefix[-1].track, suffix[0].track
        external_cancel = cancel_check
        checked = 0

        def cancel_check():
            if external_cancel is not None and external_cancel():
                return True
            if time.monotonic() >= deadline:
                raise ValueError(f"Zeitlimit der Suche nach einem Zusatztitel erreicht: "
                                 f"{checked} von {len(extras)} Titeln geprüft.")
            return False

        def bridge_priority(item):
            _check_cancel(cancel_check)
            score = min(calculate_compatibility(anchor, item, base.bpm_tolerance, **context),
                        calculate_compatibility(item, following, base.bpm_tolerance, **context))
            uses = sum((transition_history or {}).get(transition_history_key(a, b), 0)
                       for a, b in ((anchor, item), (item, following)))
            return uses, -score, item.track_id

        bridges = sorted((track for track in extras if direction_fits(anchor, track, base.mode)
                          and direction_fits(track, following, base.mode)), key=bridge_priority)
        _check_cancel(cancel_check)
        with TemporaryDirectory(prefix="hpg-repair-") as directory, _render_session(verify_audio, cancel_check) as render_clip:
            clip = Path(directory) / "transition.wav"

            class SkipBridge(Exception):
                pass

            def audible(i, plan, first, second):
                try:
                    passed, evidence = _render_with_evidence(render_clip, clip, plan, first, second)
                    if passed:
                        measured[i] = plan, evidence
                    return passed
                except TransitionSourceError as error:
                    side = _source_index(error, first, second)
                    if side is not None and (first, second)[side] is not track:
                        raise TransitionSourceError(_source_message(error, first, second)) from error
                    raise SkipBridge(_source_message(error, first, second)) from error

            for checked, track in enumerate(bridges):
                _check_cancel(cancel_check)
                try:
                    proposed = build((*prefix, added[track.track_id], *suffix), pinned, {index, index + 1},
                                     audible if verify_audio else None)
                except SkipBridge as error:
                    logging.getLogger(__name__).warning("Brücke %s übersprungen: %s", track.filePath, error)
                    continue
                if proposed is not None:
                    return finish(proposed)
        raise ValueError("Keinen passenden zusätzlichen Track für beide Übergänge gefunden.")

    preferred = tuple(item.track for item in (*prefix[-1:], *suffix))
    incoming = base.boundaries[index - 1].selected if index else None
    diagnostics = []
    revised = generate_verified_set(
        (*preferred, *extras), len(preferred), base.bpm_tolerance, context, choices, cancel_check,
        mode=base.mode, render_audio=verify_audio, preferred=preferred,
        start_track=prefix[-1].track, incoming_candidate=incoming, transition_history=transition_history,
        previous_songs=previous if previous and action == "replace" else None,
        prefix_songs=songs[:index], keep_all=action == "reorder",
        incoming_bpm=prefix[-2].track.bpm if incoming is not None else None,
        audio_diagnostics=diagnostics,
    )
    if verify_audio:
        for i, (rec, evidence) in enumerate(zip(revised.recommendations, diagnostics, strict=True), index):
            measured[i] = rec.plan, evidence
    pinned.update({index + i: boundary.selected for i, boundary in enumerate(revised.boundaries)})
    offers.update({index + i: edge.snapshots for i, edge in enumerate(revised.boundaries)})
    available = {}
    for item in (*suffix, *added.values()):
        available.setdefault(id(item.track), deque()).append(item)
    revised_suffix = tuple(available[id(track)].popleft() for track in revised.tracks[1:])
    proposed = build((*prefix, *revised_suffix), pinned, range(index, len(base.tracks) - 1))
    if proposed is None:
        raise ValueError("Keine passende Fortsetzung mit dem bisherigen Einstieg gefunden.")
    if previous and action == "replace":
        check_new_songs(len(songs), sum(song_key(t) not in previous for t in proposed.tracks))
    return finish(proposed)


def _is_saved_choice(candidate):
    return bool(dict(getattr(candidate, "flags", ())).get("gespeicherte_wahl"))


def _entry_window(candidate):
    """Alles, was vom Einstieg den nächsten Ausstieg begrenzt (neben dem Quelltempo)."""
    return (getattr(candidate, 't_in', candidate.key), getattr(candidate, 'overlap_sec', None),
            getattr(candidate, 'bpm_relation', None))


def generate_verified_set(tracks, length, tolerance, context, choices, cancel_check, history=None, progress=None,
                          *, mode="Harmonic Flow", render_audio=True, preferred=(),
                          start_track=None, incoming_candidate=None, transition_history=None,
                          last_order=(), incoming_bpm=None, previous_songs=None, audio_diagnostics=None,
                          prefix_songs=(), keep_all=False):
    """Sucht eine vollständig geprüfte Kette.

    ``previous_songs`` (song_key der letzten Liste, auch leer) kennzeichnet eine
    neue Liste: jeder Song nur einmal, mindestens die Hälfte neu. Bei Reparaturen
    zählt der feste Anfang mit. Warm-Up und Cool-Down halten immer die Richtung.
    """
    _check_cancel(cancel_check)
    if start_track is not None:
        # An anchored repair may start from an existing set with repeated titles.
        pool = [track for track in tracks if is_valid_bpm(getattr(track, "bpm", None))]
    elif previous_songs is not None:
        pool = song_pool(tracks, anchored=length > 1)
    else:
        pool = _eligible_unique(tracks)
    if len(pool) < length:
        raise ValueError(f"{len(pool)} analysierte Titel für {length} Plätze verfügbar.")
    known = [bool(previous_songs) and song_key(track) in previous_songs for track in pool]
    max_known = length
    if previous_songs:
        total = length + len(prefix_songs)
        retained = sum(song in previous_songs for song in prefix_songs)
        max_known = total - required_new(total) - retained
        check_new_songs(total, len(prefix_songs) - retained + min(length, known.count(False)))
    run_id = uuid4().hex
    items = [TrackOccurrence(run_id=run_id, ordinal=i, track=t) for i, t in enumerate(pool)]
    ranked = {}
    verified = {}
    proofs = {}
    latest_exit = {}
    rejected_dead_ends = 0
    rotation = (history or {}).get("last_exported", {})
    transition_history = transition_history or {}
    identities = [transition_history_key(track, track)[0] for track in pool] if transition_history else ()
    if identities:
        pool_ids = set(identities)
        if not any(a in pool_ids and b in pool_ids for a, b in transition_history):
            identities = ()
    order = {track.track_id: i for i, track in enumerate(preferred)}

    def preference(i):
        return order.get(pool[i].track_id, len(order))

    def use_count(a, b):
        return transition_history.get((identities[a], identities[b]), 0) if identities else 0

    best = 0
    scheduled_states = {}
    best_complete = None
    identical_complete = None
    states_entered = 0
    started = time.monotonic()
    deadline = started + MAX_SEARCH_SECONDS
    total_seconds = search_time_limit(length)
    external_cancel = cancel_check
    phase = "suchen"

    class SearchLimit(Exception):
        """Beendet nur die Suche nach weniger Wiederholungen; eine Kette steht bereits."""

    def limit_reached(message):
        if best_complete is not None or identical_complete is not None:
            raise SearchLimit
        raise ValueError(message)

    def search_cancelled():
        if external_cancel is not None and external_cancel():
            return True
        if phase == "veröffentlichen":
            return False
        if phase == "verbessern":
            if time.monotonic() >= deadline:
                raise TimeoutError("Zeitlimit der Suche erreicht")
            return False
        if time.monotonic() - started >= total_seconds:
            limit_reached(f"Gesamtzeitlimit der Übergangssuche erreicht: {best}/{length} Titel")
        if time.monotonic() >= deadline:
            limit_reached(
                f"Übergangssuche nach {MAX_SEARCH_SECONDS:g} Sekunden ohne neue Kettenlänge begrenzt. "
                f"Keine vollstaendige Kette mit {length} Titeln gefunden; "
                f"laengste gepruefte Kette: {best}."
            )
        return False

    cancel_check = search_cancelled

    def state(last, previous, visited, previous_repeat, matches_last, source):
        # Gleicher Einstieg kann je nach Quelltempo und Blenddauer früher enden.
        entry = (*_entry_window(previous), pool[source].bpm)
        return last, entry, frozenset(visited), previous_repeat, matches_last

    def result(path, edges, *, include_dj_notes=True):
        sequence = tuple(TrackOccurrence(run_id=run_id, ordinal=i, track=pool[k]) for i, k in enumerate(path))
        return _build_generation_result(
            run_id=run_id, mode=mode, occurrences=sequence,
            input_tracks=len(sequence), invalid_bpm_excluded=0, bpm_tolerance=tolerance,
            context=context, choice_snapshot=choices, cancel_check=cancel_check,
            include_dj_notes=include_dj_notes,
            ranked_boundaries=(tuple((c,) for c in edges),
                               tuple(ranked[a,b][1][0] for a,b in zip(path,path[1:])),
                               sum(ranked[a,b][2] for a,b in zip(path,path[1:]))),
        )

    deferred = object()
    audio_rejected = object()

    excluded_sources = set()
    excluded_pairs = set()
    shrink_all = previous_songs is None and start_track is None and length == len(pool) and not keep_all

    class RetrySearch(Exception):
        """Restart the path search with the remaining sources and existing proofs."""

    def source_failure(a, b, error):
        side = _source_index(error, pool[a], pool[b])
        detail = _source_message(error, pool[a], pool[b])
        bad = (a, b)[side] if side is not None else None
        if keep_all or (bad is not None and pool[bad] is start_track):
            raise TransitionSourceError(detail) from error
        logging.getLogger(__name__).warning("Audioquelle übersprungen: %s", detail)
        if bad is None:
            excluded_pairs.add((a, b))
        else:
            excluded_sources.update(i for i, t in enumerate(pool) if t.track_id == pool[bad].track_id)
        raise RetrySearch from error

    def check(a, b, c):
        """Prüft einen Übergang einmal: True, False oder audio_rejected."""
        key = a,b,c.key
        if key not in verified:
            recommendation = result([a,b],[c], include_dj_notes=False).recommendations[0]
            plan = recommendation.plan
            ok = plan is not None and recommendation.compatibility_score >= MIN_PASSEND_PERCENT
            if ok and isinstance(plan, TransitionPlan):
                ok = _source_end_b(plan, pool[a], pool[b]) is not None
            if ok and render_audio:
                try:
                    audible, evidence = _render_with_evidence(render_once, clip, plan, pool[a], pool[b])
                except TransitionSourceError as error:
                    if phase == "verbessern":
                        raise TransitionSourceError(_source_message(error, pool[a], pool[b])) from error
                    source_failure(a, b, error)
                if audible:
                    proofs[key] = plan, evidence
                verified[key] = True if audible else audio_rejected
            else:
                verified[key] = bool(ok)
        return verified[key]

    def confirm(path, edges):
        """Baut die ganze Kette und belegt jeden Plan, der veröffentlicht würde.

        Im Zusammenhang der Kette kann ein Plan vom geprüften Paar abweichen.
        Dann zählt nur eine neue Messung. None: ein Übergang bestand sie nicht.
        """
        final = result(path, edges)
        _check_cancel(cancel_check)
        if final.path_stats.planned != length-1 or not transitions_fit(final):
            raise RuntimeError("Geprüfte Übergangskette konnte nicht publiziert werden.")
        observations = []
        if render_audio:
            for a, b, edge, rec in zip(path, path[1:], edges, final.recommendations):
                plan, evidence = proofs.get((a, b, edge.key), (None, None))
                try:
                    if plan == rec.plan:
                        _source_evidence_current(pool[a], pool[b], evidence)
                    else:
                        audible, evidence = _render_with_evidence(render_once, clip, rec.plan, pool[a], pool[b])
                        if not audible:
                            verified[a, b, edge.key] = audio_rejected
                            return None
                except TransitionSourceError as error:
                    source_failure(a, b, error)
                observations.append(evidence)
        offered = [[c for c in ranked[a, b][0][0] if verified.get((a, b, c.key), True) is True]
                   for a, b in zip(path, path[1:])]
        return offer_candidates(final, offered), observations

    def best_edges(path, found, by_quality, allowed):
        """Beste durchgehende Kette aus erlaubten Übergängen für eine feste Reihenfolge.

        Zuerst zählt die Zahl der gespeicherten Wahlen. Danach zählt die
        Qualität oder, ohne by_quality, die Nähe zur gefundenen Kette.
        """
        chains = {None: ((0, 0, 0), (), incoming_candidate)}
        for i, pair in enumerate(zip(path, path[1:])):
            source_bpm = pool[path[i-1]].bpm if i else incoming_bpm
            previous, chains, before = tuple(chains.values()), {}, {}
            for c in ranked[pair][0][0]:
                if not allowed(i, c):
                    continue
                leave = getattr(c, 't_out', c.key)
                if leave not in before:
                    before[leave] = max((chain for chain in previous if chain[2] is None or
                                         _candidate_link_consistent(chain[2], c, pool[pair[0]], source_bpm)),
                                        key=lambda chain: chain[0], default=None)
                if before[leave] is None:
                    continue
                merit, edges, _ = before[leave]
                # Ganze Zahlen, damit gleich gute Ketten wirklich gleich zählen.
                points, kept = round(getattr(c, 'score', 0.) * 1_000_000), c.key == found[i].key
                own = _is_saved_choice(c), *((points, kept) if by_quality else (kept, points))
                merit = tuple(a + b for a, b in zip(merit, own))
                window = _entry_window(c)
                if window not in chains or merit > chains[window][0]:
                    chains[window] = merit, (*edges, c), c
        return max(chains.values(), key=lambda chain: chain[0])[1]

    def improve(path, edges, repeated):
        """Setzt gespeicherte Wahlen und bei Wiederholung bessere Übergänge ein.

        Die Suche nimmt den frühesten Einstieg, weil er den meisten Platz für
        den nächsten Ausstieg lässt. Verbessert wird erst danach in der
        gefundenen Reihenfolge. So kostet es keine Suchzustände. Reicht die
        Zeit nicht, gilt die beste bis dahin vollständig geprüfte Kette.
        """
        nonlocal phase, deadline
        pairs = tuple(zip(path, path[1:]))
        if not repeated and not any(_is_saved_choice(c) for pair in pairs for c in ranked[pair][0][0]):
            return edges
        rejections = {}

        def checked(i, c):
            return verified.get((*pairs[i], c.key)) is True

        def possible(i, c):
            # Eine gespeicherte Wahl darf bis zum Zeitlimit weitersuchen, reine Qualität nicht.
            return checked(i, c) or ((*pairs[i], c.key) not in verified and (
                not by_quality or rejections.get(i, 0) < MAX_AUDIO_REJECTIONS_BEFORE_ROTATION))

        phase = "verbessern"
        # Eine Kette, die erst am Ende der Suche feststeht, bekommt eigene Zeit.
        deadline = (time.monotonic() + MAX_IMPROVE_SECONDS if repeated
                    else min(deadline, started + total_seconds))
        try:
            # Erst die Wahlen sichern, dann mit der restlichen Zeit die Qualität.
            for by_quality in (False, True) if repeated else (False,):
                unchecked = True
                while unchecked:
                    _check_cancel(cancel_check)
                    wanted = best_edges(path, edges, by_quality, possible)
                    unchecked = [(i, c) for i, c in enumerate(wanted) if not checked(i, c)]
                    for i, c in unchecked:
                        verdict = check(*pairs[i], c)
                        if verdict is not True:
                            rejections[i] = rejections.get(i, 0) + (verdict is audio_rejected)
                            break
        except InterruptedError:
            raise
        except TransitionSourceError as error:
            logging.getLogger(__name__).warning("Geprüfte Kette beibehalten: %s", error)
            return edges
        except Exception as error:
            # Auch ein abgestürzter Renderer darf die fertige Kette nicht kosten.
            logging.getLogger(__name__).warning(
                "Gefundene Kette nicht vollständig verbessert: %s", error,
                exc_info=not isinstance(error, TimeoutError))
        return best_edges(path, edges, repeated, checked)

    def finish(path, edges, repeated):
        nonlocal phase
        better = improve(path, edges, repeated)
        phase = "veröffentlichen"  # Die Kette steht. Nur ein Abbruch stoppt sie noch.
        confirmed = confirm(path, better)
        if confirmed is None and better != edges:
            confirmed = confirm(path, edges)
        if confirmed is None:
            phase = "suchen"
            return None
        final, observations = confirmed
        if previous_songs is not None and not prefix_songs:
            check_song_list(final.tracks, length, previous_songs)
        if render_audio:
            _assert_observation_count(final, observations)
            for a, b, evidence in zip(path[:-1], path[1:], observations, strict=True):
                try:
                    _source_evidence_current(pool[a], pool[b], evidence)
                except TransitionSourceError as error:
                    source_failure(a, b, error)
        if audio_diagnostics is not None:
            audio_diagnostics.extend(observations)
        logging.getLogger(__name__).info(
            "Verifizierte Kette: %d Titel, %d aussichtslose Einstiege verworfen, "
            "%d Paare bewertet, %d Suchzweige zeitweise zurückgestellt",
            length, rejected_dead_ends, len(ranked), rotations)
        return final

    # Vom möglichen Ende her zählen. Bei fast identischen BPM kann eine
    # Folge kleiner, zulässiger Schritte die Rundungstoleranz überbrücken.
    tempo_order = []
    tempo_group = {}
    # Bei „Alle“ kann ein Renderfehler die erforderliche Länge noch reduzieren.
    if mode in ("Warm-Up", "Cool-Down") and not (shrink_all and render_audio):
        tempo_order = sorted(range(len(pool)), key=lambda i: pool[i].bpm,
                             reverse=mode == "Warm-Up")
        group = 0
        for pos, i in enumerate(tempo_order):
            if pos and not direction_fits(pool[tempo_order[pos - 1]], pool[i], mode):
                group += 1
            tempo_group[i] = group

    def earliest_viable_group(visited, remaining):
        """Ein früherer Block enthält zu wenige Titel für alle Restplätze."""
        if not tempo_order or remaining <= 1:
            return 0
        for i in tempo_order:
            if i not in visited and i not in excluded_sources:
                remaining -= 1
                if not remaining:
                    return tempo_group[i]
        return len(pool)

    def options(a, previous, visited, cost, previous_repeat, matches_last, source_bpm):
        nonlocal rejected_dead_ends
        slice_start = time.monotonic()
        def rotate_due():
            now = time.monotonic()
            # Bei ausbleibendem Fortschritt auch Geschwisterpfade untersuchen.
            return now > deadline - MAX_SEARCH_SECONDS / 2 and now - slice_start >= 3.
        known_full = sum(known[i] for i in visited) >= max_known

        def priority(i):
            _check_cancel(cancel_check)
            return use_count(a, i), preference(i), known[i], rotation.get(pool[i].track_id, 0)

        def ordered():
            from itertools import groupby
            cutoff = earliest_viable_group(visited, length - len(visited))
            eligible = (i for i in range(len(pool)) if i not in visited and not (known_full and known[i])
                        and tempo_group.get(i, 0) >= cutoff
                        and i not in excluded_sources and (a, i) not in excluded_pairs
                        and direction_fits(pool[a], pool[i], mode))
            for _, group in groupby(sorted(eligible, key=priority), key=priority):
                tied = list(group)
                if len(tied) > 1:
                    def score(i):
                        _check_cancel(cancel_check)
                        return -calculate_compatibility(pool[a], pool[i], tolerance, **context), pool[i].track_id
                    tied.sort(key=score)
                yield from tied

        untried = ((b, None) for b in ordered())
        retries = deque()
        while True:
            _check_cancel(cancel_check)
            target = next(untried, None)
            if target is None:
                if not retries:
                    return
                target = retries.popleft()
            b, candidates = target
            uses = use_count(a, b)
            repeat = uses > 0
            matches_next = matches_last and identities[b] == last_order[len(visited)]
            if matches_next and len(visited) + 1 == length and identical_complete is not None:
                continue
            next_cost = (cost[0] + repeat, cost[1] + (previous_repeat and repeat), cost[2] + uses)
            if best_complete is not None and next_cost >= best_complete[0]:
                continue
            if rotate_due():
                yield deferred
                slice_start = time.monotonic()
            if (a,b) not in ranked:
                # Die erste Rangliste ist fuer Anzeige kurz. Bei der Suche auch
                # spaetere gueltige Ein-/Ausstiege zulassen, statt dieselben
                # wenigen, fuer die Gesamtkette ungeeigneten Punkte umzuordnen.
                # Verschieden lange Phrasen verstecken eine passende kurze Blende
                # leicht hinter der Anzeigegrenze.
                mixed_units = render_audio and pool[a].phrase_unit != pool[b].phrase_unit
                ranked[a,b] = _rank_fixed_boundaries(
                    (items[a],items[b]), tolerance, context, choices, cancel_check, 30,
                    **({"exhaustive": True} if identities or mixed_units else {}),
                    **({"render_reserve": True} if render_audio else {}),
                )
            if candidates is None:
                # Fruehere Einstiege lassen mehr Platz fuer den naechsten Ausstieg.
                candidates = iter(sorted(ranked[a,b][0][0], key=lambda c: (
                    _audio_candidate_priority(c, pool[a], pool[b]) if render_audio else
                    (getattr(c, 't_in', float('inf')), -getattr(c, 'score', 0.)))))
            audio_rejections = 0
            for c in candidates:
                key_state = state(b, c, visited | {b}, repeat, matches_next, a)
                if scheduled_states.get(key_state, (float("inf"),)) <= next_cost:
                    continue
                if previous and not _candidate_link_consistent(previous,c,pool[a],source_bpm):
                    continue
                if len(visited) + 1 < length and hasattr(c, 't_in'):
                    if b not in latest_exit:
                        latest_exit[b] = _latest_usable_exit(pool[b], cancel_check)
                    if not _candidate_link_consistent(c, SimpleNamespace(t_out=latest_exit[b]), pool[b], pool[a].bpm):
                        rejected_dead_ends += 1
                        continue
                if rotate_due():
                    yield deferred
                    slice_start = time.monotonic()
                verdict = check(a, b, c)
                if verdict is audio_rejected:
                    audio_rejections += 1
                    if audio_rejections >= MAX_AUDIO_REJECTIONS_BEFORE_ROTATION:
                        # Andere Ziele prüfen, bevor dieses Paar erneut gerendert wird.
                        retries.append((b, candidates))
                        break
                    continue
                if verdict:
                    audio_rejections = 0
                    yield b, c, next_cost, repeat, matches_next
                    # Während der Prüfung des Kindpfads ruhte dieser Iterator.
                    slice_start = time.monotonic()

    def search():
        nonlocal best, best_complete, identical_complete, deadline, states_entered, rotations
        cutoff = earliest_viable_group(frozenset(), length)
        seeds = sorted((i for i in range(len(pool)) if i not in excluded_sources
                        and tempo_group.get(i, 0) >= cutoff), key=lambda i: (
            preference(i), rotation.get(pool[i].track_id, 0), abs(pool[i].bpm-126)))
        if start_track is not None:
            seeds = [i for i in seeds if pool[i] is start_track][:1]

        def seed_frame(seed):
            visited = frozenset((seed,))
            initial_cost = (0, 0, 0)
            matches_last = bool(identities and len(last_order) == length and identities[seed] == last_order[0])
            candidates = options(seed, incoming_candidate, visited, initial_cost, False, matches_last, incoming_bpm)
            return (seed,), (), visited, initial_cost, matches_last, candidates

        if max_known == 0:
            seeds = [i for i in seeds if not known[i]]
        rotations = 0
        remaining_seeds = iter(seeds)
        try:
            for seed in remaining_seeds:
                pending = deque([seed_frame(seed)])
                while pending:
                    _check_cancel(cancel_check)
                    frame = pending.popleft()
                    path, edges, visited, cost, matches_last, candidates = frame
                    if best_complete is not None and cost >= best_complete[0]:
                        continue
                    # Auch ein besuchter Starttitel ist eine Kette der Länge eins.
                    best = max(best, len(path))
                    if display:
                        display.update(pool[i] for i in path)
                    if len(path) == length:
                        # Weitere Treffer derselben Kosten haben dieselbe Reihenfolge.
                        # Ihre Übergänge vergleicht improve nach der Suche.
                        if matches_last:
                            identical_complete = identical_complete or (path, edges)
                            continue
                        if not cost[0]:
                            final = finish(path, edges, False)
                            if final is not None:
                                return final
                            continue
                        if confirm(path, edges) is None:
                            continue
                        best_complete = cost, path, edges
                        deadline = time.monotonic() + MAX_ROTATION_SECONDS
                        continue
                    step = next(candidates, None)
                    if step is None:
                        continue
                    if step is deferred:
                        rotations += 1
                        # Ein alleinstehender Suchzweig braucht ein anderes Ziel zum Abgeben.
                        if not pending:
                            next_seed = next(remaining_seeds, None)
                            if next_seed is not None:
                                pending.append(seed_frame(next_seed))
                        pending.append(frame)
                        continue
                    pending.appendleft(frame)
                    b, c, next_cost, repeat, matches_next = step
                    used = visited | {b}
                    next_state = state(b, c, used, repeat, matches_next, path[-1])
                    if scheduled_states.get(next_state, (float("inf"),)) <= next_cost:
                        continue
                    # Dieselbe Zukunft nur einmal bearbeiten, auch solange ein
                    # anderer Iterator mit identischem Zustand noch pausiert ist.
                    scheduled_states[next_state] = next_cost
                    states_entered += 1
                    if states_entered > MAX_SEARCH_STATES:
                        limit_reached(f"Uebergangssuche nach {MAX_SEARCH_STATES} Suchzustaenden begrenzt. "
                                      f"Laengste gepruefte Kette: {best}.")
                    new_path = (*path, b)
                    if len(new_path) > best:
                        best = len(new_path)
                        deadline = time.monotonic() + MAX_SEARCH_SECONDS
                    pending.appendleft((new_path, (*edges, c), used, next_cost, matches_next,
                                        options(b, c, used, next_cost, repeat, matches_next, pool[path[-1]].bpm)))
        except SearchLimit:
            pass
        selected = best_complete[1:] if best_complete is not None else identical_complete
        if selected is not None:
            selected = finish(*selected, True)
        if selected is not None:
            if display:
                display.update(selected.tracks)
            _check_cancel(cancel_check)
            return selected
        raise ValueError(f"Keine vollständig geprüfte Kette mit {length} Titeln gefunden. Längste Kette: {best}.")

    _check_cancel(cancel_check)
    with TemporaryDirectory(prefix="hpg-verified-") as directory, _render_session(render_audio, cancel_check) as render_clip:
        render_once = _skip_dead_deck_a_windows(render_clip)
        clip = Path(directory)/"transition.wav"
        from .playlist_results import OrderProgress
        display = OrderProgress(progress, cancel_check) if progress else None
        rotations = 0
        while True:
            try:
                return search()
            except RetrySearch:
                # A pending frame or previous winner may still contain the failed source.
                phase = "suchen"
                deadline = min(time.monotonic() + MAX_SEARCH_SECONDS, started + total_seconds)
                best_complete = identical_complete = None
                scheduled_states.clear()
                best = 0
                available = len(pool) - len(excluded_sources)
                if previous_songs:
                    remaining_new = sum(not old and i not in excluded_sources for i, old in enumerate(known))
                    check_new_songs(total, len(prefix_songs) - retained + min(length, remaining_new))
                if shrink_all:
                    length = available
                if not length or available < length:
                    raise ValueError(f"Nur {available} erreichbare Titel für {length} Plätze verfügbar.") from None
                _check_cancel(cancel_check)
