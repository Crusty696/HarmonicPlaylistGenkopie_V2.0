"""Build a cue-consistent set, preferring the selected strategy's track order."""
from collections import deque
from concurrent.futures import ProcessPoolExecutor, wait
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import logging
import time
from types import SimpleNamespace

import numpy as np
import soundfile as sf

from .candidate_path import _candidate_link_consistent, _check_cancel
from .playlist import _build_generation_result, _rank_fixed_boundaries, calculate_compatibility
from .playlist_results import TrackOccurrence
from .playlist_selection import _eligible_unique
from .theme import MIN_PASSEND_PERCENT
from .transition_renderer import BeatSyncError, TransitionClipSpec


MAX_SEARCH_STATES = 5000
MAX_SEARCH_SECONDS = 90.
MAX_TOTAL_SEARCH_SECONDS = 300.


@contextmanager
def _render_session(enabled, cancel_check):
    from .app_workers import TransitionRenderWorker, _render_clip_subprocess_wrapper
    executor = ProcessPoolExecutor(max_workers=1) if enabled else None

    def render(spec, destination):
        future = executor.submit(_render_clip_subprocess_wrapper, (spec, destination))
        expires = time.monotonic() + 60.
        while not wait((future,), timeout=.1).done:
            _check_cancel(cancel_check)
            if time.monotonic() >= expires:
                raise TimeoutError("Zeitlimit beim Rendern des Übergangs erreicht")
        future.result()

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
        if any(bars * spb <= pairs.MAX_TRANSITION_OVERLAP_SECONDS
               and pairs._within_mix_region(regions, out.t, out.t + bars * spb)
               and not pairs._blenden_gate(track, out, bars)
               and pairs._native_blend_supported(track, out.t, bars * spb)
               for bars in sorted(lengths)):
            return out.t
    return float('-inf')


def transitions_fit(result):
    return len(result.recommendations) == max(0, len(result.tracks) - 1) and all(
        rec.plan is not None and rec.compatibility_score >= MIN_PASSEND_PERCENT
        for rec in result.recommendations
    )


def generate_verified_set(tracks, length, tolerance, context, choices, cancel_check, history=None, progress=None,
                          *, mode="Harmonic Flow", render_audio=True, preferred=()):
    pool = _eligible_unique(tracks)
    if len(pool) < length:
        raise ValueError(f"{len(pool)} analysierte Titel für {length} Plätze verfügbar.")
    run_id = uuid4().hex
    items = [TrackOccurrence(run_id=run_id, ordinal=i, track=t) for i, t in enumerate(pool)]
    ranked = {}
    verified = {}
    neighbours = {}
    latest_exit = {}
    rejected_dead_ends = 0
    rotation = (history or {}).get("last_exported", {})
    order = {track.track_id: i for i, track in enumerate(preferred)}

    def preference(i):
        return order.get(pool[i].track_id, len(order))
    best = 0
    scheduled_states = set()
    states_entered = 0
    started = time.monotonic()
    deadline = started + MAX_SEARCH_SECONDS
    external_cancel = cancel_check

    def search_cancelled():
        if external_cancel is not None and external_cancel():
            return True
        if time.monotonic() - started >= MAX_TOTAL_SEARCH_SECONDS:
            raise ValueError(f"Gesamtzeitlimit der Übergangssuche erreicht: {best}/{length} Titel")
        if time.monotonic() >= deadline:
            raise ValueError(
                f"Audiogepruefte Uebergangssuche nach {MAX_SEARCH_SECONDS:g} Sekunden ohne neue Kettenlaenge begrenzt. "
                f"Keine vollstaendige Kette mit {length} Titeln gefunden; "
                f"laengste gepruefte Kette: {best}."
            )
        return False

    cancel_check = search_cancelled

    def state(last, previous, visited):
        # Gleicher letzter Track, gleicher eingehender Kandidat und dieselben
        # verbrauchten Tracks haben exakt dieselben verbleibenden Moeglichkeiten.
        # Die Anschlusspruefung verwendet nur t_in des eingehenden Kandidaten.
        # Andere Mix-Out-Zeitpunkte des vorherigen Tracks aendern die Zukunft
        # nicht. Der ganze Key bleibt als konservativer Fallback fuer Adapter.
        entry = getattr(previous, 't_in', previous.key) if previous is not None else None
        return last, entry, frozenset(visited)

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

    def options(a, previous, visited):
        nonlocal rejected_dead_ends
        slice_start = time.monotonic()
        def rotate_due():
            now = time.monotonic()
            # Bei ausbleibendem Fortschritt auch Geschwisterpfade untersuchen.
            return now > deadline - MAX_SEARCH_SECONDS / 2 and now - slice_start >= 3.
        if a not in neighbours:
            neighbours[a] = sorted((i for i in range(len(pool)) if i != a),
                key=lambda i: (preference(i), rotation.get(pool[i].track_id,0),
                               -calculate_compatibility(pool[a],pool[i],tolerance,**context),pool[i].track_id))
        for b in neighbours[a]:
            _check_cancel(cancel_check)
            if b in visited:
                continue
            if rotate_due():
                yield deferred
                slice_start = time.monotonic()
            if (a,b) not in ranked:
                # Die erste Rangliste ist fuer Anzeige kurz. Bei der Suche auch
                # spaetere gueltige Ein-/Ausstiege zulassen, statt dieselben
                # wenigen, fuer die Gesamtkette ungeeigneten Punkte umzuordnen.
                ranked[a,b] = _rank_fixed_boundaries(
                    (items[a],items[b]), tolerance, context, choices, cancel_check, 30)
            # Fruehere Einstiege lassen mehr Platz fuer den naechsten Ausstieg.
            # Alle Kandidaten durchlaufen weiterhin Score-, Ketten- und Audiogates.
            candidates = sorted(ranked[a,b][0][0], key=lambda c: (
                getattr(c, 't_in', float('inf')), -getattr(c, 'score', 0.)))
            for c in candidates:
                if state(b, c, visited | {b}) in scheduled_states:
                    continue
                if previous and not _candidate_link_consistent(previous,c,pool[a]):
                    continue
                if len(visited) + 1 < length and hasattr(c, 't_in'):
                    if b not in latest_exit:
                        latest_exit[b] = _latest_usable_exit(pool[b], cancel_check)
                    if not _candidate_link_consistent(c, SimpleNamespace(t_out=latest_exit[b]), pool[b]):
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
                    if ok and render_audio:
                        try:
                            render_clip(TransitionClipSpec.from_plan(plan,pool[a],pool[b]),str(clip))
                            audio,_ = sf.read(clip,dtype="float32",always_2d=True)
                            ok = bool(audio.size and np.isfinite(audio).all() and .01 < np.max(np.abs(audio)) <= 1.0001)
                        except BeatSyncError:
                            ok = False
                    verified[key] = ok
                if verified[key]:
                    yield b,c
                    # Während der Prüfung des Kindpfads ruhte dieser Iterator.
                    slice_start = time.monotonic()

    with TemporaryDirectory(prefix="hpg-verified-") as directory, _render_session(render_audio, cancel_check) as render_clip:
        clip = Path(directory)/"transition.wav"
        from .playlist_progress import OrderProgress
        display = OrderProgress(progress, cancel_check) if progress else None
        seeds = sorted(range(len(pool)), key=lambda i: (
            preference(i), rotation.get(pool[i].track_id, 0), abs(pool[i].bpm-126)))
        rotations = 0
        for seed in seeds:
            visited = frozenset((seed,))
            pending = deque([((seed,), (), visited, options(seed, None, visited))])
            while pending:
                _check_cancel(cancel_check)
                frame = pending.popleft()
                path, edges, visited, candidates = frame
                if display:
                    display.update(pool[i] for i in path)
                if len(path) == length:
                    final = result(path, edges)
                    if final.path_stats.planned != length-1 or not transitions_fit(final):
                        raise RuntimeError("Geprüfte Übergangskette konnte nicht publiziert werden.")
                    logging.getLogger(__name__).info(
                        "Verifizierte Kette: %d Titel, %d aussichtslose Einstiege verworfen, "
                        "%d Paare bewertet, %d Suchzweige zeitweise zurückgestellt",
                        length, rejected_dead_ends, len(ranked), rotations)
                    return final
                step = next(candidates, None)
                if step is None:
                    continue
                if step is deferred:
                    rotations += 1
                    pending.append(frame)
                    continue
                pending.appendleft(frame)
                b, c = step
                used = visited | {b}
                next_state = state(b, c, used)
                if next_state in scheduled_states:
                    continue
                # Dieselbe Zukunft nur einmal bearbeiten, auch solange ein
                # anderer Iterator mit identischem Zustand noch pausiert ist.
                scheduled_states.add(next_state)
                states_entered += 1
                if states_entered > MAX_SEARCH_STATES:
                    raise ValueError(f"Uebergangssuche nach {MAX_SEARCH_STATES} Suchzustaenden begrenzt. "
                                     f"Laengste gepruefte Kette: {best}.")
                new_path = (*path, b)
                if len(new_path) > best:
                    best = len(new_path)
                    deadline = time.monotonic() + MAX_SEARCH_SECONDS
                pending.appendleft((new_path, (*edges, c), used, options(b, c, used)))
    raise ValueError(f"Keine vollständig geprüfte Kette mit {length} Titeln gefunden. Längste Kette: {best}.")
