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

from .candidate_path import (
    _candidate_link_consistent, _check_cancel, _middle_window_fits,
)
from .config import MAX_TRANSITION_OVERLAP_SECONDS, SECURITY_MAX_PLAYLIST_SIZE
from .models import QUANTIZE_TOLERANCE_SEC, is_nonnegative_finite, is_valid_bpm
from .playlist import _build_generation_result, _rank_fixed_boundaries, calculate_compatibility
from .playlist_results import TrackOccurrence, TransitionPlan
from .playlist_selection import _eligible_unique, transition_history_key
from .theme import MIN_PASSEND_PERCENT
from .transition_renderer import (
    BeatSyncError, TransitionClipSpec, TransitionLoudnessError, TransitionSourceError, ReferenceDeckABeatSyncError, deck_a_window_key,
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
    """Ein A-Fenster ohne messbare Kickphase scheitert mit jedem Partner.

    Die Suche probiert denselben Ausstieg mit vielen Titeln; nur der erste
    Versuch wird gerendert. Die Audiokriterien bleiben unveraendert.
    """
    dead = set()

    def render(spec, destination):
        window = deck_a_window_key(spec)
        if window is not None and window in dead:
            raise ReferenceDeckABeatSyncError("Deck-A-Fenster bereits abgelehnt")
        try:
            render_clip(spec, destination)
        except ReferenceDeckABeatSyncError:
            if window is not None:
                dead.add(window)
            raise

    return render


def _renders_audibly(render_clip, clip, plan, first, second):
    """Rendert einen geplanten Uebergang und prueft das Ergebnis auf hoerbares, gueltiges Audio."""
    try:
        render_clip(TransitionClipSpec.from_plan(plan, first, second), str(clip))
        audio, _ = sf.read(clip, dtype="float32", always_2d=True)
    except (BeatSyncError, TransitionLoudnessError, TransitionSourceError, _MissingAudioSource):
        return False
    return bool(audio.size and np.isfinite(audio).all() and .01 < np.max(np.abs(audio)) <= 1.0001)


def verify_fixed_result_audio(result, cancel_check=None):
    """Prüft die endgültigen Pläne einer festen Reihenfolge ohne Ersatzsuche."""
    _check_cancel(cancel_check)
    if not transitions_fit(result):
        raise ValueError("Die gewünschte Änderung ergibt keine vollständige passende Übergangskette.")
    with TemporaryDirectory(prefix="hpg-verified-edit-") as directory, _render_session(True, cancel_check) as render_clip:
        clip = Path(directory) / "transition.wav"
        for rec, first, second in zip(result.recommendations, result.tracks, result.tracks[1:]):
            _check_cancel(cancel_check)
            if not _renders_audibly(render_clip, clip, rec.plan, first, second):
                raise ValueError(f"Übergang {rec.index + 1}→{rec.index + 2} hat die Audioprüfung nicht bestanden.")
    _check_cancel(cancel_check)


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


def _is_saved_choice(candidate):
    return bool(dict(getattr(candidate, "flags", ())).get("gespeicherte_wahl"))


def _entry_window(candidate):
    """Alles, was vom Einstieg den nächsten Ausstieg begrenzt (neben dem Quelltempo)."""
    return (getattr(candidate, 't_in', candidate.key), getattr(candidate, 'overlap_sec', None),
            getattr(candidate, 'bpm_relation', None))


def generate_verified_set(tracks, length, tolerance, context, choices, cancel_check, history=None, progress=None,
                          *, mode="Harmonic Flow", render_audio=True, preferred=(),
                          start_track=None, incoming_candidate=None, transition_history=None,
                          last_order=(), incoming_bpm=None):
    _check_cancel(cancel_check)
    if start_track is not None:
        # An anchored repair may start from an existing set with repeated titles.
        pool = [track for track in tracks if is_valid_bpm(getattr(track, "bpm", None))]
    else:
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
    phase = "suchen"

    def search_cancelled():
        if external_cancel is not None and external_cancel():
            return True
        if phase == "veröffentlichen":
            return False
        if phase == "verbessern":
            if time.monotonic() >= min(deadline, started + MAX_TOTAL_SEARCH_SECONDS):
                raise TimeoutError("Zeitlimit der Suche erreicht")
            return False
        if time.monotonic() - started >= MAX_TOTAL_SEARCH_SECONDS:
            if best_complete is not None or identical_complete is not None:
                raise ValueError("Gesamtzeitlimit erreicht, bevor weniger Wiederholungen ausgeschlossen werden konnten.")
            raise ValueError(f"Gesamtzeitlimit der Übergangssuche erreicht: {best}/{length} Titel")
        if time.monotonic() >= deadline:
            if best_complete is not None or identical_complete is not None:
                raise ValueError("Die Übergangsrotation konnte im Zeitlimit nicht vollständig geprüft werden.")
            raise ValueError(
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

    def check(a, b, c):
        """Prüft einen Übergang einmal: True, False oder audio_rejected."""
        key = a,b,c.key
        if key not in verified:
            recommendation = result([a,b],[c], include_dj_notes=False).recommendations[0]
            plan = recommendation.plan
            ok = plan is not None and recommendation.compatibility_score >= MIN_PASSEND_PERCENT
            if ok and isinstance(plan, TransitionPlan):
                ok = _source_end_b(plan, pool[a], pool[b]) is not None
            if ok and render_audio and not _renders_audibly(render_once, clip, plan, pool[a], pool[b]):
                verified[key] = audio_rejected
            else:
                verified[key] = bool(ok)
        return verified[key]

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
        nonlocal phase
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
        except Exception as error:
            # Auch ein abgestürzter Renderer darf die fertige Kette nicht kosten.
            logging.getLogger(__name__).warning(
                "Gefundene Kette nicht vollständig verbessert: %s", error,
                exc_info=not isinstance(error, TimeoutError))
        return best_edges(path, edges, repeated, checked)

    def finish(path, edges, repeated):
        nonlocal phase
        edges = improve(path, edges, repeated)
        phase = "veröffentlichen"  # Die Kette steht. Nur ein Abbruch stoppt sie noch.
        final = result(path, edges)
        _check_cancel(cancel_check)
        if final.path_stats.planned != length-1 or not transitions_fit(final):
            raise RuntimeError("Geprüfte Übergangskette konnte nicht publiziert werden.")
        logging.getLogger(__name__).info(
            "Verifizierte Kette: %d Titel, %d aussichtslose Einstiege verworfen, "
            "%d Paare bewertet, %d Suchzweige zeitweise zurückgestellt",
            length, rejected_dead_ends, len(ranked), rotations)
        return final

    def options(a, previous, visited, cost, previous_repeat, matches_last, source_bpm):
        nonlocal rejected_dead_ends
        slice_start = time.monotonic()
        def rotate_due():
            now = time.monotonic()
            # Bei ausbleibendem Fortschritt auch Geschwisterpfade untersuchen.
            return now > deadline - MAX_SEARCH_SECONDS / 2 and now - slice_start >= 3.
        if a not in neighbours:
            neighbours[a] = sorted((i for i in range(len(pool)) if i != a),
                key=lambda i: (bool(use_count(a, i)), use_count(a, i),
                               preference(i), rotation.get(pool[i].track_id,0),
                               -calculate_compatibility(pool[a],pool[i],tolerance,**context),pool[i].track_id))
        untried = ((b, None) for b in neighbours[a] if b not in visited)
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
                ranked[a,b] = _rank_fixed_boundaries(
                    (items[a],items[b]), tolerance, context, choices, cancel_check, 30,
                    **({"exhaustive": True} if identities else {}),
                )
            if candidates is None:
                # Fruehere Einstiege lassen mehr Platz fuer den naechsten Ausstieg.
                candidates = iter(sorted(ranked[a,b][0][0], key=lambda c: (
                    getattr(c, 't_in', float('inf')), -getattr(c, 'score', 0.))))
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

    _check_cancel(cancel_check)
    with TemporaryDirectory(prefix="hpg-verified-") as directory, _render_session(render_audio, cancel_check) as render_clip:
        render_once = _skip_dead_deck_a_windows(render_clip)
        clip = Path(directory)/"transition.wav"
        from .playlist_results import OrderProgress
        display = OrderProgress(progress, cancel_check) if progress else None
        seeds = sorted(range(len(pool)), key=lambda i: (
            preference(i), rotation.get(pool[i].track_id, 0), abs(pool[i].bpm-126)))
        if start_track is not None:
            seeds = [i for i in seeds if pool[i] is start_track][:1]

        def seed_frame(seed):
            visited = frozenset((seed,))
            initial_cost = (0, 0, 0)
            matches_last = bool(identities and len(last_order) == length and identities[seed] == last_order[0])
            candidates = options(seed, incoming_candidate, visited, initial_cost, False, matches_last, incoming_bpm)
            return (seed,), (), visited, initial_cost, matches_last, candidates

        rotations = 0
        remaining_seeds = iter(seeds)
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
                        return finish(path, edges, False)
                    best_complete = cost, path, edges
                    deadline = time.monotonic() + MAX_SEARCH_SECONDS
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
            selected = finish(*selected, True)
            if display:
                display.update(selected.tracks)
            _check_cancel(cancel_check)
            return selected
    raise ValueError(f"Keine vollständig geprüfte Kette mit {length} Titeln gefunden. Längste Kette: {best}.")
