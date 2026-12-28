"""Regressionen für automatische Auswahl, Austausch und Vorschau."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hpg_core import playlist, playlist_replacement, render_selection, verified_playlist as v
from hpg_core.playlist_selection import song_key
from hpg_core.transition_renderer import TransitionLoudnessError, TransitionSourceError
from tests.fixtures.track_factories import make_track
from tests.test_transition_repair import make_set, _render_only
from tests.test_titeltausch import rendered
from tests.test_reparatur_suche import _tracks, _generate


def titles(*bpms):
    tracks = [make_track(filePath=f"{i}.wav", title=str(i), fileName=str(i), bpm=bpm)
              for i, bpm in enumerate(bpms)]
    for track in tracks[1::2]:
        track.keyNote, track.camelotCode = "E", "9A"
    return tracks


@pytest.mark.parametrize("mode,sign", [("Warm-Up", 1), ("Cool-Down", -1)])
def test_direction_all_and_reorder(mode, sign):
    tracks = titles(126, 126 + sign, 126 + 0.5 * sign)
    base = replace(make_set(*tracks), mode=mode)
    for result in (v.generate_verified_set(tracks, 3, 2., base.scoring_context_dict(), {}, None,
                                           mode=mode, preferred=tracks, render_audio=False),
                   v.propose_transition_repair(base, 0, "reorder", tracks)):
        assert result.tracks == (tracks[0], tracks[2], tracks[1])


@pytest.mark.parametrize("mode,sign", [("Warm-Up", 1), ("Cool-Down", -1)])
def test_direction_insert(mode, sign):
    a, b, c = titles(126, 126 + sign, 126 + 1.5 * sign)
    with pytest.raises(ValueError, match="zusätzlichen"):
        v.propose_transition_repair(replace(make_set(a, b), mode=mode), 0, "insert", [c])


def test_unknown_universe():
    a, b = titles(126, 126)
    a.title = b.title = "Unknown Universe"
    assert song_key(a) == song_key(b)


def test_loaded_insert(monkeypatch):
    a, b, c = titles(126, 126, 126)
    monkeypatch.setattr("hpg_core.replacement_library.load_replacement_library", lambda *_: [c])
    assert v.propose_transition_repair(make_set(a, b), 0, "insert", None).tracks == (a, c, b)


def test_load_before_deadline(monkeypatch, rendered):
    tracks = _tracks("abcd")
    base = _generate(tracks, 3)
    clock = SimpleNamespace(monotonic=lambda: 0.)
    monkeypatch.setattr(playlist_replacement, "time", clock)

    def load(base, cancel):
        clock.monotonic = lambda: 1000.
        assert not cancel()
        return tracks

    monkeypatch.setattr("hpg_core.replacement_library.load_replacement_library", load)
    playlist_replacement.replace_positions(base, {1}, None, lambda: False)


def test_fixed_quota(rendered):
    tracks = _tracks("abcdef")
    base = _generate(tracks, 4)
    with pytest.raises(ValueError, match="neue Titel"):
        playlist_replacement.replace_positions(base, {3}, tracks, previous=set(map(song_key, base.tracks[:3])))


def test_rejected_plan_not_chosen_but_offered(monkeypatch):
    base = make_set(*titles(126, 126))
    seen = _render_only(monkeypatch, lambda spec: len(seen) > 1)
    result, _ = v.change_verified_order(base, [o.occurrence_id for o in base.occurrences], {})
    rejected = seen[0].mix_out_sec, seen[0].mix_in_sec, seen[0].crossfade_sec
    assert v._candidate_timing(result.boundaries[0].selected) != rejected
    assert rejected in {v._candidate_timing(c) for c in result.boundaries[0].snapshots}


def test_source_error(monkeypatch):
    base = make_set(*titles(126, 126))
    with pytest.raises(TransitionSourceError, match="Quelle"):
        v._renders_audibly(Mock(side_effect=TransitionSourceError("Quelle geändert")), "clip",
                           base.recommendations[0].plan, *base.tracks)


def test_failure_names_pair(monkeypatch):
    base = make_set(*titles(126, 126))
    _render_only(monkeypatch, lambda spec: False)
    with pytest.raises(ValueError, match="„0“.*„1“.*nicht synchron"):
        v.change_verified_order(base, [o.occurrence_id for o in base.occurrences], {})


def test_loudness_reason():
    base = make_set(*titles(126, 126))
    with pytest.raises(TransitionLoudnessError, match="Pegel"):
        render_selection.render_with_reserve(base, 0, [], lambda: None,
                                             render=Mock(side_effect=TransitionLoudnessError("Pegel")))


def test_only_changed_pair(monkeypatch):
    base = make_set(*titles(126, 126, 126, 126))
    rank = Mock(wraps=playlist._rank_fixed_boundaries)
    monkeypatch.setattr(playlist, "_rank_fixed_boundaries", rank)
    selection = render_selection.render_with_reserve(
        base, 1, [], lambda: None, render=Mock(side_effect=[TransitionLoudnessError("Pegel"), b"ok"]))
    assert all(call.args[0] == base.occurrences[1:3] for call in rank.call_args_list)
    assert selection.playlist.boundaries[0] == base.boundaries[0]
    assert selection.playlist.boundaries[2] == base.boundaries[2]
    assert selection.playlist.recommendations[1].index == 1


def test_rank_only_eligible(monkeypatch):
    tracks = titles(126, 126.5, 127)
    score = Mock(wraps=v.calculate_compatibility)
    monkeypatch.setattr(v, "calculate_compatibility", score)
    _generate(tracks, 3, mode="Warm-Up", render_audio=False)
    assert all(call.args[0].bpm <= call.args[1].bpm for call in score.call_args_list)


def test_insert_reaches_thirteenth(monkeypatch):
    a, b, c = titles(126, 126, 126)
    base = make_set(a, b)
    rank = v._rank_fixed_boundaries

    def crowded(items, *args, **kwargs):
        edges, maps, saved = rank(items, *args, **kwargs)
        if items[0].track is c:
            good = edges[0][0]
            early = replace(good, t_out=0., key=(0, *good.key[1:]))
            maps[0][early.key] = maps[0][good.key]
            edges = ((early,) * 12 + edges[0],)
        return edges, maps, saved

    monkeypatch.setattr(v, "_rank_fixed_boundaries", crowded)
    assert v.propose_transition_repair(base, 0, "insert", [c]).tracks == (a, c, b)


def test_slow_clean_exit(monkeypatch):
    from hpg_core import render_selection_worker as worker
    process, pipe, ctx = Mock(), Mock(), Mock()
    process.exitcode = 0
    elapsed = [0.]

    def join(timeout):
        elapsed[0] += timeout

    process.join.side_effect = join
    process.is_alive.side_effect = lambda: elapsed[0] < 3.
    ctx.Pipe.return_value = pipe, Mock()
    ctx.Process.return_value = process
    pipe.recv.return_value = True, "selection", [], 2., False
    monkeypatch.setattr(worker.multiprocessing, "get_context", lambda *_: ctx)
    job = worker.RenderSelectionWorker(object(), 0, timeout=10.)
    job.run()
    assert job.selection == "selection"


def test_long_replacement(monkeypatch, rendered):
    import sys
    from hpg_core.playlist_results import TrackOccurrence

    tracks = _tracks("abcd")
    base = _generate(tracks, 3)
    n = sys.getrecursionlimit() + 10
    items = tuple(TrackOccurrence(base.run_id, i, tracks[i % 2]) for i in range(n))
    edge = base.boundaries[0]
    large = replace(base, occurrences=items, tracks=tuple(i.track for i in items),
                    boundaries=(edge,) * (n-1), recommendations=(edge.recommendation,) * (n-1))
    monkeypatch.setattr(v, "transitions_fit", lambda _: True)
    monkeypatch.setattr(playlist_replacement, "_candidate_link_consistent", lambda *_: True)
    monkeypatch.setattr(playlist_replacement, "_rank_fixed_boundaries",
                        lambda *_args, **_kw: (((edge.selected,),), ({},), 0))
    monkeypatch.setattr(playlist_replacement, "_build_generation_result", lambda **kw:
                        replace(large, occurrences=kw["occurrences"]))
    monkeypatch.setattr(v, "offer_candidates", lambda result, _: result)
    result, proofs, _ = playlist_replacement.replace_positions(large, {n-1}, tracks)
    assert len(proofs) == n-1 and result.occurrences[-1].track in tracks[2:]


def test_preview_keeps_offering_the_failed_plan_and_reports_it():
    base = make_set(*titles(126, 126, 126))
    selection = render_selection.render_with_reserve(
        base, 0, [], lambda: None, render=Mock(side_effect=[TransitionLoudnessError("Pegel"), b"ok"]))
    rejected = v._candidate_timing(base.boundaries[0].selected)
    edge = selection.playlist.boundaries[0]
    assert v._candidate_timing(edge.selected) != rejected
    assert rejected in {v._candidate_timing(c) for c in edge.snapshots}
    assert selection.failed_timings == {rejected: "Pegel"}


def test_repair_preserves_checked_offers(monkeypatch):
    tracks = titles(126, 126, 126)
    base = make_set(*tracks)
    seen = _render_only(monkeypatch, lambda spec: len(seen) > 1)
    revised = v.propose_transition_repair(base, 0, "reorder", tracks, verify_audio=True)
    rejected = seen[0].mix_out_sec, seen[0].mix_in_sec, seen[0].crossfade_sec
    assert v._candidate_timing(revised.boundaries[0].selected) != rejected
    assert rejected in {v._candidate_timing(c) for c in revised.boundaries[0].snapshots}


def test_insert_impossible_quota():
    a, b, c = titles(126, 126, 126)
    with pytest.raises(ValueError, match="neue Titel"):
        v.propose_transition_repair(make_set(a, b), 0, "insert", [c], previous={song_key(a), song_key(b)})


def test_replace_respects_fixed_prefix():
    tracks = titles(126, 126, 126, 126, 126)
    base = make_set(*tracks[:4])
    old = set(map(song_key, tracks[:3]))
    result = v.propose_transition_repair(base, 1, "replace", tracks, previous=old)
    assert len(set(map(song_key, result.tracks)) - old) >= 2


def test_insert_keeps_manual_deviation():
    a, b, c, d = titles(127, 126, 127, 126.5)
    base = replace(make_set(a, b, c), mode="Warm-Up")
    assert v.propose_transition_repair(base, 1, "insert", [d]).tracks == (a, b, d, c)


def test_preview_aggregates_only_success(monkeypatch):
    base = make_set(*titles(126, 126, 126, 126))
    quality = Mock(wraps=render_selection.calculate_playlist_quality)
    monkeypatch.setattr(render_selection, "calculate_playlist_quality", quality)
    with pytest.raises(TransitionLoudnessError):
        render_selection.render_with_reserve(
            base, 1, [], lambda: None, render=Mock(side_effect=TransitionLoudnessError("Pegel")))
    assert not quality.called


def test_ineligible_offers():
    base = make_set(*titles(126, 126))
    edge = base.boundaries[0]
    other = next(c for c in edge.snapshots if c != edge.selected)
    weak = replace(other, score=0.01)
    far = replace(other, t_out=10000., key=(round(10000./v.QUANTIZE_TOLERANCE_SEC), *other.key[1:]))
    result = v.offer_candidates(base, [(weak, far, edge.selected)])
    assert result.boundaries[0].snapshots == (edge.selected,)


def test_loaded_replace(monkeypatch):
    a, b, c, d = titles(126, 128, 132, 130)
    monkeypatch.setattr("hpg_core.replacement_library.load_replacement_library", lambda *_: [d])
    base = make_set(a, b, c)
    assert v.propose_transition_repair(base, 1, "replace", None).tracks == (a, b, d)


def test_fixed_plan_drift(rendered):
    tracks = _tracks("abcde")
    base = _generate(tracks, 4)
    first = base.recommendations[0]
    changed = replace(first, plan=replace(first.plan, mix_out_a=first.plan.mix_out_a + 1))
    stale = replace(base, recommendations=(changed, *base.recommendations[1:]))
    with pytest.raises(ValueError, match="Plan 1 → 2"):
        playlist_replacement.replace_positions(stale, {3}, tracks)


def test_insert_rejects_other_world():
    a, b, c = titles(126, 126, 126)
    a.genre = b.genre = "Techno"
    c.genre = "Psytrance"
    with pytest.raises(ValueError, match="zusätzlichen"):
        v.propose_transition_repair(make_set(a, b), 0, "insert", [c])


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("all_tracks", [False, True])
def test_source_exclusion(monkeypatch, caplog, side, all_tracks):
    tracks = titles(126, 126, 126, 126)
    bad = tracks[side]
    calls = []

    def render(renderer, clip, plan, a, b):
        if bad in (a, b):
            calls.append((a, b))
            raise TransitionSourceError(f"Konnte Datei nicht laden: {bad.filePath!r} — defekt")
        return True, {}

    monkeypatch.setattr(v, "_render_with_evidence", render)
    result = _generate(tracks, 4 if all_tracks else 3)
    assert len(result.tracks) == 3 and bad not in result.tracks
    assert len(calls) == 1 and bad.filePath in caplog.text


def test_ambiguous_source_only_skips_pair(monkeypatch, caplog):
    tracks = titles(126, 126, 126)
    calls = []

    def render(renderer, clip, plan, a, b):
        if (a, b) == tuple(tracks[:2]):
            calls.append((a, b))
            raise TransitionSourceError("Quelle geändert")
        return True, {}

    monkeypatch.setattr(v, "_render_with_evidence", render)
    result = _generate(tracks, 3)
    assert result.tracks == (tracks[0], tracks[2], tracks[1])
    assert len(calls) == 1 and all(t.filePath in caplog.text for t in tracks[:2])


def test_fixed_source_names(monkeypatch):
    tracks = titles(126, 126, 126)
    monkeypatch.setattr(v, "_render_with_evidence", Mock(side_effect=TransitionSourceError("defekt")))
    with pytest.raises(TransitionSourceError, match="0.wav.*1.wav"):
        _generate(tracks, 3, keep_all=True)


def test_improve_keeps_verified_plan_on_source_failure(monkeypatch, caplog):
    tracks = titles(126, 126)
    plans = []

    def render(renderer, clip, plan, a, b):
        plans.append(plan)
        if len(plans) > 1:
            raise TransitionSourceError("Quelle geändert")
        return True, {}

    monkeypatch.setattr(v, "_render_with_evidence", render)
    monkeypatch.setattr(v, "_is_saved_choice", lambda c: bool(plans) and c.overlap_sec != plans[0].overlap)
    result = _generate(tracks, 2)
    assert len(plans) == 2 and result.recommendations[0].plan == plans[0]
    assert "0.wav" in caplog.text


def test_fixed_prefix_and_positions_keep_manual_deviation(rendered):
    tracks = titles(127, 126, 126.5, 127, 127.5)
    base = replace(make_set(*tracks[:4]), mode="Warm-Up")
    assert v.propose_transition_repair(base, 1, "reorder", tracks).tracks == base.tracks
    changed, _, _ = playlist_replacement.replace_positions(base, {3}, tracks)
    assert changed.tracks[:3] == base.tracks[:3]


def test_change_during_render_identifies_source(monkeypatch):
    from hpg_core import transition_renderer

    base = make_set(*titles(126, 126))
    state = {"0.wav": 1, "1.wav": 2}
    monkeypatch.setattr(transition_renderer, "_source_state", state.get)

    def render(*args):
        state["1.wav"] = 3
        raise TransitionSourceError("Audioquelle waehrend Uebergangsmessung geaendert")

    with pytest.raises(TransitionSourceError, match="1.wav"):
        v._render_with_evidence(render, "clip", base.recommendations[0].plan, *base.tracks)


def test_edit_source_names(monkeypatch):
    base = make_set(*titles(126, 126))
    monkeypatch.setattr(v, "_render_with_evidence", Mock(side_effect=TransitionSourceError("defekt")))
    with pytest.raises(TransitionSourceError, match="0.wav.*1.wav"):
        v.change_verified_order(base, [o.occurrence_id for o in base.occurrences], {})


def test_fixed_anchor_source_error(monkeypatch):
    a, b, c = titles(126, 126, 126)
    monkeypatch.setattr(v, "_renders_audibly", Mock(side_effect=TransitionSourceError("Audioquelle fehlt: 0.wav")))
    with pytest.raises(TransitionSourceError, match="0.wav"):
        v.propose_transition_repair(make_set(a, b), 0, "insert", [c], verify_audio=True)


def test_confirmation_skips_stale_audio(monkeypatch):
    tracks = titles(126, 126, 126)
    monkeypatch.setattr(v, "_render_with_evidence", lambda *_: (True, {}))

    def current(a, b, evidence):
        if b is tracks[1]:
            raise TransitionSourceError(f"Audioquelle seit Uebergangsmessung geaendert: {b.filePath}")

    monkeypatch.setattr(v, "_source_evidence_current", current)
    result = _generate(tracks, 2)
    assert result.tracks == (tracks[0], tracks[2])


@pytest.mark.parametrize("elapsed", [35., 41.])
def test_retry_deadline(monkeypatch, elapsed):
    tracks = titles(126, 126, 126)
    now = [0.]
    monkeypatch.setattr(v, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(v, "_render_with_evidence", lambda *_: (True, {}))

    def current(a, b, evidence):
        if b is tracks[1]:
            now[0] = elapsed
            raise TransitionSourceError(f"Audioquelle geändert: {b.filePath}")

    monkeypatch.setattr(v, "_source_evidence_current", current)
    if elapsed > v.search_time_limit(2):
        with pytest.raises(ValueError, match="Gesamtzeitlimit"):
            _generate(tracks, 2)
    else:
        assert _generate(tracks, 2).tracks == (tracks[0], tracks[2])


def test_retry_quota(monkeypatch):
    tracks = titles(126, 126, 126, 126)
    tracks[1].camelotCode = "9A"  # Quellfehler erreichen, keine unmögliche Tonartfolge.
    previous = set(map(song_key, tracks[2:]))
    failure = TransitionSourceError(f"Audioquelle fehlt: {tracks[1].filePath}")
    monkeypatch.setattr(v, "_render_with_evidence", Mock(side_effect=failure))
    with pytest.raises(ValueError, match="Zu wenig neue Titel"):
        _generate(tracks, 3, previous_songs=previous)


@pytest.mark.parametrize("slot", [0, 1, 2])
def test_replacement_defective_extra(monkeypatch, rendered, caplog, slot):
    tracks = _tracks("abcde")
    base = _generate(tracks, 3)
    bad, good = tracks[3:]
    failures = []

    def render(renderer, clip, plan, a, b):
        if bad in (a, b):
            failures.append((a, b))
            raise TransitionSourceError(f"Konnte Datei nicht laden: {bad.filePath!r} — defekt")
        return True, {"source_proof_status": "source_and_pcm_bound"}

    monkeypatch.setattr(v, "_render_with_evidence", render)
    result, _, _ = playlist_replacement.replace_positions(base, {slot}, tracks)
    assert result.tracks[slot] is good and len(failures) == 1
    assert bad.filePath in caplog.text


def test_replacement_defective_fixed(monkeypatch, rendered):
    tracks = _tracks("abcde")
    base = _generate(tracks, 3)
    monkeypatch.setattr(v, "_render_with_evidence", Mock(side_effect=TransitionSourceError("A-Messung defekt")))
    with pytest.raises(TransitionSourceError, match="a.mp3"):
        playlist_replacement.replace_positions(base, {2}, tracks)


def _reserve_set(with_alternative):
    tracks = titles(126, 126, 126, 126)
    middle = tracks[1]
    early = middle.mix_in_candidates[0]
    leave = middle.mix_out_candidates[0]
    grid = leave.t / 10
    late = replace(early, t=8*grid)
    middle.mix_in_candidates = [late, early] if with_alternative else [late]
    middle.mix_out_candidates = [leave, replace(leave, t=9*grid)]
    base = make_set(*tracks)
    first = next(c for c in base.boundaries[0].snapshots if c.t_in == late.t)
    second = next(c for c in base.boundaries[1].snapshots if c.t_out == leave.t)
    base = playlist._build_generation_result(
        run_id=base.run_id, mode=base.mode, occurrences=base.occurrences,
        input_tracks=4, invalid_bpm_excluded=0, bpm_tolerance=base.bpm_tolerance,
        context=base.scoring_context_dict(), choice_snapshot={}, preferred={0: first, 1: second})
    edge = base.boundaries[0]
    assert edge.selected and base.boundaries[1].selected
    return replace(base, boundaries=(replace(edge, snapshots=(edge.selected,)), *base.boundaries[1:])), 9*grid


def test_reserve_skips_unlinked_before_render():
    base, blocked = _reserve_set(False)
    render = Mock(side_effect=TransitionLoudnessError("Pegel"))
    with pytest.raises(TransitionLoudnessError):
        render_selection.render_with_reserve(base, 1, [], lambda: None, render=render)
    assert all(call.args[0]["mix_out_sec"] != blocked for call in render.call_args_list)


def test_reserve_refreshes_short_neighbors_once(monkeypatch):
    base, wanted = _reserve_set(True)
    rank = Mock(wraps=playlist._rank_fixed_boundaries)
    monkeypatch.setattr(playlist, "_rank_fixed_boundaries", rank)

    def render(spec, sources):
        if spec["mix_out_sec"] != wanted:
            raise TransitionLoudnessError("Pegel")
        return b"ok"

    result = render_selection.render_with_reserve(base, 1, [], lambda: None, render=render).playlist
    assert result.boundaries[0].selected.t_in < base.boundaries[0].selected.t_in
    assert result.boundaries[1].selected.t_out == wanted
    assert sum(c.args[0] == base.occurrences[:2] for c in rank.call_args_list) == 1


@pytest.mark.parametrize("mode,sign", [("Warm-Up", 1), ("Cool-Down", -1)])
def test_direction_skips_impossible_end_before_pair_ranking(monkeypatch, mode, sign):
    tracks = titles(126, 126 + sign, 126 + 0.5 * sign)
    base = make_set(*tracks)
    rank = Mock(wraps=v._rank_fixed_boundaries)
    monkeypatch.setattr(v, "_rank_fixed_boundaries", rank)
    result = v.generate_verified_set(
        tracks, 3, 2., base.scoring_context_dict(), {}, None,
        mode=mode, preferred=tracks, render_audio=False,
    )
    assert result.tracks == (tracks[0], tracks[2], tracks[1])
    assert not any(pair[0].track is tracks[0] and pair[1].track is tracks[1]
                   for pair, *_ in (call.args for call in rank.call_args_list))


def test_warmup_all_can_still_discover_broken_middle_source(monkeypatch):
    a, b, c = titles(126, 126.5, 127)
    original = v._rank_fixed_boundaries

    def rank(pair, *args, **kwargs):
        if pair[0].track is a and pair[1].track is b:
            return [[[]]]
        return original(pair, *args, **kwargs)

    def render(renderer, clip, plan, first, second):
        if first is b:
            raise TransitionSourceError(f"Konnte Datei nicht laden: {b.filePath!r} — defekt")
        return True, {}

    monkeypatch.setattr(v, "_rank_fixed_boundaries", rank)
    monkeypatch.setattr(v, "_render_with_evidence", render)
    assert _generate([a, b, c], 3, mode="Warm-Up").tracks == (a, c)
