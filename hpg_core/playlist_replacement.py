"""Replace marked occurrences, preserving the rest of an existing set."""
from collections import deque
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import logging
import time

from . import verified_playlist as verified
from .candidate_path import _candidate_link_consistent, _check_cancel, _incoming_end
from .genres import genre_world
from .playlist import (
    _build_generation_result, _candidate_timing, _rank_fixed_boundaries, calculate_compatibility,
)
from .playlist_results import TrackOccurrence
from .playlist_search import key_issue, key_issues, key_stats
from .playlist_selection import (
    check_new_songs, direction_fits, expand_song_keys, required_new, song_identities,
    song_key, song_pool, transition_history_key,
)
from .theme import MIN_PASSEND_PERCENT


def replace_positions(base, positions, library, cancel_check=None, *, excluded=(), previous=(),
                      transition_history=None):
    """Search fixed slots jointly. Return a proposal and its source-bound proof.

    ``previous`` sind die Songs der Liste davor. Sie kommen nur zurück, wenn es zu
    wenig neue Titel gibt. Unbenutzte Paarungen kommen zuerst.
    """
    n = len(base.tracks)
    slots = frozenset(positions)
    if not slots or len(slots) >= n or not slots <= set(range(n)):
        raise ValueError("Markiere einen Teil der Playlist und behalte mindestens einen Titel.")
    if not verified.transitions_fit(base):
        raise ValueError("Das bisherige Set hat keine vollständige Übergangskette.")
    if library is None:
        from .replacement_library import load_replacement_library
        library = load_replacement_library(base, cancel_check)
    deadline = time.monotonic() + verified.search_time_limit(n)

    def stop():
        if cancel_check and cancel_check():
            return True
        if time.monotonic() >= deadline:
            raise ValueError("Zeitlimit beim Austausch erreicht. Das bisherige Set bleibt erhalten.")
        return False

    old = tuple(song_key(t) for t in base.tracks)
    # Bisherige und schon einmal ausgetauschte Songs kommen nicht zurück.
    library = tuple(library)
    catalog = (*base.tracks, *library)
    forbidden = expand_song_keys(catalog, set(old).union(excluded))
    previous = expand_song_keys(catalog, previous)
    worlds = {genre_world(t) for t in base.tracks}
    ordinal = max(o.ordinal for o in base.occurrences) + 1
    extras = [TrackOccurrence(base.run_id, ordinal + i, t)
              for i, t in enumerate(song_pool(
                  [t for t in library if Path(t.filePath).is_file()], anchored=True, catalog=catalog))
              if song_key(t) not in forbidden and genre_world(t) in worlds]
    known = {item.ordinal for item in extras if song_key(item.track) in previous}
    retained_known = sum(song in previous for i, song in enumerate(old) if i not in slots)
    check_new_songs(n, n - retained_known)
    max_known = n - required_new(n) - retained_known
    usable = len(extras) - len(known) + min(len(known), max_known)
    if usable < len(slots):
        raise ValueError(f"Nur {usable} weitere Titel mit Taktanker für {len(slots)} Plätze. "
                         "Das bisherige Set bleibt erhalten.")
    history = transition_history or {}
    changed = {i for i in range(n-1) if i in slots or i+1 in slots}
    context = base.scoring_context_dict()
    retained_issues = key_issues(base.tracks, context)
    choices = base.candidate_choice_snapshot_dict()
    ranks, checked = {}, {}
    unavailable = set()
    path, selected, maps, evidence = [], [], [], []
    states = 0

    def rank(a, b):
        key = a.ordinal, b.ordinal
        if key not in ranks:
            ranks[key] = _rank_fixed_boundaries(
                (a, b), base.bpm_tolerance, context, choices, stop, 30,
                exhaustive=True, render_reserve=True)
        return ranks[key]

    def build(items, edges, lookup, notes):
        return _build_generation_result(
            run_id=base.run_id, mode=base.mode, occurrences=tuple(items),
            input_tracks=base.graph_stats.input_tracks,
            invalid_bpm_excluded=base.graph_stats.invalid_bpm_excluded,
            bpm_tolerance=base.bpm_tolerance, context=context, choice_snapshot=choices,
            cancel_check=stop, include_dj_notes=notes,
            ranked_boundaries=(tuple((edge,) for edge in edges), tuple(lookup),
                               sum(rank(a,b)[2] for a,b in zip(items,items[1:]))))

    def options(pos):
        if pos not in slots:
            return [base.occurrences[pos]]
        left = path[-1].track if path else None
        right = base.tracks[pos+1] if pos+1 < n and pos+1 not in slots else None
        def priority(item):
            _check_cancel(stop)
            scores = [calculate_compatibility(a,b,base.bpm_tolerance,**context)
                      for a,b in ((left,item.track),(item.track,right)) if a and b]
            uses = sum(history.get(transition_history_key(a, b), 0)
                       for a, b in ((left, item.track), (item.track, right)) if a and b) if history else 0
            return (uses, item.ordinal in known, -min(scores, default=0), -sum(scores), item.ordinal)
        return sorted(extras, key=priority)

    def branches():
        nonlocal states
        _check_cancel(stop)
        pos = len(path)
        queue = deque((item, None) for item in options(pos))
        while queue:
            item, remaining = queue.popleft()
            _check_cancel(stop)
            track = item.track
            if item.ordinal in unavailable or any(other.ordinal == item.ordinal for other in path):
                continue
            if item.ordinal in known and sum(other.ordinal in known for other in path) >= max_known:
                continue
            if pos-1 in changed and not direction_fits(path[-1].track, track, base.mode):
                continue
            if pos:
                before = path[-2].track if pos > 1 else None
                issue = key_issue(before, path[-1].track, track, context)
                if issue is not None and issue not in retained_issues:
                    continue
            if pos+1 < n and pos+1 not in slots and pos in slots:
                right = base.occurrences[pos+1]
                if not direction_fits(track, right.track, base.mode) or not rank(item,right)[0][0]:
                    continue
            if pos:
                snapshots, lookup, _ = rank(path[-1], item)
                candidates = snapshots[0]
                if pos-1 not in changed:
                    fixed = base.boundaries[pos-1].selected
                    # Der Schlüssel nennt auch Namen, die je Rangliste anders zusammengefasst sind.
                    candidates = [c for c in candidates if fixed
                                  and _candidate_timing(c) == _candidate_timing(fixed)]
                    if not candidates:
                        raise ValueError(f"Der bisherige Plan {pos} → {pos+1} ist nicht mehr verfügbar.")
                elif remaining is not None:
                    candidates = remaining
                else:
                    candidates = sorted(candidates, key=lambda c: verified._audio_candidate_priority(
                        c, path[-1].track, track))
                if selected:
                    candidates = [c for c in candidates if _candidate_link_consistent(
                        selected[-1], c, path[-1].track, path[-2].track.bpm)]
                if pos < n-1 and pos not in changed:
                    following = base.boundaries[pos].selected
                    candidates = [c for c in candidates if following and
                                  _candidate_link_consistent(c, following, track, path[-1].track.bpm)]
                if pos in slots and pos+1 < n and pos+1 not in slots:
                    exits = rank(item, base.occurrences[pos+1])[0][0]
                    candidates = [c for c in candidates if any(
                        _candidate_link_consistent(c, out, track, path[-1].track.bpm) for out in exits)]
                if not candidates:
                    continue
            if not pos:
                path.append(item)
                yield
                path.pop()
                continue
            left = path[-1]
            failed = 0
            covered = []
            for index, candidate in enumerate(candidates):
                _check_cancel(stop)
                if item.ordinal in unavailable:
                    break
                end = _incoming_end(candidate, track, left.track.bpm)
                if any(entry <= candidate.t_in and exit_min <= end for entry, exit_min in covered):
                    continue
                states += 1
                if states > verified.MAX_SEARCH_STATES:
                    raise ValueError("Suchlimit erreicht. Das bisherige Set bleibt erhalten.")
                edge_key = left.ordinal, item.ordinal, candidate.key
                if edge_key not in checked:
                    pair = build((left,item), (candidate,), (lookup[0],), False)
                    rec = pair.recommendations[0]
                    if not rec.plan or rec.compatibility_score < MIN_PASSEND_PERCENT or not verified.transitions_fit(pair):
                        checked[edge_key] = None
                        continue
                    if pos-1 not in changed and rec.plan != base.recommendations[pos-1].plan:
                        raise ValueError(f"Der bisherige Plan {pos} → {pos+1} ist nicht mehr reproduzierbar.")
                    try:
                        passed, proof = verified._render_with_evidence(render, clip, rec.plan, left.track, track)
                    except verified.TransitionSourceError as error:
                        side = verified._source_index(error, left.track, track)
                        detail = verified._source_message(error, left.track, track)
                        if pos-1 not in changed or (side is not None and pos-1+side not in slots):
                            raise verified.TransitionSourceError(detail) from error
                        logging.getLogger(__name__).warning("Austausch überspringt Audioquelle: %s", detail)
                        if side is not None:
                            unavailable.add((left, item)[side].ordinal)
                        if side == 0:
                            return
                        break
                    # Ein unveränderter Übergang bleibt, auch wenn er die Prüfung am Ton nicht besteht.
                    checked[edge_key] = ((rec.plan, proof) if passed and
                                         proof.get("source_proof_status") == "source_and_pcm_bound"
                                         or pos-1 not in changed and "rejection" in proof else None)
                if not checked[edge_key]:
                    if pos-1 not in changed:
                        raise ValueError(f"Bisheriger Übergang {pos} → {pos+1} nicht mehr sicher prüfbar.")
                    failed += 1
                    if pos in slots and failed >= verified.MAX_AUDIO_REJECTIONS_BEFORE_ROTATION:
                        if index+1 < len(candidates):
                            queue.append((item, candidates[index+1:]))
                        break
                    continue
                path.append(item)
                selected.append(candidate)
                maps.append(lookup[0])
                evidence.append(checked[edge_key])
                yield
                covered.append((candidate.t_in, end))
                evidence.pop()
                maps.pop()
                selected.pop()
                path.pop()

    def search():
        # Each suspended generator owns one position and unwinds it on resume.
        stack = [branches()]
        while stack:
            _check_cancel(stop)
            try:
                next(stack[-1])
            except StopIteration:
                stack.pop()
                continue
            if len(path) < n:
                stack.append(branches())
                continue
            result = build(path, selected, maps, True)
            if verified.transitions_fit(result) and all(
                    rec.plan == evidence[i][0] for i, rec in enumerate(result.recommendations)):
                return result
        return None

    with TemporaryDirectory(prefix="hpg-replace-") as folder, verified._render_session(True, stop) as renderer:
        render = verified._skip_dead_deck_a_windows(renderer)
        clip = Path(folder)/"transition.wav"
        # Erst nur neue Titel, dann je einen weiteren aus der letzten Liste zulassen.
        fewest = max(0, len(slots) - (len(extras) - len(known)))
        for max_known in range(fewest, min(len(known), max_known) + 1):
            result = search()
            if result is not None:
                break
    if result is None:
        raise ValueError("Kein passender Austausch mit sicheren Anschlüssen und passender Tonart gefunden. "
                         "Das bisherige Set bleibt erhalten.")
    if key_issues(result.tracks, context) - retained_issues:
        raise ValueError("Der Austausch würde einen neuen Tonartfehler erzeugen. Das bisherige Set bleibt erhalten.")
    faults, unknown = key_stats(result.tracks, context)
    result = replace(result, key_violations=faults, unknown_keys=unknown)
    proofs = [entry[1] for entry in evidence]
    verified._assert_current_observations(result, proofs)
    shown = [rank(a, b)[0][0] for a, b in zip(result.occurrences, result.occurrences[1:])]
    removed = {key for i in slots for key in song_identities(base.tracks[i])}
    return verified.offer_candidates(result, shown), proofs, set(expand_song_keys(catalog, removed))
