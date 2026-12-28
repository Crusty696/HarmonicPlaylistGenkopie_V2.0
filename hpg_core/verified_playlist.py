"""Build a cue-consistent set, preferring the selected strategy's track order."""
from collections import Counter, deque
from concurrent.futures import ProcessPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import replace
from functools import lru_cache
from heapq import nlargest, nsmallest
from itertools import islice
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from uuid import uuid4
import logging
import os
import time
from types import SimpleNamespace

import numpy as np
import soundfile as sf

from .candidate_path import (
    _candidate_link_consistent, _check_cancel, _middle_window_fits,
)
from .config import MAX_TRANSITION_OVERLAP_SECONDS, SECURITY_MAX_PLAYLIST_SIZE
from .genres import genre_world
from .models import effective_bpm_diff, QUANTIZE_TOLERANCE_SEC, is_nonnegative_finite, is_valid_bpm
from .playlist import (
    _build_generation_result, _candidate_timing, _rank_fixed_boundaries, calculate_compatibility,
)
from .playlist_results import PlaylistGenerationResult, TrackOccurrence, TransitionPlan
from .playlist_selection import (
    _eligible_unique, check_new_songs, check_song_list, direction_fits, required_new,
    artist_issues, song_key, song_pool, track_artists, transition_history_key,
)
from .playlist_search import (
    NETWORK_TRACKS_PER_POSITION, SearchWinner, beam_orders, key_code, key_fault, key_issue, key_issues, key_stats,
    artist_limit, list_quality, minimum_run_faults,
    network_focus, network_options, replacements, strategy_fit, strategy_settings, target_cost,
)
from .theme import MIN_PASSEND_PERCENT
from .transition_renderer import (
    ReferenceDeckABeatSyncError, TransitionClipSpec, TransitionRejectedError, TransitionSourceError, deck_a_window_key,
)


MAX_SEARCH_STATES = 5000
MAX_SEARCH_SECONDS = 90.
MAX_TOTAL_SEARCH_SECONDS = 400.  # Bezugsgröße für 20 Titel, 600 Sekunden für 30.
MAX_AUDIO_REJECTIONS_BEFORE_ROTATION = 2


class _MissingAudioSource(TransitionSourceError):
    """Eine analysierte Quelldatei ist inzwischen nicht mehr verfügbar."""


class RejectedSelection(ValueError):
    """Die ausdrücklich gewählte Variante wurde bei unveränderten Quellen abgelehnt."""

    def __init__(self, message, sources):
        super().__init__(message)
        self.sources = sources


@contextmanager
def _render_session(enabled, cancel_check, *, workers=None):
    """Nur vorrechnen. Der Aufrufer übernimmt Ergebnisse in seiner eigenen Reihenfolge."""
    from .app_workers import TransitionRenderWorker, _render_clip_subprocess_wrapper
    from .parallel_analyzer import _lower_own_priority
    from .transition_renderer import _source_state
    capacity = max(1, (os.cpu_count() or 1) // 2) if workers is None else workers
    width = min(4, max(1, capacity)) if enabled else 1
    executor = ProcessPoolExecutor(max_workers=width, initializer=_lower_own_priority) if enabled else None
    pending = []
    next_timeout = float("inf")
    folder = None
    stats = Counter()

    def snapshot(spec):
        return _source_state(spec.track_a_path), _source_state(spec.track_b_path)

    def start(spec, destination, sources=None):
        future = executor.submit(_render_clip_subprocess_wrapper, (spec, destination, True))
        job = SimpleNamespace(spec=spec, destination=destination, sources=sources, future=future,
                              expires=time.monotonic() + 60., finished=None)
        future.add_done_callback(lambda _: setattr(job, "finished", time.monotonic()))
        stats["started"] += 1
        return job

    def check_timeout(job):
        if (job.finished if job.finished is not None else time.monotonic()) >= job.expires:
            raise TimeoutError("Zeitlimit beim Rendern des Übergangs erreicht")

    def poll():
        nonlocal next_timeout
        if not pending or (now := time.monotonic()) < next_timeout:
            return
        next_timeout = float("inf")
        for job in pending:
            if job.future.done():
                continue
            if job.expires <= now:
                # Nur wartende Vorausaufträge zurückziehen. Das Zeitlimit
                # prüft render() erst, wenn die Suche das Ergebnis anfordert.
                job.future.cancel()
            else:
                next_timeout = min(next_timeout, job.expires)

    def fill(current):
        nonlocal folder, next_timeout
        if width == 1:
            return
        room = width - 1 - sum(not j.future.done() for j in pending)
        if room <= 0:
            return
        for spec in islice(render.upcoming, width - 1):
            if spec == current.spec or any(j.spec == spec for j in pending):
                continue
            sources = snapshot(spec)
            if None in sources:
                continue  # Erst bei Anforderung über eine fehlende Quelle entscheiden.
            if folder is None:
                folder = TemporaryDirectory(prefix="ahead-", dir=Path(current.destination).parent)
            # Fertige, noch nicht angeforderte WAVs nur kurz aufbewahren.
            if len(pending) >= 2 * width:
                old = next(j for j in pending if j.future.done())
                pending.remove(old)
                destination = old.destination
            else:
                destination = str(Path(folder.name) / (uuid4().hex + ".wav"))
            pending.append(start(spec, destination, sources))
            next_timeout = min(next_timeout, pending[-1].expires)
            room -= 1
            if not room:
                break

    def render(spec, destination):
        for path in (spec.track_a_path, spec.track_b_path):
            if not Path(path).is_file():
                raise _MissingAudioSource(f"Audioquelle fehlt: {path}")
        poll()
        job = next((j for j in pending if j.spec == spec), None)
        if job is None:
            job = start(spec, destination)
        else:
            pending.remove(job)
            for path, old, current in zip((spec.track_a_path, spec.track_b_path), job.sources, snapshot(spec)):
                if old != current:
                    raise TransitionSourceError(f"Audioquelle seit Vorausprüfung geändert: {path}")
            stats["used"] += 1
        stats["requested"] += 1
        fill(job)
        while not job.future.done():
            _check_cancel(cancel_check)
            check_timeout(job)
            poll()
            if not render.on_wait or not render.on_wait():
                wait((job.future,), timeout=.1)
        check_timeout(job)
        response = job.future.result()
        if job.sources is not None:
            os.replace(job.destination, destination)
            if isinstance(response, dict):
                response = dict(response, path=destination)
        return response

    render.workers = width
    render.upcoming = iter(())
    render.on_wait = None
    render.poll = poll
    try:
        yield render
    finally:
        if executor is not None:
            processes = list((getattr(executor, "_processes", None) or {}).values())
            TransitionRenderWorker._terminate_executor(executor)
            for process in processes:
                process.join(timeout=1.)
            if folder is not None:
                folder.cleanup()
            logging.getLogger(__name__).debug(
                "Tonprozesse %d, %d Aufträge, %d Vorausprüfungen verwendet, %d nicht abgerufen.",
                width, stats["started"], stats["used"], stats["started"] - stats["requested"])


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
    dead_starts = set()

    def rejected(plan, first, second):
        # Die Startzeit ist nur der billige Vorfilter. Ausschlaggebend bleiben
        # die vollständige Referenzgeometrie und der aktuelle Dateizustand.
        if (first.filePath, plan.mix_out_a) not in dead_starts:
            return False
        spec = TransitionClipSpec.from_plan(plan, first, second)
        window = deck_a_window_key(spec)
        return window is not None and (window, _source_state(spec.track_a_path)) in dead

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
                dead_starts.add((spec.track_a_path, spec.mix_out_sec))
            raise

    render.rejected = rejected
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
    """Prefer higher scores, breaking ties by coverage and then earlier entry."""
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
    return -score, not covered, entry, overlap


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
    return MAX_TOTAL_SEARCH_SECONDS * length / 20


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
    faults, unknown = key_stats(result.tracks, context)
    return replace(offer_candidates(result, lists), key_violations=faults, unknown_keys=unknown), observations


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
        if action != "reorder" and artist_issues(proposal.tracks) - artist_issues(base.tracks):
            raise ValueError("Gleicher Künstler direkt hintereinander. Das bisherige Set bleibt erhalten.")
        if action != "reorder" and key_issues(proposal.tracks, context) - key_issues(base.tracks, context):
            raise ValueError("Der Vorschlag würde einen neuen Tonartfehler erzeugen.")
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
        faults, unknown = key_stats(proposal.tracks, context)
        if isinstance(proposal, PlaylistGenerationResult):
            return replace(proposal, key_violations=faults, unknown_keys=unknown)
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

        neighbours = track_artists(anchor) | track_artists(following)

        def bridge_fits(track):
            _check_cancel(cancel_check)
            if not neighbours.isdisjoint(track_artists(track)):
                return False
            if not direction_fits(anchor, track, base.mode) or not direction_fits(track, following, base.mode):
                return False
            # Auch ein neuer Dreierlauf, der erst beim zweiten Folgetitel endet, zählt.
            window = (*base.tracks[max(0, index-1):index+1], track, *base.tracks[index+1:index+3])
            return not any(id(track) in issue for issue in key_issues(window, context))

        bridges = sorted(filter(bridge_fits, extras), key=bridge_priority)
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
        raise ValueError("Keinen passenden zusätzlichen Track für beide Übergänge mit passender Tonart gefunden. "
                         "Gleicher Künstler direkt hintereinander ist nicht erlaubt.")

    preferred = tuple(item.track for item in (*prefix[-1:], *suffix))
    incoming = base.boundaries[index - 1].selected if index else None
    diagnostics = []
    revised = generate_verified_set(
        (*preferred, *extras), len(preferred), base.bpm_tolerance, context, choices, cancel_check,
        mode=base.mode, render_audio=verify_audio, preferred=preferred,
        start_track=prefix[-1].track, incoming_candidate=incoming, transition_history=transition_history,
        previous_songs=previous if action == "replace" else None,
        prefix_songs=songs[:index], prefix_tracks=base.tracks[:index], keep_all=action == "reorder",
        retained_artists=artist_issues(base.tracks[:index+1]) | artist_issues(preferred[1:]),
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
    if hasattr(candidate, "saved"):
        return candidate.saved
    return bool(dict(getattr(candidate, "flags", ())).get("gespeicherte_wahl"))


def _entry_window(candidate):
    """Alles, was vom Einstieg den nächsten Ausstieg begrenzt (neben dem Quelltempo)."""
    return (candidate.t_in if hasattr(candidate, 't_in') else candidate.key, getattr(candidate, 'overlap_sec', None),
            getattr(candidate, 'bpm_relation', None))


def pair_ceiling(pool, settings, tolerance, mode, best_score, excluded=(), cancel_check=None):
    """Höchste lokale Paarnote. Für große Bestände nur separat zur Messung verwenden."""
    codes = [key_code(track) for track in pool]
    artists = [track_artists(t) for t in pool]
    worlds = [genre_world(track) for track in pool]
    maximum = 0
    for a, first in enumerate(pool):
        if a in excluded:
            continue
        for b, second in enumerate(pool):
            _check_cancel(cancel_check)
            if (a == b or b in excluded or worlds[a] != worlds[b]
                    or not artists[a].isdisjoint(artists[b])
                    or key_fault("", codes[a], codes[b], settings)
                    or effective_bpm_diff(first.bpm, second.bpm)[0] > tolerance
                    or not direction_fits(first, second, mode)):
                continue
            maximum = max(maximum, best_score(a, b))
    return maximum


def _verification_order(loss, reuse, count, incumbent_loss, failures, *, contested=False):
    """Nach dem ersten Treffer den erwarteten Gewinn je offener Prüfung maximieren."""
    if incumbent_loss is None:
        penalty = 4 * (max(failures, default=0) // MAX_AUDIO_REJECTIONS_BEFORE_ROTATION)
        return loss + penalty - 12 * reuse / count, -reuse
    # Ein Randtausch darf den Gewinn nicht um den Faktor der Setlänge
    # aufwerten. Nach den ersten zwei Versuchen an derselben Stelle wächst
    # der Aufwand schneller, damit auch andere vollständige Folgen drankommen.
    # Nach mehreren gescheiterten Nachweisen zählt der tatsächliche Restaufwand.
    effort = max(1, count - reuse) + (0 if contested else 4) + sum(
        n + max(0, n - MAX_AUDIO_REJECTIONS_BEFORE_ROTATION)**2 for n in failures)
    return (loss - incumbent_loss) / effort, loss


def generate_verified_set(tracks, length, tolerance, context, choices, cancel_check, history=None, progress=None,
                          *, mode="Harmonic Flow", render_audio=True, preferred=(),
                          start_track=None, incoming_candidate=None, transition_history=None,
                          last_order=(), incoming_bpm=None, previous_songs=None, audio_diagnostics=None,
                          prefix_songs=(), keep_all=False, advanced_params=None, started=None, prefix_tracks=(),
                          retained_artists=frozenset()):
    """Sucht eine vollständig geprüfte Kette.

    ``previous_songs`` (song_key der letzten Liste, auch leer) kennzeichnet eine
    neue Liste: jeder Song nur einmal, mindestens die Hälfte neu. Bei Reparaturen
    zählt der feste Anfang mit. Länge 0 bedeutet wie im Worker „Alle“.
    Warm-Up und Cool-Down halten immer die Richtung.
    """
    _check_cancel(cancel_check)
    started = time.monotonic() if started is None else started
    settings = {**(advanced_params or {}), **context}
    if length == 0:
        previous_songs = None
    fixed = previous_songs is not None
    repairing = fixed and start_track is not None
    # Der zu reparierende Anschluss muss passen. Fehler weiter hinten dürfen
    # nur zwischen denselben, unverändert aufeinanderfolgenden Titeln bleiben.
    retained_issues = key_issues(preferred[1:], settings) if repairing else set()
    predecessor = prefix_tracks[-1] if prefix_tracks else None
    if start_track is not None:
        # An anchored repair may start from an existing set with repeated titles.
        pool = [track for track in tracks if is_valid_bpm(getattr(track, "bpm", None))]
    elif previous_songs is not None:
        pool = song_pool(tracks, anchored=length > 1)
    else:
        pool = _eligible_unique(tracks)
    if length == 0:
        length = len(pool)
        if not pool:
            return _build_generation_result(
                run_id=uuid4().hex, mode=mode, occurrences=(), input_tracks=len(tracks),
                invalid_bpm_excluded=len(tracks), bpm_tolerance=tolerance, context=context,
                choice_snapshot=choices, cancel_check=cancel_check)
    if len(pool) < length:
        raise ValueError(f"{len(pool)} analysierte Titel für {length} Plätze verfügbar.")
    rank_context = dict(context)
    for key in ("harmonic_strictness", "allow_experimental"):
        if key in settings:
            rank_context.setdefault(key, settings[key])
    settings = strategy_settings(pool, mode, settings)
    codes = [key_code(t) for t in pool]
    artists = [track_artists(t) for t in pool]
    preceding = track_artists(predecessor)
    if repairing and (id(predecessor), id(start_track)) in retained_artists:
        preceding = frozenset()  # Der feste Anschluss vor der Reparatur bleibt unverändert.
    typical_duration = sum(max(1., t.duration) for t in pool) / max(1, len(pool))
    worlds = [genre_world(t) for t in pool]
    known = [bool(previous_songs) and song_key(track) in previous_songs for track in pool]
    max_known = length
    if previous_songs:
        total = length + len(prefix_songs)
        retained = sum(song in previous_songs for song in prefix_songs)
        max_known = total - required_new(total) - retained
        check_new_songs(total, len(prefix_songs) - retained + min(length, known.count(False)))
    if fixed:
        start_names = track_artists(start_track)
        if not preceding.isdisjoint(start_names):
            raise ValueError("Gleicher Künstler bei den 2 Titeln am festen Anschluss.")
        # Auch ein gemeinsamer Auftritt kann sämtliche Anschlüsse sperren,
        # obwohl kein einzelner Name im Bestand überwiegt.
        before = start_names if repairing else preceding
        needed = length - int(repairing)
        usable = [names for i, names in enumerate(artists)
                  if pool[i] is not start_track and (max_known or not known[i])]
        if needed and before and not any(before.isdisjoint(names) for names in usable):
            raise ValueError(f"0 von {len(usable)} Titeln passen zum festen Vorgänger. "
                             "Gleicher Künstler direkt hintereinander ist nicht erlaubt.")
        limit, count = artist_limit(usable, before)
        if needed > limit and not retained_artists:
            raise ValueError(f"Keine Liste mit {length} Titeln möglich. Ein Künstler kommt in "
                             f"{count} von {len(usable)} verfügbaren Titeln vor. "
                             f"Ohne direkte Wiederholung sind höchstens {limit} davon möglich.")
    if fixed and not repairing and minimum_run_faults(codes, length):
        raise ValueError(f"Keine Liste mit {length} Titeln möglich. Höchstens zwei gleiche "
                         "Tonarten hintereinander sind erlaubt.")
    run_id = uuid4().hex
    items = [TrackOccurrence(run_id=run_id, ordinal=i, track=t) for i, t in enumerate(pool)]
    evaluated = set()
    staged = fixed and not repairing and render_audio and length > 1
    timed_peak = mode == "Peak-Time" or (
        mode == "Context Flow" and settings.get("energy_direction", "Auto") in ("Auto", "auto")
        and settings.get("target_energy") is None)
    graph = [{} for _ in pool] if staged else None
    render_time = 0.
    render_count = 0
    proof_time = 0.
    network_started = None
    verification_seconds = 0.
    exhausted_pairs = set()
    verified = {}
    proofs = {}
    rejected_exits, rejected_entries = Counter(), Counter()
    latest_exit = {}
    rotation = (history or {}).get("last_exported", {})
    last_set = set((history or {}).get("last_set", ())) if fixed else set()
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
    winner = None
    compared = set()
    earlier_drafts = set()
    pending_drafts = []
    end_reason = "Suchraum ausgeschöpft"
    states_entered = 0
    budget = search_time_limit(length)
    deadline = started + budget
    # Kurze Reserve für Nachweisprüfung und das Beenden des Renderprozesses.
    deadline -= min(.5, .001 * budget)
    external_cancel = cancel_check
    poll_renders = None
    phase = "suchen"

    class SearchLimit(Exception):
        """Zeit abgelaufen. Nur ein bereits bestätigtes Ergebnis darf bleiben."""

    def limit_reached(message):
        nonlocal end_reason
        if winner is not None:
            end_reason = message
            raise SearchLimit
        raise ValueError(message)

    def search_cancelled():
        if external_cancel is not None and external_cancel():
            return True
        if poll_renders is not None and phase != "veröffentlichen":
            poll_renders()
        if phase != "veröffentlichen" and time.monotonic() >= deadline:
            limit_reached(f"Gesamtzeitlimit der Übergangssuche erreicht. {best}/{length} Titel"
                          + (". Die Tonartregeln wurden nicht gelockert" if fixed and winner is None else ""))
        return False

    cancel_check = search_cancelled

    def state(last, previous, visited, previous_repeat, matches_last, source):
        entry = (*_entry_window(previous), pool[source].bpm)
        return last, entry, frozenset(visited), previous_repeat, matches_last, codes[source]

    def update_options(a, b, candidates):
        remaining = [c for c in candidates if verified.get((a, b, c.key), True) is True]
        if remaining and artists[a].isdisjoint(artists[b]):
            graph[a][b] = network_options(remaining, pool[a], pool[b])
        else:
            graph[a].pop(b, None)

    @lru_cache(maxsize=2048)
    def ranking(a, b):
        mixed_units = render_audio and pool[a].phrase_unit != pool[b].phrase_unit
        pairs = _rank_fixed_boundaries(
            (items[a], items[b]), tolerance, rank_context, choices, cancel_check, 30,
            **({"exhaustive": True} if identities or mixed_units else {}),
            **({"render_reserve": True} if render_audio else {}),
        )
        evaluated.add((a, b))
        if graph is not None and pairs[0][0] and hasattr(pairs[0][0][0], "score"):
            update_options(a, b, pairs[0][0])
        return pairs

    def rank(a, b):
        return ranking(a, b)[0][0]

    def result(path, edges, *, include_dj_notes=True):
        sequence = tuple(TrackOccurrence(run_id=run_id, ordinal=i, track=pool[k]) for i, k in enumerate(path))
        return _build_generation_result(
            run_id=run_id, mode=mode, occurrences=sequence,
            input_tracks=len(sequence), invalid_bpm_excluded=0, bpm_tolerance=tolerance,
            context=context, choice_snapshot=choices, cancel_check=cancel_check,
            include_dj_notes=include_dj_notes,
            ranked_boundaries=(tuple((c,) for c in edges),
                               tuple(ranking(a, b)[1][0] for a,b in zip(path,path[1:])),
                               sum(ranking(a, b)[2] for a,b in zip(path,path[1:]))),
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

    def render_plan(plan, a, b):
        nonlocal render_time, render_count
        before = time.monotonic()
        try:
            return _render_with_evidence(render_once, clip, plan, pool[a], pool[b])
        finally:
            render_time += time.monotonic() - before
            render_count += 1

    def local_plan(a, b, c):
        rec = result([a, b], [c], include_dj_notes=False).recommendations[0]
        plan = rec.plan
        if plan is None or not rec.compatibility_score >= MIN_PASSEND_PERCENT:
            return None
        if isinstance(plan, TransitionPlan) and (
                _source_end_b(plan, pool[a], pool[b]) is None
                or staged and render_once.rejected(plan, pool[a], pool[b])):
            return None
        return plan

    def check(a, b, c):
        """Prüft einen Übergang einmal: True, False oder audio_rejected."""
        nonlocal proof_time
        key = a,b,c.key
        if key not in verified:
            plan = local_plan(a, b, c)
            ok = plan is not None
            if ok and render_audio:
                before = render_time
                try:
                    audible, evidence = render_plan(plan, a, b)
                except TransitionSourceError as error:
                    if phase == "verbessern":
                        raise TransitionSourceError(_source_message(error, pool[a], pool[b])) from error
                    source_failure(a, b, error)
                if audible:
                    proof_time += render_time - before
                    proofs[key] = plan, evidence
                    logging.getLogger(__name__).debug("Ton bestätigt, Paar %d->%d, Mixpunkt %s", a, b, c.key)
                else:
                    reason = str(evidence.get("rejection", ""))
                    if reason.endswith("(Deck A)"):
                        rejected_exits[a] += 1
                    elif reason.endswith("(Deck B)"):
                        rejected_entries[b] += 1
                    logging.getLogger(__name__).debug(
                        "Ton abgelehnt nach %.3f s, Paar %d->%d, Mixpunkt %s, Grund %s",
                        time.monotonic() - started, a, b, c.key,
                        evidence.get("rejection", "kein gültiges hörbares Signal"))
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
                        audible, evidence = render_plan(rec.plan, a, b)
                        if not audible:
                            verified[a, b, edge.key] = audio_rejected
                            return None
                except TransitionSourceError as error:
                    source_failure(a, b, error)
                observations.append(evidence)
        offered = [[c for c in rank(a, b) if verified.get((a, b, c.key), True) is True]
                   for a, b in zip(path, path[1:])]
        return offer_candidates(final, offered), observations

    def best_edges(path, found, allowed, lookup=rank):
        """Beste durchgehende Kette aus erlaubten Übergängen für eine feste Reihenfolge.

        Zuerst zählt die Zahl der gespeicherten Wahlen. Danach zählt die
        Qualität und bei Gleichstand die Nähe zur gefundenen Kette.
        """
        chains = {None: ((0, 0, 0), (), incoming_candidate)}
        for i, pair in enumerate(zip(path, path[1:])):
            source_bpm = pool[path[i-1]].bpm if i else incoming_bpm
            previous, chains, before = tuple(chains.values()), {}, {}
            _check_cancel(cancel_check)
            for c in lookup(*pair):
                if not allowed(i, c):
                    continue
                leave = c.t_out if hasattr(c, 't_out') else c.key
                if leave not in before:
                    before[leave] = max((chain for chain in previous if chain[2] is None or
                                         _candidate_link_consistent(chain[2], c, pool[pair[0]], source_bpm)),
                                        key=lambda chain: chain[0], default=None)
                if before[leave] is None:
                    continue
                merit, edges, _ = before[leave]
                # Ganze Zahlen, damit gleich gute Ketten wirklich gleich zählen.
                points, kept = round(getattr(c, 'score', 0.) * 1_000_000), bool(found) and c.key == found[i].key
                own = _is_saved_choice(c), points, kept
                merit = tuple(a + b for a, b in zip(merit, own))
                window = _entry_window(c)
                if window not in chains or merit > chains[window][0]:
                    chains[window] = merit, (*edges, c), c
            if not chains:
                return ()
        return max(chains.values(), key=lambda chain: chain[0])[1]

    def improve(path, edges):
        """Optimiert auch ohne Historie alle Mixpunkte gemeinsam, gespeicherte Wahlen zuerst."""
        nonlocal phase
        pairs = tuple(zip(path, path[1:]))

        def checked(i, c):
            return verified.get((*pairs[i], c.key)) is True

        def possible(i, c):
            return verified.get((*pairs[i], c.key), True) is True

        phase = "verbessern" if edges else "suchen"
        rejected = 0
        try:
            while True:
                wanted = best_edges(path, edges, possible)
                if not wanted:
                    return edges
                for i, c in enumerate(wanted):
                    if not checked(i, c) and check(*pairs[i], c) is not True:
                        rejected += 1
                        if not edges and rejected >= MAX_AUDIO_REJECTIONS_BEFORE_ROTATION:
                            # Diese Variante später in der vollständigen Suche erneut versuchen.
                            return ()
                        break
                else:
                    return wanted
        except (InterruptedError, SearchLimit, RetrySearch):
            raise
        except (RuntimeError, OSError) as error:
            if not edges:
                raise
            logging.getLogger(__name__).warning("Geprüfte Kette beibehalten: %s", error)
            return best_edges(path, edges, checked) or edges
        finally:
            phase = "suchen"

    def consider(path, edges, cost, matches_last):
        """Ein bestätigter Zwischenstand bleibt auch bei einem späteren Zeitlimit verfügbar."""
        if path in compared:
            return
        # Jede geprüfte Kette vor der optionalen Mixpunktoptimierung vergleichen.
        # Eine höhere Notensumme kann das Minimum oder den Verlauf verschlechtern.
        baseline = confirm(path, edges) if edges else None
        if baseline is not None:
            remember(path, cost, matches_last, baseline)
        better = improve(path, edges)
        if length > 1 and not better:
            return
        if baseline is None or better != edges:
            confirmed = confirm(path, better)
            if confirmed is None and edges and better != edges:
                confirmed = confirm(path, edges)
            if confirmed is not None:
                remember(path, cost, matches_last, confirmed)

    def comparison(path, cost, matches_last, saved, fit, quality):
        same_members = bool(last_set and last_set == {pool[i].track_id for i in path})
        # Bei gleicher Rotation und gleichen Wahlen hat ein erreichter
        # Strategieverlauf Vorrang. Ohne Treffer bleibt der beste Entwurf verfügbar.
        return cost[0], matches_last or same_members, *cost[1:], (-saved, not fit.met, -quality)

    def remember(path, cost, matches_last, confirmed):
        nonlocal winner, best
        final, observations = confirmed
        if render_audio:
            _assert_observation_count(final, observations)
        if fixed and artist_issues(final.tracks, predecessor) - retained_artists:
            raise ValueError("Gleicher Künstler direkt hintereinander in der fertigen Liste.")
        if repairing:
            if key_issues(final.tracks, settings, predecessor) - retained_issues:
                raise ValueError("Keine passende Fortsetzung ohne neue Tonartfehler gefunden.")
        elif fixed:
            check_song_list(final.tracks, length, previous_songs)
            if key_stats(final.tracks, settings)[0]:
                raise RuntimeError("Die fertige Liste verletzt die Tonartregeln.")
        scores = tuple(rec.compatibility_score for rec in final.recommendations)
        fit = strategy_fit(final.tracks, mode, settings, [r.plan for r in final.recommendations], scores)
        # Tonartfehler und Wiederholungen minimieren, dann ganze Listen vergleichen.
        saved = final.path_stats.saved_honored if choices else 0
        quality = list_quality(scores, fit)
        merit = comparison(path, cost, matches_last, saved, fit, quality)
        compared.add(path)
        if winner is None or merit < winner.merit:
            best = length
            winner = SearchWinner(merit, path, final, observations, scores, fit)
            logging.getLogger(__name__).debug(
                "Listenvergleich nach %.3f s, %d Listen, %d Paare, Wert %.4f, Mittel %.2f, Minimum %d, "
                "ab 85: %d, Verlauf %s, %s",
                time.monotonic() - started, len(compared), len(evaluated), quality,
                sum(scores) / max(1, len(scores)), min(scores, default=0), sum(s >= 85 for s in scores),
                "getroffen" if fit.met else "verfehlt", fit.reason)
            if display:
                display.update(final.tracks)

    def publish():
        nonlocal phase
        phase = "veröffentlichen"
        path, final = winner.path, winner.result
        observations, fit = winner.observations, winner.fit
        _check_cancel(cancel_check)
        if render_audio:
            for a, b, evidence in zip(path[:-1], path[1:], observations, strict=True):
                try:
                    _source_evidence_current(pool[a], pool[b], evidence)
                except TransitionSourceError as error:
                    source_failure(a, b, error)
        if display:
            display.update(final.tracks)
        faults, unknown = key_stats(final.tracks, settings)
        elapsed = time.monotonic() - started
        if network_started is not None:
            rejected = [(a, b) for (a, b, _), verdict in verified.items() if verdict is audio_rejected]
            initial_seconds = network_started - started
            logging.getLogger(__name__).debug(
                "Vorlauf %.3f s, Netz und Entwürfe %.3f s, Tonprüfung im Netz %.3f s. "
                "Renderer gesamt %.3f s in %d Aufrufen, %d abgelehnte Mixpunkte bei %d Paaren, "
                "%d Paare nach Ausschöpfen gesperrt.",
                initial_seconds, elapsed - initial_seconds - verification_seconds, verification_seconds,
                render_time, render_count, len(rejected), len(set(rejected)), len(exhausted_pairs))
        list_count = len(compared | earlier_drafts) if earlier_drafts else len(compared)
        logging.getLogger(__name__).info(
            "%d ganze Listen verglichen, %d Paare bewertet, %.2f Sekunden, Ende: %s. "
            "%d Tonartverstöße, %d Titel ohne Tonart. %s",
            list_count, len(evaluated), elapsed, end_reason, faults, unknown, fit.reason)
        if audio_diagnostics is not None:
            audio_diagnostics.extend(observations)
        if isinstance(final, PlaylistGenerationResult):
            final = replace(final, lists_compared=list_count, pairs_evaluated=len(evaluated),
                            search_seconds=elapsed, search_end_reason=end_reason,
                            key_violations=faults, unknown_keys=unknown,
                            strategy_met=fit.met, strategy_reason=fit.reason)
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

    def branch_cost(cost, a, b, previous_repeat, fault):
        uses = use_count(a, b)
        return (cost[0] + fault, cost[1] + bool(uses),
                cost[2] + bool(previous_repeat and uses), cost[3] + uses)

    def dominated(cost):
        if winner is None:
            return False
        # Eine noch unvollständige Folge kann vom letzten Set abweichen.
        optimistic = (cost[0], False, *cost[1:])
        return optimistic > winner.merit[:-1] or (not fixed and optimistic == winner.merit[:-1])

    def options(path, previous, visited, cost, previous_repeat, matches_last):
        a = path[-1]
        source_bpm = pool[path[-2]].bpm if len(path) > 1 else incoming_bpm
        before = codes[path[-2]] if len(path) > 1 else (key_code(prefix_tracks[-1]) if prefix_tracks else "")
        slice_start = time.monotonic()
        known_full = sum(known[i] for i in visited) >= max_known
        cutoff = earliest_viable_group(visited, length - len(visited))

        def fault(i):
            same = not artists[a].isdisjoint(artists[i])
            if repairing:
                if same and (id(pool[a]), id(pool[i])) not in retained_artists:
                    return True
                prev_track = pool[path[-2]] if len(path) > 1 else predecessor
                issue = key_issue(prev_track, pool[a], pool[i], settings)
                return issue is not None and issue not in retained_issues
            return same + key_fault(before, codes[a], codes[i], settings)

        def ordered():
            eligible = []
            for i, track in enumerate(pool):
                _check_cancel(cancel_check)
                if (i in visited or (known_full and known[i]) or tempo_group.get(i, 0) < cutoff
                        or i in excluded_sources or (a, i) in excluded_pairs
                        or not direction_fits(pool[a], track, mode)
                        or effective_bpm_diff(pool[a].bpm, track.bpm)[0] > tolerance
                        or (fixed and (worlds[a] != worlds[i] or fault(i)))):
                    continue
                eligible.append(i)
            # Die Tonart ist eine Zulässigkeitsprüfung. Kein Bonus für identische Codes.
            wish = target_cost(path, pool, mode, settings, length,
                               sum(max(1., pool[i].duration) for i in path), typical_duration)
            eligible.sort(key=lambda i: (fault(i), use_count(a, i), wish(pool[i]) if fixed else 0,
                                         preference(i), known[i], rotation.get(pool[i].track_id, 0)))
            if not fixed or len(pool) < 30:
                yield from eligible
                return
            # Lokale Fenster aus verschiedenen Teilen des zulässigen Bestands vergleichen.
            # Die weiteren Gruppen bleiben beim Rücksprung erreichbar.
            width = 8
            stride = max(1, (len(eligible) + width - 1) // width)
            for offset in range(stride):
                group = eligible[offset::stride]
                def merit(i):
                    _check_cancel(cancel_check)
                    options = rank(a, i)
                    score = max((getattr(c, "score", 0.) for c in options), default=0.)
                    return use_count(a, i), -score + .003 * wish(pool[i]), preference(i)
                yield from sorted(group, key=merit)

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
            repeat = use_count(a, b) > 0
            matches_next = matches_last and identities[b] == last_order[len(visited)]
            next_cost = branch_cost(cost, a, b, previous_repeat, fault(b))
            if dominated(next_cost):
                continue
            if time.monotonic() - slice_start >= min(MAX_SEARCH_SECONDS / 2, budget * .8):
                yield deferred
                slice_start = time.monotonic()
            if candidates is None:
                candidates = iter(sorted(rank(a, b), key=lambda c: (
                    _audio_candidate_priority(c, pool[a], pool[b]) if render_audio else
                    (-getattr(c, 'score', 0.), getattr(c, 't_in', float('inf'))))))
            audio_rejections = 0
            for c in candidates:
                if not fixed:
                    key_state = state(b, c, visited | {b}, repeat, matches_next, a)
                    if scheduled_states.get(key_state, (float("inf"),)) <= next_cost:
                        continue
                if previous and not _candidate_link_consistent(previous,c,pool[a],source_bpm):
                    continue
                if len(visited) + 1 < length and hasattr(c, 't_in'):
                    if b not in latest_exit:
                        latest_exit[b] = _latest_usable_exit(pool[b], cancel_check)
                    if not _candidate_link_consistent(c, SimpleNamespace(t_out=latest_exit[b]), pool[b], pool[a].bpm):
                        continue
                if time.monotonic() - slice_start >= MAX_SEARCH_SECONDS / 2:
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

    def try_variant(path):
        if path in compared or excluded_sources.intersection(path) or not preceding.isdisjoint(artists[path[0]]):
            return
        cost = (0, 0, 0, 0)
        repeated = False
        for a, b in zip(path, path[1:]):
            if (a, b) in excluded_pairs or worlds[a] != worlds[b] or not artists[a].isdisjoint(artists[b]):
                return
            cost = branch_cost(cost, a, b, repeated, 0)
            repeated = use_count(a, b) > 0
            if dominated(cost) or not rank(a, b):
                return
        identical = bool(identities and tuple(identities[i] for i in path) == last_order)
        consider(path, (), cost, identical)

    def best_score(a, b):
        return max((round(c.score * 100) if hasattr(c, "score") else
                    result([a, b], [c], include_dj_notes=False).recommendations[0].compatibility_score
                    for c in rank(a, b)), default=0)

    def network_search(seeds):
        """Erste Entwürfe früh prüfen, danach das vorhandene Netz erweitern."""
        nonlocal end_reason, network_started, verification_seconds
        if network_started is None:
            network_started = time.monotonic()
        early = winner is None
        center = median(t.energy for t in pool) if mode == "Energy Wave" else None

        def cancel():
            _check_cancel(cancel_check)

        sources = [i for i in range(len(pool)) if i not in excluded_sources and (max_known or not known[i])]
        focus = network_focus(pool, sources, worlds, length)
        inside = [i for i in sources if i in focus]
        outside = [i for i in sources if i not in focus]

        def groups(indices):
            grouped = {}
            for i in indices:
                grouped.setdefault((worlds[i], codes[i], pool[i].bpm), []).append(i)
            return grouped

        inner_targets, outer_targets = groups(inside), groups(outside)
        all_targets = groups(sources) if outside else inner_targets

        def successors(a, targets):
            candidates = []
            for index, ((world, code, bpm), group) in enumerate(targets.items()):
                if not index % 256:
                    cancel()
                # Diese drei Prüfungen sind für die gesamte Gruppe identisch.
                if worlds[a] != world or key_fault("", codes[a], code, settings):
                    continue
                diff = effective_bpm_diff(pool[a].bpm, bpm)[0]
                if not diff <= tolerance:
                    continue
                for b in group:
                    track = pool[b]
                    if (a == b or (a, b) in excluded_pairs or (a, b) in evaluated
                            or not artists[a].isdisjoint(artists[b])
                            or known[a] + known[b] > max_known or not direction_fits(pool[a], track, mode)):
                        continue
                    # Bei gleichem Tempo zuerst ähnliche Energie, Gleichstände
                    # pro Ausgangstitel deterministisch über den Bestand streuen.
                    spread = ((a + 1) * 1103515245 + (b + 1) * 2654435761) % 2147483647
                    if center is None:
                        priority = diff, abs(pool[a].energy - track.energy)
                    else:
                        # Gegenüberliegende Seiten zuerst erschließen. Über die
                        # wirkliche Mitte entscheidet weiterhin der erste Titel.
                        x, y = pool[a].energy - center, track.energy - center
                        priority = (y >= 0 if x > 0 else y <= 0), diff, abs(x + y)
                    candidates.append((use_count(a, b), a in focus and b not in focus,
                                       priority, spread, preference(b), b))
            return [b for *_, b in sorted(candidates)]

        def row(a):
            # Bei belegten Übergängen muss die Wiederholungsregel vor der
            # Gruppierung zählen. Sonst die übrigen Ziele erst bei Bedarf lesen.
            if a in focus and outside and not identities:
                yield from successors(a, inner_targets)
                yield from successors(a, outer_targets)
            else:
                yield from successors(a, all_targets)

        def render_estimate(reserve=1.1):
            return max(.001, reserve * render_time / render_count) if render_count else 1.5

        def growth_limit():
            # Ein kompletter Durchgang bleibt auch dann reserviert, wenn der
            # erste Nachweis länger dauerte. Langsame Rechner erhöhen die Reserve.
            return deadline - max(1.5, render_estimate()) * (length - 1)

        class StartVerification(Exception):
            """Die bisher gefundenen Reihenfolgen jetzt mit Ton prüfen."""

        def check_draft_time():
            cancel()
            if time.monotonic() >= draft_limit:
                raise StartVerification

        short_time = "Restzeit für einen weiteren Übergang zu knapp"
        # Vier Paare im dichten Teil, dann ein weiterer Ausgangstitel.
        # Beide Warteschlangen bleiben über alle Ausbaurunden erhalten.
        dense = deque((a, row(a)) for a in inside)
        other = deque((a, row(a)) for a in outside)
        # Ein Teil der Restzeit bleibt für vollständige Renderprüfungen und Ersatzketten.
        start = time.monotonic()
        build_until = start + (deadline - start) * (.18 if early else .48)
        blocked = excluded_pairs | exhausted_pairs
        if excluded_sources:
            blocked.update((a, b) for a, edges in enumerate(graph) for b in edges
                           if a in excluded_sources or b in excluded_sources)
        def replacement_pairs(anchor):
            """Offene Anschlüsse zuerst dort schließen, wo ein Tausch das Minimum hebt."""
            path = anchor.path
            for trial in replacements(path, anchor.scores, pool, codes, settings, mode,
                                      tolerance, known, max_known, cancel, artists=artists, predecessor=preceding):
                pos = next(i for i, (a, b) in enumerate(zip(path, trial)) if a != b)
                if trial[pos] in excluded_sources:
                    continue
                part = trial[max(0, pos-1):pos+2]
                links = tuple(zip(part, part[1:]))
                if any(worlds[a] != worlds[b] or (a, b) in blocked or
                       ((a, b) in evaluated and b not in graph[a]) for a, b in links):
                    continue
                for a, b in links:
                    if (a, b) not in evaluated:
                        yield a, b
                    if b not in graph[a]:
                        break

        targets = iter(())
        turn = 0
        general = 0

        def grow_one():
            """Ein Paar pro freiem Zeitschritt. Der übrige Bestand behält seine Reihenfolge."""
            nonlocal turn, general
            while dense or other:
                cancel()
                turn += 1
                if winner is not None and turn % 3 == 1:
                    pair = next(targets, None)
                    if pair is not None:
                        rank(*pair)
                        return True
                general += 1
                queue = other if other and (not dense or general % 5 == 0) else dense
                a, choices = queue.popleft()
                b = next(choices, None)
                if b is not None:
                    queue.append((a, choices))
                    if (a, b) not in evaluated:
                        rank(a, b)
                        return True
            return False

        def grow(until):
            # Den Rest vor der Tonreserve zwischen Paarbewertung und Listenbau teilen.
            now = time.monotonic()
            until = min(until, now + .9 * (growth_limit() - now))
            while (dense or other) and time.monotonic() < until:
                grow_one()

        def estimate(path, offers, *, repair=False, proposed_edges=()):
            if repair:
                cancel()
            else:
                check_draft_time()
            if not preceding.isdisjoint(artists[path[0]]) or (path in compared and not proposed_edges):
                return
            cost, repeat = (0, 0, 0, 0), False
            plans = []
            edges = []
            for j, (a, b) in enumerate(zip(path, path[1:])):
                options = graph[a].get(b)
                if not options or (a, b) in blocked:
                    return
                if j and key_fault(codes[path[j-1]], codes[a], codes[b], settings):
                    return
                cost = branch_cost(cost, a, b, repeat, 0)
                repeat = use_count(a, b) > 0
                edges.append(options[0])
            if any(not _candidate_link_consistent(prev, cur, pool[path[i]], pool[path[i-1]].bpm)
                   for i, (prev, cur) in enumerate(zip(edges, edges[1:]), 1)):
                edges = best_edges(path, (), lambda i, c: True, lookup=lambda a, b: graph[a][b])
                if not edges:
                    return
            if proposed_edges:
                edges = proposed_edges
            saved = sum(_is_saved_choice(edge) for edge in edges)
            scores = [round(edge.score * 100) for edge in edges]
            if mode in ("Peak-Time", "Context Flow"):
                plans = [SimpleNamespace(mix_out_a=e.t_out, mix_in_b=e.t_in, overlap=e.overlap_sec)
                         for e in edges]
            tracks = [pool[i] for i in path]
            fit = strategy_fit(tracks, mode, settings, plans, scores)
            matches = bool(identities and tuple(identities[i] for i in path) == last_order)
            merit = comparison(path, cost, matches, saved, fit, list_quality(scores, fit))
            compared.add(path)
            if winner is None or merit < winner.merit:
                offers.append((merit, path, cost, matches))
            return merit

        def substitute(path, positions, offers, *, repair=False):
            """Beide Nachbarn einer Fehlstelle prüfen. Unveränderte Paare behalten ihre Nachweise."""
            old = sum(known[i] for i in path)
            for pos in positions:
                alternatives = graph[path[pos-1]] if pos else seeds
                for b in alternatives:
                    if pos+1 < length and path[pos+1] not in graph[b]:
                        continue
                    if b not in path and old - known[path[pos]] + known[b] <= max_known:
                        estimate((*path[:pos], b, *path[pos+1:]), offers, repair=repair)

        def reconnect(path, failure, offers, *, improving=False):
            """Zwei benachbarte Titel um die Fehlstelle aus dem Netz neu verbinden."""
            old = sum(known[i] for i in path)

            def alternatives(pos):
                retained = old - known[path[pos]] - known[path[pos+1]]
                for left in graph[path[pos-1]] if pos else seeds:
                    cancel()
                    if left in path:
                        continue
                    for right in graph[left]:
                        if right in path or retained + known[left] + known[right] > max_known:
                            continue
                        if pos+2 < length and path[pos+2] not in graph[right]:
                            continue
                        trial = (*path[:pos], left, right, *path[pos+2:])
                        if trial not in compared:
                            yield trial

            for pos in range(max(0, failure-1), min(length-1, failure+2)):
                trials = alternatives(pos)
                if improving:
                    # Je Position nur die stärksten lokalen Anschlüsse komplett
                    # durchrechnen. Vor der ersten Sicherung alle ausprobieren.
                    def strength(trial):
                        segment = trial[max(0, pos-1):pos+3]
                        scores = [graph[a][b][0].score for a, b in zip(segment, segment[1:])]
                        return min(scores), sum(scores)
                    trials = nlargest(length, trials, key=strength)
                for trial in trials:
                    estimate(trial, offers, repair=True)

        def restore_peak(path, edges, allowed, failures):
            """Bei geändertem Timing zuerst die betroffene Blende auf der Set-Uhr ersetzen."""
            tracks = [pool[i] for i in path]
            plans = [SimpleNamespace(mix_out_a=e.t_out, mix_in_b=e.t_in, overlap=e.overlap_sec)
                     for e in edges]
            if strategy_fit(tracks, mode, settings, plans).met:
                return edges
            # Auch ein anderer Einstieg kann die Gesamtspielzeit passend verschieben.
            pairs = tuple(zip(path, path[1:]))
            for i in sorted(range(len(pairs)), key=lambda i: -failures[pairs[i]]):
                a, b = pairs[i]
                old_plan = plans[i]
                for c in rank(a, b):
                    cancel()
                    if (c.key == edges[i].key or not allowed(i, c)
                            or (_is_saved_choice(edges[i]) and not _is_saved_choice(c))):
                        continue
                    if i and not _candidate_link_consistent(edges[i-1], c, pool[a], pool[path[i-1]].bpm):
                        continue
                    if i+1 < len(edges) and not _candidate_link_consistent(c, edges[i+1], pool[b], pool[a].bpm):
                        continue
                    plans[i] = SimpleNamespace(mix_out_a=c.t_out, mix_in_b=c.t_in, overlap=c.overlap_sec)
                    if strategy_fit(tracks, mode, settings, plans).met:
                        return (*edges[:i], c, *edges[i+1:])
                plans[i] = old_plan
            return edges

        def verify_best(offers, *, until=None):
            before = winner.merit if winner else None
            anchor = None
            positive = {(a, b) for (a, b, _), ok in verified.items() if ok is True}
            failures = Counter((a, b) for (a, b, _), ok in verified.items() if ok is not True)
            attempted, confirmed_paths, repaired = set(), set(), set()
            stats = Counter()
            logger = logging.getLogger(__name__)
            width = getattr(render_clip, "workers", 1)

            def upcoming(rest, alternatives):
                # Nur die aktuelle Kette steht fest. Für die nächsten Angebote
                # höchstens den ersten offenen Anschluss vorziehen.
                for (a, b), edge in rest:
                    if (a, b, edge.key) not in verified:
                        plan = local_plan(a, b, edge)
                        if plan is not None:
                            yield TransitionClipSpec.from_plan(plan, pool[a], pool[b])
                for other in alternatives[:1]:
                    # Nach einem Tausch sind höchstens zwei Anschlüsse offen.
                    # Eine fremde Kette erst nach ihrer Auswahl starten.
                    if sum(pair not in positive for pair in zip(other, other[1:])) > 2:
                        continue
                    for a, b in zip(other, other[1:]):
                        if (a, b) in positive:
                            continue
                        edge = next((c for c in rank(a, b) if (a, b, c.key) not in verified), None)
                        if edge is not None:
                            plan = local_plan(a, b, edge)
                            if plan is not None:
                                yield TransitionClipSpec.from_plan(plan, pool[a], pool[b])
                        break

            # Die Startliste ist bereits verglichen. Eine andere Blende kann
            # trotzdem das Ziel erreichen, selbst wenn es nur diese Folge gibt.
            if timed_peak and winner and not winner.fit.met:
                initial = winner.path
                initial_pairs = tuple(zip(initial, initial[1:]))
                ready = best_edges(initial, (), lambda i, c: verified.get((*initial_pairs[i], c.key)) is True)
                if ready:
                    adjusted = restore_peak(initial, ready, lambda i, c: verified.get(
                        (*initial_pairs[i], c.key), True) is True, failures)
                    if adjusted != ready:
                        estimate(initial, offers, repair=True, proposed_edges=adjusted)

            def priority(offer):
                merit, path, _, _ = offer
                pairs = tuple(zip(path, path[1:]))
                reuse = sum(pair in positive for pair in pairs)
                # Nur die Reihenfolge der Arbeit ändert sich. Beim endgültigen
                # Vergleich zählen weder Aufwand noch Zahl der Fehlversuche.
                retry = (failures[p] for p in pairs if p in failures and p not in positive)
                saved, missed, loss = merit[-1]
                # Vollständig belegte Ketten sofort sichern. Eine abgelehnte
                # weitere Verbesserung dieser Kette muss anderen Listen Platz lassen.
                order = 1 if reuse < len(pairs) else (2 if path in attempted else 0)
                incumbent = None
                if winner and winner.fit.met:
                    # Bei besserer Rotation oder mehr gespeicherten Wahlen fehlt
                    # ein gleichrangiger Vergleichswert. Dann zählt der volle Wert.
                    same_rank = merit[:-1] == winner.merit[:-1] and merit[-1][:2] == winner.merit[-1][:2]
                    incumbent = winner.merit[-1][-1] if same_rank else 0.
                # Bei Zeit für eine ganze Folge plus Reserve dürfen Varianten
                # des Siegers anfangs höchstens die halbe Prüfzeit gutgeschrieben
                # bekommen. Begonnene Reparaturen nutzen dann den vollen Vorteil.
                credit = min(reuse, len(pairs)//2) if start_full and incumbent is not None else reuse
                priority_key = _verification_order(loss, credit, len(pairs), incumbent, retry,
                                                   contested=contested)
                # Eine negative Deckmessung betrifft nur ein Fenster. Andere
                # Anschlüsse derselben Seite bleiben möglich, kommen aber später.
                risk = winner is not None and any(
                    (a in bad_exits or b in bad_entries or (a, b) in bad_pairs)
                    and (a, b) not in positive for a, b in pairs)
                return len(pairs) - reuse > available, order, merit[:-1], saved, missed, risk, priority_key, path

            if winner is not None and hasattr(render_clip, "on_wait"):
                render_clip.on_wait = grow_one
            try:
                while offers or winner is not anchor:
                    cancel()
                    if until is not None and time.monotonic() >= until:
                        break
                    if early and winner and winner.fit.met:
                        break
                    if winner is not anchor:
                        # Zwei unabhängige Tausche müssen sich addieren können.
                        # Die alten Entwürfe enthalten noch den vorigen Sieger.
                        anchor = winner
                        if anchor.merit != before:
                            substitute(anchor.path, range(length), offers, repair=True)
                        if length >= 4 and deadline - time.monotonic() > 3 * render_estimate():
                            weakest = min(range(length-1), key=anchor.scores.__getitem__)
                            reconnect(anchor.path, weakest, offers, improving=True)
                    if early and time.monotonic() >= started + budget * .5:
                        # Nach der Halbzeit einen belegten Anfang weiterführen.
                        # Für die vollständige Suche zwei Durchgänge zum bislang
                        # gemessenen Aufwand je positivem Nachweis freihalten.
                        per_proof = max(1.5, proof_time / max(1, len(proofs)))
                        if winner or not positive or deadline - time.monotonic() <= 2 * (length-1) * per_proof:
                            break
                    offers[:] = [o for o in offers if (winner is None or o[0] < winner.merit) and
                                 not any(p in blocked for p in zip(o[1], o[1][1:]))]
                    if not offers:
                        break
                    remaining = deadline - time.monotonic()
                    available = remaining / render_estimate()
                    start_full = not attempted and remaining >= (length - 1) * render_estimate(1.25)
                    contested = stats["audio"] >= MAX_AUDIO_REJECTIONS_BEFORE_ROTATION
                    bad_exits, bad_entries, bad_pairs = (
                        {key for key, n in counts.items() if n >= MAX_AUDIO_REJECTIONS_BEFORE_ROTATION}
                        for counts in (rejected_exits, rejected_entries, failures))
                    index, *following = nsmallest(min(width, 2), range(len(offers)), key=lambda i: priority(offers[i]))
                    alternatives = [offers[k][1] for k in following]
                    if winner and priority(offers[index])[0]:
                        break
                    merit, path, cost, matches = offers.pop(index)
                    attempted.add(path)
                    pairs = tuple(zip(path, path[1:]))

                    def allowed(i, c):
                        return verified.get((*pairs[i], c.key), True) is True

                    # Eine vollständige belegte Variante vor weiteren Messungen sichern.
                    if all(p in positive for p in pairs):
                        ready = best_edges(path, (), lambda i, c: verified.get((*pairs[i], c.key)) is True)
                        if ready:
                            complete = confirm(path, ready)
                            if complete is not None:
                                confirmed_paths.add(path)
                                stats["reuse"] += len(ready)
                                remember(path, cost, matches, complete)
                                if merit >= winner.merit:
                                    continue
                    while True:
                        cancel()
                        edges = best_edges(path, (), allowed)
                        if not edges:
                            stats["timing"] += 1
                            break
                        if timed_peak and (not merit[-1][1] or winner is None or not winner.fit.met):
                            adjusted = restore_peak(path, edges, allowed, failures)
                            stats["peak"] += adjusted != edges
                            edges = adjusted
                        for i, ((a, b), edge) in enumerate(zip(pairs, edges)):
                            key = a, b, edge.key
                            if verified.get(key) is True:
                                stats["reuse"] += 1
                                continue
                            if width > 1:
                                previews = upcoming(zip(pairs[i+1:], edges[i+1:]), alternatives)
                                # Nach einer Ablehnung kann selbst der nächste
                                # Mixpunkt den Anschluss noch verschieben.
                                render_clip.upcoming = islice(previews, 1) if failures[a, b] else previews
                            try:
                                passed = check(a, b, edge) is True
                            finally:
                                if width > 1:
                                    render_clip.upcoming = iter(())
                            if passed:
                                positive.add((a, b))
                                continue
                            failures[a, b] += 1
                            stats["audio" if verified[key] is audio_rejected else "local"] += 1
                            update_options(a, b, rank(a, b))
                            if b not in graph[a]:
                                blocked.add((a, b))
                                exhausted_pairs.add((a, b))
                            elif failures[a, b] % MAX_AUDIO_REJECTIONS_BEFORE_ROTATION:
                                break  # Rang zwei zuerst an derselben Stelle versuchen.
                            else:
                                offers.append((merit, path, cost, matches))
                            if (path, i) not in repaired:
                                repaired.add((path, i))
                                substitute(path, (i, i+1), offers, repair=True)
                                if early and not winner:
                                    reconnect(path, i, offers)
                            break
                        else:
                            complete = confirm(path, edges)
                            if complete is None:
                                stats["context"] += 1
                                continue
                            confirmed_paths.add(path)
                            remember(path, cost, matches, complete)
                            logger.debug("Tonliste nach %.3f s bestätigt, %d verschiedene, Pfad %s",
                                         time.monotonic() - started, len(confirmed_paths), path)
                            break
                        if (a, b) in blocked or not failures[a, b] % MAX_AUDIO_REJECTIONS_BEFORE_ROTATION:
                            break
            finally:
                if hasattr(render_clip, "on_wait"):
                    render_clip.on_wait = None
                logger.debug(
                    "Tonstufe nach %.3f s: %d Listen begonnen, %d bestätigt, %d positive Nachweise "
                    "wiederverwendet, %d Tonablehnungen, %d lokale Ablehnungen, %d Planabweichungen, "
                    "%d ohne Verkettung, %d Tauschstellen, %d Zeitkorrekturen.",
                    time.monotonic() - started, len(attempted), len(confirmed_paths), stats["reuse"],
                    stats["audio"], stats["local"], stats["context"], stats["timing"], len(repaired), stats["peak"])
            return winner is not None and (before is None or winner.merit < before)

        def improve_during_growth(until, offers):
            """Kurze Ausbau- und Tonabschnitte, bevor der Strahl das größere Netz durchsucht."""
            nonlocal targets, verification_seconds
            local = []
            rate = 0.
            share = .5
            while (dense or other) and time.monotonic() < min(until, growth_limit()):
                begin = time.monotonic()
                finish = min(until, growth_limit(), begin + min(.03 * budget, max(4., 8 * render_estimate())))
                previous = winner
                targets = replacement_pairs(previous)
                grow(begin + (finish - begin) * (1 - share))
                if not (dense or other):
                    break
                if time.monotonic() >= finish:
                    continue
                substitute(previous.path, range(length), local, repair=True)
                checking = time.monotonic()
                try:
                    verify_best(local, until=finish)
                finally:
                    verification_seconds += time.monotonic() - checking
                now = time.monotonic()
                gain = previous.merit[-1][-1] - winner.merit[-1][-1]
                current = gain / max(.001, now - begin)
                if current > 0 and current >= rate:
                    share = min(.85, share + .15)
                else:
                    share = max(.25, share - .15)
                rate = current
                logging.getLogger(__name__).debug(
                    "Ausbau nach %.3f s, %d Paare, Gewinn %.4f in %.3f s, nächster Tonanteil %.2f",
                    now - started, len(evaluated), gain, now - begin, share)
            offers.extend(local)

        def propose(offers):
            missed = {}
            for path in beam_orders(graph, pool, seeds, length, codes, known, max_known,
                                    mode, settings, typical_duration, blocked, use_count, check_draft_time,
                                    **({"width": 512, "diverse": False} if early else {})):
                merit = estimate(path, offers)
                # Auch eine momentan zu frühe oder späte Spitze kann nach einem
                # einzigen Tausch passen. Je Anfang einen starken Entwurf behalten.
                if timed_peak and not early and merit and merit[-1][1]:
                    if path[0] not in missed or merit < missed[path[0]][0]:
                        missed[path[0]] = merit, path
            # Schwache Stellen der besten vollständigen Entwürfe auch im Inneren verändern.
            anchors = [winner.path] if winner else []
            anchors.extend(entry[1] for entry in sorted(offers)[:8])
            anchors.extend(path for _, path in sorted(missed.values())[:8])
            for path in dict.fromkeys(anchors):
                substitute(path, range(length), offers)

        def finish_neighbours():
            """Bei knapper Zeit nur die offenen Nachweise eines Tausches einplanen."""
            nonlocal verification_seconds, end_reason
            while time.monotonic() < deadline - render_estimate():
                original = winner.path
                offers = []
                trials = replacements(original, winner.scores, pool, codes, settings, mode,
                                      tolerance, known, max_known, cancel, artists=artists, predecessor=preceding)
                for idx, trial in enumerate(trials):
                    if time.monotonic() >= deadline - render_estimate():
                        break
                    if offers and idx % 32 == 0:
                        break
                    if trial in compared or excluded_sources.intersection(trial):
                        continue
                    for a, b in zip(trial, trial[1:]):
                        if (a, b) in blocked or worlds[a] != worlds[b]:
                            break
                        if (a, b) not in evaluated:
                            rank(a, b)
                        if b not in graph[a]:
                            break
                    else:
                        estimate(trial, offers, repair=True)
                        if len(offers) >= 8:
                            break
                if not offers:
                    break
                began = time.monotonic()
                try:
                    verify_best(offers)
                finally:
                    verification_seconds += time.monotonic() - began
            end_reason = (short_time if time.monotonic() >= deadline - render_estimate()
                          else "Keine weitere passende Verbesserung durch einzelnen Austausch")

        offers = []
        if not pending_drafts:
            if early:
                grow(build_until)
            else:
                improve_during_growth(build_until, offers)
        while True:
            draft_started = time.monotonic()
            draft_limit = min(growth_limit(), started + budget * .35) if early else growth_limit()
            try:
                while pending_drafts:
                    path = pending_drafts.pop()
                    if not excluded_sources.intersection(path):
                        estimate(path, offers)
                propose(offers)
                if early and (dense or other) and not any(not row[0][-1][1] for row in offers):
                    grow(min(draft_limit, time.monotonic() + .05 * budget))
                    propose(offers)
            except StartVerification:
                pass
            prior = len(blocked)
            logging.getLogger(__name__).debug(
                "Paarnetz nach %.3f s, %d Paare, %d Listen, %d mögliche Verbesserungen, %d gesperrte Paare, "
                "Listenbau %.3f s, %d Starttitel, %d Starttempi",
                time.monotonic() - started, len(evaluated), len(compared), len(offers), prior,
                time.monotonic() - draft_started, len({o[1][0] for o in offers}),
                len({round(pool[o[1][0]].bpm) for o in offers}))
            verification_start = time.monotonic()
            try:
                improved = verify_best(offers)
            finally:
                verification_seconds += time.monotonic() - verification_start
            now = time.monotonic()
            if early:
                if winner is None:
                    # Zu dünnes Netz oder keine bestätigte Kette. Die bisherige
                    # vollständige Suche darf diese Folgen mit weiteren Punkten prüfen.
                    earlier_drafts.update(compared)
                    pending_drafts.extend(path for _, path, *_ in sorted(offers, reverse=True))
                    compared.clear()
                    return
                early = False
                if now < growth_limit():
                    improve_during_growth(now + (deadline - now) * .48, offers)
                    continue
            if now >= growth_limit():
                finish_neighbours()
                return
            if not (dense or other) and len(blocked) == prior and not improved:
                end_reason = "Alle zulässigen Paare bewertet, keine bessere geprüfte Liste im Paarnetz"
                return
            # Nach einem negativen Tonnachweis zuerst mit den übrigen Kanten
            # neu kombinieren, bevor weitere Paarbewertungen Zeit verbrauchen.
            if (dense or other) and (len(blocked) == prior or improved):
                grow(now + max(.25, (deadline - now) * .28))

    def search():
        nonlocal best, states_entered, end_reason
        cutoff = earliest_viable_group(frozenset(), length)
        seeds = sorted((i for i in range(len(pool)) if i not in excluded_sources
                        and tempo_group.get(i, 0) >= cutoff and (max_known or not known[i])
                        and (not fixed or preceding.isdisjoint(artists[i]))),
                       key=lambda i: (preference(i), rotation.get(pool[i].track_id, 0), abs(pool[i].bpm-126)))
        if start_track is not None:
            seeds = [i for i in seeds if pool[i] is start_track][:1]
        if (staged and winner is None and network_started is None and len(pool) >= 30
                and (mode == "Energy Wave" or timed_peak
                     or (mode == "Harmonic Flow" and len(pool) > NETWORK_TRACKS_PER_POSITION * length))):
            network_search(seeds)
            if winner is not None:
                return

        def seed_frame(seed):
            visited = frozenset((seed,))
            cost = (int(not preceding.isdisjoint(artists[seed])), 0, 0, 0)
            matches = bool(identities and len(last_order) == length and identities[seed] == last_order[0])
            return (seed,), (), visited, cost, matches, options(
                (seed,), incoming_candidate, visited, cost, False, matches)

        minimum_faults = minimum_run_faults([codes[i] for i in range(len(pool))
                                            if i not in excluded_sources], length)
        if not fixed:
            limit, _ = artist_limit([names for i, names in enumerate(artists) if i not in excluded_sources],
                                    preceding)
            minimum_faults += max(0, length - limit)
        ceiling = None
        # Große Bestände zuerst aus unterschiedlichen Starttiteln erschließen.
        # Danach alle offenen Zweige ohne künstliche Treffer- oder Zustandsgrenze.
        passes = (True, False) if fixed and not repairing and len(seeds) > 8 and length > 2 else (False,)
        changed_path = None
        trials = iter(())
        for restart in passes:
            remaining = iter(seeds)
            for seed in remaining:
                # Ein gleicher Einstieg derselben Folge hat dieselben Fortsetzungen.
                # Andere Reihenfolgen mit derselben Titelmenge bleiben vergleichbar.
                expanded = set()
                pending = deque([seed_frame(seed)])
                while pending:
                    _check_cancel(cancel_check)
                    frame = pending.popleft()
                    path, edges, visited, cost, matches, candidates = frame
                    if dominated(cost):
                        continue
                    best = max(best, len(path))
                    if display and winner is None:
                        display.update(pool[i] for i in path)
                    if len(path) == length:
                        consider(path, edges, cost, matches)
                        if winner is None:
                            continue
                        if length == 1 and not winner.merit[1]:
                            end_reason = "Ein Titel ohne Übergänge"
                            return
                        if staged and any(graph):
                            network_search(seeds)
                            return
                        if not fixed and winner.merit[:-1] == (minimum_faults, False, 0, 0, 0):
                            end_reason = "Minimale Tonart- und Künstlerverstöße und keine Wiederholungen"
                            return
                        if fixed and not repairing and not choices and len(compared) >= 2 and length > 3 and len(pool) <= 24:
                            if ceiling is None:
                                ceiling = pair_ceiling(pool, settings, tolerance, mode, best_score,
                                                       excluded_sources, cancel_check)
                            if (winner.merit[:-1] == (0, False, 0, 0, 0) and winner.fit.value == 1
                                    and min(winner.scores) >= ceiling):
                                end_reason = "Obere Schranke aller zulässigen Paarnoten erreicht"
                                return
                        if restart:
                            # Wiederverwendung geprüfter Kanten macht Änderungen im Inneren billig.
                            for _ in range(3):
                                original = winner.path
                                if changed_path != original:
                                    changed_path = original
                                    trials = replacements(original, winner.scores, pool, codes, settings, mode,
                                                          tolerance, known, max_known, lambda: _check_cancel(cancel_check),
                                                          artists=artists, predecessor=preceding)
                                for trial in islice(trials, 48):
                                    try_variant(trial)
                                if winner.path == original:
                                    break
                            break
                        continue
                    step = next(candidates, None)
                    if step is None:
                        continue
                    if step is deferred:
                        if not pending:
                            next_seed = next(remaining, None)
                            if next_seed is not None:
                                pending.append(seed_frame(next_seed))
                        pending.append(frame)
                        continue
                    pending.appendleft(frame)
                    b, c, next_cost, repeat, matches_next = step
                    used = visited | {b}
                    new_path = (*path, b)
                    if fixed:
                        entry = (new_path, _entry_window(c))
                        if new_path in compared or entry in expanded:
                            continue
                        expanded.add(entry)
                    else:
                        next_state = state(b, c, used, repeat, matches_next, path[-1])
                        if scheduled_states.get(next_state, (float("inf"),)) <= next_cost:
                            continue
                        scheduled_states[next_state] = next_cost
                        states_entered += 1
                        if states_entered > MAX_SEARCH_STATES:
                            limit_reached(f"Uebergangssuche nach {MAX_SEARCH_STATES} Suchzustaenden begrenzt. "
                                          f"Laengste gepruefte Kette: {best}.")
                    pending.appendleft((new_path, (*edges, c), used, next_cost, matches_next,
                                        options(new_path, c, used, next_cost, repeat, matches_next)))

    _check_cancel(cancel_check)
    with TemporaryDirectory(prefix="hpg-verified-") as directory, _render_session(render_audio, cancel_check) as render_clip:
        poll_renders = getattr(render_clip, "poll", None)
        render_once = _skip_dead_deck_a_windows(render_clip)
        clip = Path(directory)/"transition.wav"
        from .playlist_results import OrderProgress
        display = OrderProgress(progress, cancel_check) if progress else None
        while True:
            try:
                try:
                    search()
                except SearchLimit:
                    pass
                except (TimeoutError, RuntimeError, OSError) as error:
                    if isinstance(error, InterruptedError) or winner is None:
                        raise
                    end_reason = f"Weitere Prüfung abgebrochen. {error}"
                if winner is not None:
                    return publish()
                raise ValueError(f"Keine vollständig geprüfte Kette mit {length} Titeln gefunden. "
                                 f"Längste Kette: {best}. "
                                 + ("Tonartwechsel müssen passen. Maximal zwei gleiche Tonarten in Folge. "
                                    "Gleicher Künstler direkt hintereinander ist nicht erlaubt."
                                    if fixed else ""))
            except RetrySearch:
                # A pending frame or previous winner may still contain the failed source.
                phase = "suchen"
                if winner and (excluded_sources.intersection(winner.path) or
                               excluded_pairs.intersection(zip(winner.path, winner.path[1:]))):
                    winner = None
                if winner is None:
                    compared.clear()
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
