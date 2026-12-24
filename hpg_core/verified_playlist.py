"""Build a cue-consistent set, preferring the selected strategy's track order."""
from collections import deque
from concurrent.futures import ProcessPoolExecutor, wait
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import logging
import time
from types import SimpleNamespace

import numpy as np
import soundfile as sf

from .candidate_path import (
    _candidate_link_consistent, _check_cancel, _incoming_end, _middle_window_fits,
)
from .config import MAX_TRANSITION_OVERLAP_SECONDS, SECURITY_MAX_PLAYLIST_SIZE
from .models import QUANTIZE_TOLERANCE_SEC, is_nonnegative_finite, is_valid_bpm
from .playlist import _build_generation_result, _rank_fixed_boundaries, calculate_compatibility
from .playlist_results import TrackOccurrence, TransitionPlan
from .playlist_selection import (
    _eligible_unique, _selection_pool, transition_history_key, MembershipIdentity, novelty_previous,
    previous_member, validate_selected_membership, direction_fits,
)
from .theme import MIN_PASSEND_PERCENT
from .transition_renderer import (
    BeatSyncError, TransitionClipSpec, TransitionLoudnessError, TransitionHarmonyError, TransitionSourceError, ReferenceDeckABeatSyncError, deck_a_window_key,
)


MAX_SEARCH_STATES = 5000
MAX_SEARCH_SECONDS = 90.
MAX_TOTAL_SEARCH_SECONDS = 300.
MAX_AUDIO_REJECTIONS_BEFORE_ROTATION = 2


class _MissingAudioSource(Exception):
    """Eine analysierte Quelldatei ist inzwischen nicht mehr verfügbar."""


@contextmanager
def _render_session(enabled, cancel_check):
    from .app_workers import TransitionRenderWorker, _render_clip_subprocess_wrapper
    executor = ProcessPoolExecutor(max_workers=1) if enabled else None

    def render(spec, destination):
        for path in (spec.track_a_path, spec.track_b_path):
            if not Path(path).is_file():
                raise _MissingAudioSource(path)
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
    except (BeatSyncError, TransitionLoudnessError, TransitionHarmonyError, TransitionSourceError, _MissingAudioSource):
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


def _source_evidence_current(first, second, evidence):
    """Reuse only a bound source snapshot; a proven change aborts stale analysis."""
    from .transition_renderer import _source_state
    before = evidence.get("source_state_before")
    after = evidence.get("source_state_after")
    if not (isinstance(before, (tuple, list)) and len(before) == 2
            and isinstance(after, (tuple, list)) and len(after) == 2):
        return False
    current = (_source_state(first.filePath), _source_state(second.filePath))
    for old, measured, now in zip(before, after, current):
        if ((old is not None and old != measured)
                or (measured is not None and measured != now)):
            raise TransitionSourceError("Audioquelle seit Uebergangsmessung geaendert")
    return all(old is not None and old == measured == now
               for old, measured, now in zip(before, after, current))


def _assert_current_observations(result, observations):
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
        response = render_clip(spec, destination)
        after = (_source_state(spec.track_a_path), _source_state(spec.track_b_path))
        if any(a is not None and a != b for a,b in zip(before, after)):
            raise TransitionSourceError("Audioquelle waehrend Uebergangsmessung geaendert")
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
    unconfirmed_phrasebasis = 0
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
        if not all(rec.get(f"phrase_reference_{side}") or rec.get(f"phrase_basis_{side}") == "audio_novelty"
                   for side in ("a", "b")):
            unconfirmed_phrasebasis += 1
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
                unconfirmed_phrasebasis_transitions=unconfirmed_phrasebasis,
                unconfirmed_phraseperiod_transitions=unconfirmed_period,
                unconfirmed_phraseorigin_transitions=unconfirmed_phrase_origin,
                unconfirmed_source_proof_transitions=unconfirmed_source_proof,
                candidate_scope_incomplete_transitions=incomplete_candidate_scope,
                fully_confirmed=(len(records or ())==expected and not unknown_transitions
                                 and not unconfirmed and not unconfirmed_barphase
                                 and not unconfirmed_period and not unconfirmed_phrase_origin
                                 and not unconfirmed_source_proof and not incomplete_candidate_scope))


def verify_fixed_result_audio(result, cancel_check=None):
    """Prüft die endgültigen Pläne einer festen Reihenfolge ohne Ersatzsuche."""
    _check_cancel(cancel_check)
    if not transitions_fit(result):
        raise ValueError("Die gewünschte Änderung ergibt keine vollständige passende Übergangskette.")
    observations = []
    with TemporaryDirectory(prefix="hpg-verified-edit-") as directory, _render_session(True, cancel_check) as render_clip:
        clip = Path(directory) / "transition.wav"
        for rec, first, second in zip(result.recommendations, result.tracks, result.tracks[1:]):
            _check_cancel(cancel_check)
            ok, evidence = _render_with_evidence(render_clip, clip, rec.plan, first, second)
            if not ok:
                raise ValueError(f"Übergang {rec.index + 1}→{rec.index + 2} hat die Audioprüfung nicht bestanden.")
            observations.append(evidence)
    _check_cancel(cancel_check)
    _assert_current_observations(result, observations)
    return observations


def propose_transition_repair(base, index, action, library, cancel_check=None, *, verify_audio=False):
    """Return a proposal using the current set's analyses, choices and tolerances."""
    if not 0 <= index < len(base.tracks) - 1:
        raise ValueError("Der Übergang ist in der aktuellen Playlist nicht vorhanden.")
    if action not in {"insert", "reorder", "replace"}:
        raise ValueError("Unbekannte Reparaturaktion.")
    _check_cancel(cancel_check)
    if action == "insert":
        deadline = time.monotonic() + MAX_TOTAL_SEARCH_SECONDS
    context = base.scoring_context_dict()
    choices = base.candidate_choice_snapshot_dict()
    prefix = base.occurrences[:index + 1]
    suffix = base.occurrences[index + 1:]
    existing = {track.track_id for track in base.tracks}
    extras = [] if action == "reorder" else [
        track for track in _eligible_unique(library) if track.track_id not in existing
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
                exhaustive=exhaustive,
            )
        return ranked[key]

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
                        return (candidate.key[:-1], candidate.t_out, candidate.t_in, candidate.overlap_sec) == (
                            previous.key[:-1], previous.t_out, previous.t_in, previous.overlap_sec)

                    options = tuple(candidate for candidate in candidates[0] if matches(candidate))
                    if not options:
                        # Die verifizierte Suche kann Kandidaten ausserhalb der Kurzliste waehlen.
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
            proposed = _build_generation_result(
                run_id=base.run_id, mode=base.mode, occurrences=sequence,
                input_tracks=max(base.graph_stats.input_tracks, len(sequence)),
                invalid_bpm_excluded=base.graph_stats.invalid_bpm_excluded,
                bpm_tolerance=base.bpm_tolerance, context=context, choice_snapshot=choices,
                cancel_check=cancel_check, ranked_boundaries=(tuple(snapshots), tuple(maps), saved),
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
                    audible is not None and not audible(plan, first, second)
                ):
                    failed = i
                    break
            if failed is None:
                _check_cancel(cancel_check)
                return proposed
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
            return -score, item.track_id

        bridges = sorted(extras, key=bridge_priority)
        _check_cancel(cancel_check)
        with TemporaryDirectory(prefix="hpg-repair-") as directory, _render_session(verify_audio, cancel_check) as render_clip:
            clip = Path(directory) / "transition.wav"

            def audible(plan, first, second):
                return _renders_audibly(render_clip, clip, plan, first, second)

            for checked, track in enumerate(bridges):
                _check_cancel(cancel_check)
                proposed = build((*prefix, added[track.track_id], *suffix), pinned, {index, index + 1},
                                 audible if verify_audio else None)
                if proposed is not None:
                    return proposed
        raise ValueError("Keinen passenden zusätzlichen Track für beide Übergänge gefunden.")

    preferred = tuple(item.track for item in (*prefix[-1:], *suffix))
    incoming = base.boundaries[index - 1].selected if index else None
    revised = generate_verified_set(
        (*preferred, *extras), len(preferred), base.bpm_tolerance, context, choices, cancel_check,
        mode=base.mode, render_audio=verify_audio, preferred=preferred,
        start_track=prefix[-1].track, incoming_candidate=incoming,
        incoming_bpm=prefix[-2].track.bpm if incoming is not None else None,
    )
    pinned.update({index + i: boundary.selected for i, boundary in enumerate(revised.boundaries)})
    available = {}
    for item in (*suffix, *added.values()):
        available.setdefault(id(item.track), deque()).append(item)
    revised_suffix = tuple(available[id(track)].popleft() for track in revised.tracks[1:])
    proposed = build((*prefix, *revised_suffix), pinned, range(index, len(base.tracks) - 1))
    if proposed is None:
        raise ValueError("Keine passende Fortsetzung mit dem bisherigen Einstieg gefunden.")
    return proposed


def generate_verified_set(tracks, length, tolerance, context, choices, cancel_check, history=None, progress=None,
                          *, mode="Harmonic Flow", render_audio=True, preferred=(),
                          start_track=None, incoming_candidate=None, transition_history=None,
                          last_order=(), incoming_bpm=None, membership_identity=None,
                          previous_generation=None, audio_diagnostics=None,
                          search_diagnostics=None):
    _check_cancel(cancel_check)
    if start_track is not None:
        # An anchored repair may start from an existing set with repeated titles.
        pool = [track for track in tracks if is_valid_bpm(getattr(track, "bpm", None))]
    else:
        pool = _selection_pool(tracks, length, membership_identity)
    if len(pool) < length:
        raise ValueError(f"{len(pool)} analysierte Titel für {length} Plätze verfügbar.")
    previous_quota = novelty_previous(length, history if previous_generation is None else previous_generation) if start_track is None else set()
    identity = membership_identity or MembershipIdentity()
    enforce_identity = start_track is None and (membership_identity is not None or bool(previous_quota))
    run_id = uuid4().hex
    items = [TrackOccurrence(run_id=run_id, ordinal=i, track=t) for i, t in enumerate(pool)]
    ranked = {}
    verified = {}
    verified_plans = {}
    verified_evidence = {}
    neighbours = {}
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
    external_cancel = cancel_check

    class _RotationBudgetReached(Exception):
        """Stop only the optional search for fewer repeated pairs."""

    def finish_bound_rotation(reason):
        if not (render_audio and enforce_identity and best_complete is not None):
            return
        cost, complete, proofs = best_complete
        if (len(complete.tracks) != length or len(proofs) != length - 1
                or any(p.get("source_proof_status") != "source_and_pcm_bound" for p in proofs)):
            return
        if search_diagnostics is not None:
            search_diagnostics["rotation_limit"] = reason
            search_diagnostics["repeated_pairs"] = cost[0]
        raise _RotationBudgetReached

    def search_cancelled():
        if external_cancel is not None and external_cancel():
            return True
        if time.monotonic() - started >= MAX_TOTAL_SEARCH_SECONDS:
            finish_bound_rotation("total")
            if best_complete is not None or identical_complete is not None:
                raise ValueError("Gesamtzeitlimit erreicht, bevor weniger Wiederholungen ausgeschlossen werden konnten.")
            raise ValueError(f"Gesamtzeitlimit der Übergangssuche erreicht: {best}/{length} Titel")
        if time.monotonic() >= deadline:
            finish_bound_rotation("stall")
            if best_complete is not None or identical_complete is not None:
                raise ValueError("Die Übergangsrotation konnte im Zeitlimit nicht vollständig geprüft werden.")
            raise ValueError(
                f"Übergangssuche nach {MAX_SEARCH_SECONDS:g} Sekunden ohne neue Kettenlänge begrenzt. "
                f"Keine vollstaendige Kette mit {length} Titeln gefunden; "
                f"laengste gepruefte Kette: {best}."
            )
        return False

    cancel_check = search_cancelled
    quota_old = {}
    quota_content = {}
    known_content = {}
    unavailable_identity = set()
    compatibility_by_pair = {}
    scarce_new_degree = {}
    mandatory_new = False

    def quota_is_old(index):
        if index not in quota_old:
            if index in unavailable_identity:
                raise ValueError("Audioidentitaet nicht verfuegbar")
            try:
                quota_content[index] = identity(pool[index])
                quota_old[index] = previous_member(pool[index], identity, previous_quota)
            except InterruptedError:
                raise
            except (OSError, ValueError):
                unavailable_identity.add(index)
                raise
        return quota_old[index]

    # A large library can shrink below 65 after the anchor gate. Keep its
    # lazy PCM policy instead of decoding every remaining track on set two.
    small_library = len(tracks) <= 64 if hasattr(tracks, "__len__") else False

    def global_score(a, b):
        _check_cancel(cancel_check)
        if not previous_quota or not small_library:
            return calculate_compatibility(pool[a],pool[b],tolerance,**context)
        key = a,b
        if key not in compatibility_by_pair:
            compatibility_by_pair[key] = calculate_compatibility(pool[a],pool[b],tolerance,**context)
        return compatibility_by_pair[key]

    if previous_quota and small_library:
        # A small pool can establish the actual distinct new identities
        # cheaply (the preselection already measured most of them). Do not
        # scan/hash a large library just to estimate novelty.
        for i in range(len(pool)):
            _check_cancel(cancel_check)
            try:
                quota_is_old(i)
            except InterruptedError:
                raise
            except (OSError, ValueError):
                continue
        new_ids = {quota_content[i] for i in quota_old if not quota_old[i]}
        all_ids = set(quota_content.values())
        if len(new_ids) < 8 or len(all_ids) < length:
            raise ValueError(f"Nur {len(new_ids)} neue und {len(all_ids)} eindeutige Audioidentitaeten verfuegbar; "
                             "15 Titel mit mindestens 8 neuen nicht moeglich.")
        mandatory_new = len(new_ids) == 8
        if mandatory_new:
            # Global compatibility is only a cheap ordering heuristic, never
            # a substitute for a local gate. Try scarce mandatory members
            # early instead of discovering their limitations at depth eleven.
            for i in quota_old:
                if quota_old[i]:
                    continue
                scarce_new_degree[i] = sum(
                    int(direction_fits(pool[i], pool[j], mode)
                        and global_score(i,j) >= MIN_PASSEND_PERCENT)
                    + int(direction_fits(pool[j], pool[i], mode)
                          and global_score(j,i) >= MIN_PASSEND_PERCENT)
                    for j in quota_old if j != i and quota_content[i] != quota_content[j]
                )

    elif previous_quota:
        # The bounded preselection already examined these members. Reuse its
        # memoized identities without decoding the entire larger library.
        preferred_ids = {track.track_id for track in preferred}
        for i, track in enumerate(pool):
            if track.track_id not in preferred_ids:
                continue
            try:
                quota_is_old(i)
            except InterruptedError:
                raise
            except (OSError, ValueError):
                continue

    def known_novel_priority(i):
        # Unknowns in large pools remain eligible without a full audio scan.
        return 2 if quota_old.get(i) is True else 0 if quota_old.get(i) is False else 1

    def record_path(path):
        if search_diagnostics is None:
            return
        new = sum(not quota_is_old(i) for i in path) if previous_quota else None
        old = len(path)-new if new is not None else None
        previous_best = search_diagnostics.get("longest_length", 0)
        if (len(path) > previous_best or
                (len(path) == previous_best and new is not None and new > search_diagnostics.get("longest_new", -1))):
            search_diagnostics.update(longest_length=len(path), longest_new=new, longest_old=old,
                                      longest_track_ids=[pool[i].track_id for i in path])
        search_diagnostics["ranked_pairs"] = len(ranked)
        search_diagnostics["states_entered"] = states_entered

    def state(last, previous, visited, previous_repeat, matches_last, source):
        # Gleicher Einstieg kann je nach Quelltempo und Blenddauer früher enden.
        entry = (getattr(previous, 't_in', previous.key),
                 getattr(previous, 'overlap_sec', None),
                 getattr(previous, 'bpm_relation', None), pool[source].bpm)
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

    def options(a, previous, visited, cost, previous_repeat, matches_last, source_bpm):
        nonlocal rejected_dead_ends
        # Local to this exact prefix. For a fixed successor both the two-phrase
        # constraint and the end of its incoming blend are lower bounds on exit.
        covered_entries = {}
        slice_start = time.monotonic()
        def rotate_due():
            now = time.monotonic()
            # Bei ausbleibendem Fortschritt auch Geschwisterpfade untersuchen.
            if previous_quota:
                # Preserve the same overall/stall budgets, but make several
                # mandatory-member seeds yield before a single branch consumes
                # the remaining search time.
                return now - slice_start >= 6.
            return now > deadline - MAX_SEARCH_SECONDS / 2 and now - slice_start >= 3.
        if a not in neighbours:
            neighbours[a] = sorted((i for i in range(len(pool)) if i != a),
                key=lambda i: (bool(use_count(a, i)), use_count(a, i),
                               preference(i), rotation.get(pool[i].track_id,0),
                               -global_score(a,i),pool[i].track_id))
            if search_diagnostics is not None and "first_global_order" not in search_diagnostics:
                # Record the actual order before path-specific pruning, without
                # ranking every local boundary or decoding extra sources.
                search_diagnostics["first_global_order"] = [
                    pool[i].track_id for i in (a, *neighbours[a])]
        used_content = set()
        if enforce_identity:
            for i in visited:
                known_content[i] = identity(pool[i])
                used_content.add(known_content[i])
        old_count = sum(quota_is_old(i) for i in visited) if previous_quota else 0
        targets = [i for i in neighbours[a] if i not in visited and i not in unavailable_identity]
        if previous_quota:
            new_count = len(visited) - old_count
            # A balanced prefix should not consume all seven old slots before
            # it explores the required new music. If ahead of quota, retain the
            # usual ranking so older bridges may connect otherwise viable paths.
            behind = (new_count < 8 and
                      (new_count * length < 8 * len(visited) or length-len(visited) <= 8-new_count+1))
            def local_link_priority(b):
                known = ranked.get((a,b))
                if known is None:
                    return 1
                # Only rank previously inspected local candidates; unseen
                # pairs remain eligible. Respect the current cue-chain state,
                # and never promote a known failed render to feasible.
                possible = []
                for c in known[0][0]:
                    if previous and not _candidate_link_consistent(previous,c,pool[a],source_bpm):
                        continue
                    verdict = verified.get((a,b,c.key))
                    if verdict is False or verdict is audio_rejected:
                        continue
                    possible.append(verdict)
                return 0 if any(v is True for v in possible) else 1 if possible else 2

            targets.sort(key=lambda i: (
                known_novel_priority(i) if behind else 0,
                local_link_priority(i),
                scarce_new_degree.get(i, 10**6) if behind and mandatory_new else 0))
        untried = ((b, None) for b in targets)
        retries = deque()
        while True:
            _check_cancel(cancel_check)
            target = next(untried, None)
            if target is None:
                if not retries:
                    return
                target = retries.popleft()
            b, candidates = target
            if not direction_fits(pool[a], pool[b], mode):
                continue
            # Known duplicate/old identities can be rejected without decoding.
            # For unknown targets defer full-file/PCM identity until a concrete
            # candidate survives the structural gates below.
            if enforce_identity and (known_content.get(b) in used_content
                                     or quota_content.get(b) in used_content):
                continue
            if previous_quota and old_count >= 7 and quota_old.get(b) is True:
                continue
            membership_checked = False
            def identity_allows():
                nonlocal membership_checked
                if membership_checked:
                    return True
                try:
                    if enforce_identity:
                        known_content[b] = identity(pool[b])
                        if known_content[b] in used_content:
                            return False
                    if previous_quota and old_count >= 7 and quota_is_old(b):
                        return False
                except InterruptedError:
                    raise
                except (OSError, ValueError):
                    return False
                membership_checked = True
                return True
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
                # Unequal phrase lengths can hide the only covered short blend
                # behind the display cap. Keep the already scored alternatives.
                mixed_units = (render_audio and getattr(pool[a], "phrase_unit", None)
                               != getattr(pool[b], "phrase_unit", None))
                ranked[a,b] = _rank_fixed_boundaries(
                    (items[a],items[b]), tolerance, context, choices, cancel_check, 30,
                    **({"exhaustive": True} if identities or previous_quota or mixed_units else {}),
                    **({"render_reserve": True} if render_audio else {}),
                )
            if candidates is None:
                # Fruehere Einstiege lassen mehr Platz fuer den naechsten Ausstieg.
                def candidate_priority(c):
                    if render_audio:
                        return _audio_candidate_priority(c, pool[a], pool[b])
                    return (getattr(c, 't_in', float('inf')), -getattr(c, 'score', 0.))
                candidates = iter(sorted(ranked[a,b][0][0], key=candidate_priority))
            audio_rejections = 0
            for c in candidates:
                if b in covered_entries and any(
                    entry <= c.t_in and end <= _incoming_end(c, pool[b], pool[a].bpm)
                    for entry, end in covered_entries[b]
                ):
                    if search_diagnostics is not None:
                        search_diagnostics["covered_entries"] = search_diagnostics.get("covered_entries", 0) + 1
                    continue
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
                key = a,b,c.key
                if key not in verified:
                    recommendation = result([a,b],[c], include_dj_notes=False).recommendations[0]
                    plan = recommendation.plan
                    ok = plan is not None and recommendation.compatibility_score >= MIN_PASSEND_PERCENT
                    if ok and isinstance(plan, TransitionPlan):
                        ok = _source_end_b(plan, pool[a], pool[b]) is not None
                    # This is a path-dependent membership gate, not a
                    # global verdict for the pair. Do not cache a false pair
                    # outcome just because this particular prefix already
                    # contains its content or exhausted the old-title quota.
                    if ok and not identity_allows():
                        break
                    if ok and render_audio:
                        audible, evidence = _render_with_evidence(render_once, clip, plan, pool[a], pool[b])
                        if not audible:
                            verified[key] = audio_rejected
                        else:
                            verified[key] = True
                            verified_plans[key] = plan
                            verified_evidence[key] = evidence
                    else:
                        verified[key] = ok
                if verified[key] is audio_rejected:
                    audio_rejections += 1
                    if audio_rejections >= MAX_AUDIO_REJECTIONS_BEFORE_ROTATION:
                        # Andere Ziele prüfen, bevor dieses Paar erneut gerendert wird.
                        retries.append((b, candidates))
                        break
                    continue
                if verified[key]:
                    # Cached pair success from another prefix is not evidence
                    # that this prefix has a valid unique membership.
                    if not identity_allows():
                        break
                    audio_rejections = 0
                    yield b, c, next_cost, repeat, matches_next
                    if (len(visited) + 1 < length and key_state in scheduled_states
                            and verified_evidence.get(key, {}).get("source_proof_status") == "source_and_pcm_bound"
                            and _source_evidence_current(pool[a], pool[b], verified_evidence[key])):
                        covered_entries.setdefault(b, []).append(
                            (c.t_in, _incoming_end(c, pool[b], pool[a].bpm)))
                    # Während der Prüfung des Kindpfads ruhte dieser Iterator.
                    slice_start = time.monotonic()

    _check_cancel(cancel_check)
    with (suppress(_RotationBudgetReached), TemporaryDirectory(prefix="hpg-verified-") as directory,
          _render_session(render_audio, cancel_check) as render_clip):
        render_once = _skip_dead_deck_a_windows(render_clip)
        clip = Path(directory)/"transition.wav"
        from .playlist_results import OrderProgress
        display = OrderProgress(progress, cancel_check) if progress else None
        def seed_priority(i):
            base = (preference(i), rotation.get(pool[i].track_id, 0), abs(pool[i].bpm-126))
            if not previous_quota:
                return base
            direction = (pool[i].bpm if mode == "Warm-Up" else -pool[i].bpm if mode == "Cool-Down" else 0.)
            return (direction, known_novel_priority(i), scarce_new_degree.get(i, 10**6), *base)
        seeds = sorted(range(len(pool)), key=seed_priority)
        if start_track is not None:
            seeds = [i for i in seeds if pool[i] is start_track][:1]

        def seed_frame(seed):
            if search_diagnostics is not None:
                search_diagnostics.setdefault("started_seed_ids", []).append(pool[seed].track_id)
            visited = frozenset((seed,))
            initial_cost = (0, 0, 0)
            matches_last = bool(identities and len(last_order) == length and identities[seed] == last_order[0])
            candidates = options(seed, incoming_candidate, visited, initial_cost, False, matches_last, incoming_bpm)
            return (seed,), (), visited, initial_cost, matches_last, candidates

        rotations = 0
        def valid_seeds():
            for seed in seeds:
                if enforce_identity:
                    try:
                        identity(pool[seed])
                        if previous_quota:
                            quota_is_old(seed)
                    except InterruptedError:
                        raise
                    except (OSError, ValueError):
                        continue
                yield seed

        remaining_seeds = iter(valid_seeds())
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
                record_path(path)
                if display:
                    display.update(pool[i] for i in path)
                if len(path) == length:
                    final = result(path, edges)
                    _check_cancel(cancel_check)
                    if final.path_stats.planned != length-1 or not transitions_fit(final):
                        raise RuntimeError("Geprüfte Übergangskette konnte nicht publiziert werden.")
                    logging.getLogger(__name__).info(
                        "Verifizierte Kette: %d Titel, %d aussichtslose Einstiege verworfen, "
                        "%d Paare bewertet, %d Suchzweige zeitweise zurückgestellt",
                        length, rejected_dead_ends, len(ranked), rotations)
                    if enforce_identity:
                        validate_selected_membership(final.tracks, length, previous_quota, identity)
                    # The final chain is rebuilt with its complete context. Do
                    # not reuse a pair's audio verdict unless the exact plan
                    # which will be published is unchanged.
                    observations = []
                    if render_audio:
                        final_ok = True
                        for a, b, edge, rec in zip(path, path[1:], edges, final.recommendations):
                            key = a, b, edge.key
                            if (verified_plans.get(key) == rec.plan
                                    and _source_evidence_current(pool[a], pool[b], verified_evidence.get(key, {}))):
                                evidence = verified_evidence.get(key, {})
                            else:
                                audible, evidence = _render_with_evidence(render_once, clip, rec.plan, pool[a], pool[b])
                                if not audible:
                                    final_ok = False
                                    break
                            observations.append(evidence)
                        if not final_ok:
                            continue
                    if matches_last:
                        identical_complete = final, observations
                        continue
                    if previous_quota or not cost[0]:
                        # The hard membership requirement is primary. Do not
                        # discard a complete 14/14 audio-gated chain in order
                        # to prove a global optimum for the secondary pair-
                        # rotation preference.
                        if audio_diagnostics is not None:
                            audio_diagnostics.extend(observations)
                        _assert_current_observations(final, observations)
                        return final
                    best_complete = cost, final, observations
                    deadline = time.monotonic() + MAX_SEARCH_SECONDS
                    continue
                step = next(candidates, None)
                if step is None:
                    continue
                if step is deferred:
                    rotations += 1
                    # Ein alleinstehender Suchzweig braucht ein anderes Ziel zum Abgeben.
                    if previous_quota and rotations % 2 and len(pending) < 64:
                        next_seed = next(remaining_seeds, None)
                        if next_seed is not None:
                            pending.appendleft(seed_frame(next_seed))
                    elif not pending:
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
                    finish_bound_rotation("states")
                    if best_complete is not None or identical_complete is not None:
                        raise ValueError("Suchlimit erreicht, bevor weniger Wiederholungen ausgeschlossen werden konnten.")
                    raise ValueError(f"Uebergangssuche nach {MAX_SEARCH_STATES} Suchzustaenden begrenzt. "
                                     f"Laengste gepruefte Kette: {best}.")
                new_path = (*path, b)
                if len(new_path) > best:
                    best = len(new_path)
                    deadline = time.monotonic() + MAX_SEARCH_SECONDS
                pending.appendleft((new_path, (*edges, c), used, next_cost, matches_next,
                                    options(b, c, used, next_cost, repeat, matches_next, pool[path[-1]].bpm)))
    selected = best_complete[1:] if best_complete is not None else identical_complete
    if selected is not None:
        result, observations = selected
        _check_cancel(external_cancel)
        _assert_current_observations(result, observations)
        if display:
            display.cancel_check = external_cancel
            display.update(result.tracks)
        _check_cancel(external_cancel)
        if audio_diagnostics is not None:
            audio_diagnostics.extend(observations)
        return result
    quota = " mit mindestens 8 neuen Titeln" if previous_quota else ""
    raise ValueError(f"Keine vollständig geprüfte Kette mit {length} Titeln{quota} gefunden. Längste Kette: {best}.")
