"""Replace marked occurrences, preserving the rest of an existing set."""
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from . import verified_playlist as verified
from .candidate_path import _candidate_link_consistent, _check_cancel, _incoming_end
from .genres import resolve_track_genre
from .pair_candidates import _phrase_points_usable
from .playlist import _build_generation_result, _rank_fixed_boundaries, calculate_compatibility
from .playlist_results import TrackOccurrence
from .playlist_selection import MembershipIdentity, _eligible_unique, direction_fits
from .theme import MIN_PASSEND_PERCENT


def replace_positions(base, positions, library, cancel_check=None, *, excluded=()):
    """Search fixed slots jointly. Return a proposal and its source-bound proof."""
    n = len(base.tracks)
    slots = frozenset(positions)
    if not slots or len(slots) >= n or not slots <= set(range(n)):
        raise ValueError("Markiere einen Teil der Playlist und behalte mindestens einen Titel.")
    if not verified.transitions_fit(base):
        raise ValueError("Das bisherige Set hat keine vollständige Übergangskette.")
    deadline = time.monotonic() + verified.MAX_TOTAL_SEARCH_SECONDS

    def stop():
        if cancel_check and cancel_check():
            return True
        if time.monotonic() >= deadline:
            raise ValueError("Zeitlimit beim Austausch erreicht. Das bisherige Set bleibt erhalten.")
        return False

    original = {t.track_id for t in base.tracks}
    if library is None:
        from .replacement_library import load_replacement_library
        library = load_replacement_library(base, stop)
    genres = {resolve_track_genre(t) for t in base.tracks}
    ordinal = max(o.ordinal for o in base.occurrences) + 1
    extras = [TrackOccurrence(base.run_id, ordinal + i, t)
              for i, t in enumerate(_eligible_unique(library))
              if t.track_id not in original and resolve_track_genre(t) in genres
              and _phrase_points_usable(t) and Path(t.filePath).is_file()]
    if len(extras) < len(slots):
        raise ValueError(f"Nur {len(extras)} weitere Titel mit Taktanker für {len(slots)} Plätze. "
                         "Das bisherige Set bleibt erhalten.")
    identity = MembershipIdentity(require_source=True, cancel_check=stop)
    def pcm(track):
        key = identity(track)
        if not key.startswith("pcm-sha256:"):
            raise ValueError("Audioidentität nicht sicher prüfbar: " + track.fileName)
        return key

    old = tuple(pcm(t) for t in base.tracks)
    forbidden = set(old).union(excluded)
    changed = {i for i in range(n-1) if i in slots or i+1 in slots}
    context = base.scoring_context_dict()
    choices = base.candidate_choice_snapshot_dict()
    ranks, checked = {}, {}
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
            scores = [calculate_compatibility(a,b,base.bpm_tolerance,**context)
                      for a,b in ((left,item.track),(item.track,right)) if a and b]
            return (-min(scores, default=0), -sum(scores), item.ordinal)
        return sorted(extras, key=priority)

    def search(used):
        nonlocal states
        _check_cancel(stop)
        pos = len(path)
        if pos == n:
            result = build(path, selected, maps, True)
            if not verified.transitions_fit(result):
                return None
            if any(rec.plan != evidence[i][0] for i,rec in enumerate(result.recommendations)):
                return None
            return result
        queue = deque((item, None) for item in options(pos))
        while queue:
            item, remaining = queue.popleft()
            _check_cancel(stop)
            track = item.track
            if any(other.ordinal == item.ordinal for other in path):
                continue
            if pos and not direction_fits(path[-1].track, track, base.mode):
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
                    candidates = [c for c in candidates if fixed and c.key[:-1] == fixed.key[:-1]
                                  and (c.t_out,c.t_in,c.overlap_sec) == (fixed.t_out,fixed.t_in,fixed.overlap_sec)]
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
            if pos in slots:
                try:
                    key = pcm(track)
                except InterruptedError:
                    raise
                except (OSError, ValueError):
                    continue
                if key in forbidden or key in used:
                    continue
            else:
                key = old[pos]
                if key in used:
                    continue
            if not pos:
                path.append(item)
                result = search(used | {key})
                if result is not None:
                    return result
                path.pop()
                continue
            left = path[-1]
            failed = 0
            covered = []
            for index, candidate in enumerate(candidates):
                _check_cancel(stop)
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
                        continue
                    passed, proof = verified._render_with_evidence(render, clip, rec.plan, left.track, track)
                    checked[edge_key] = ((rec.plan, proof) if passed and
                                         proof.get("source_proof_status") == "source_and_pcm_bound" else None)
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
                result = search(used | {key})
                if result is not None:
                    return result
                covered.append((candidate.t_in, end))
                evidence.pop()
                maps.pop()
                selected.pop()
                path.pop()
        return None

    with TemporaryDirectory(prefix="hpg-replace-") as folder, verified._render_session(True, stop) as renderer:
        render = verified._skip_dead_deck_a_windows(renderer)
        clip = Path(folder)/"transition.wav"
        result = search(set())
    if result is None:
        raise ValueError("Kein passender Austausch mit sicheren Anschlüssen gefunden. Das bisherige Set bleibt erhalten.")
    proofs = [entry[1] for entry in evidence]
    for track in (*base.tracks, *result.tracks):
        identity.assert_unchanged(track)
    verified._assert_current_observations(result, proofs)
    return result, proofs, {old[i] for i in slots}
