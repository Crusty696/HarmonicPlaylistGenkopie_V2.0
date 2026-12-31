"""Gegenprüfung der Tonartgrenzen an den drei Reparaturwegen."""
import pytest

from hpg_core import verified_playlist as verified
from hpg_core.playlist_replacement import replace_positions
from tests.test_paket1_rotation import _generate, _pool
from tests.test_playlist_search import pool
from tests.test_titeltausch import rendered
from tests.test_transition_repair import make_set


@pytest.mark.parametrize("action", ["insert", "replace", "positions"])
@pytest.mark.parametrize("bad", ["8A", "2B"])
def test_no_new_fault_at_repair_even_if_best_local_pair(monkeypatch, rendered, action, bad):
    tracks = pool(monkeypatch, {"ab": .94, "bc": .95, "ad": .97, "dc": .94, "ae": .84,
                                "ec": .84, "ac": .89, "bd": .98, "be": .84},
                  ["8A", "8A", "8A", bad, "9A"])
    a, b, c, d, e = tracks.values()
    if action == "insert":
        base = make_set(a, c)
        def repair(library):
            return verified.propose_transition_repair(base, 0, "insert", library)
    elif action == "replace":
        base = make_set(a, b, c)
        def repair(library):
            return verified.propose_transition_repair(base, 1, "replace", library)
    else:
        base = make_set(a, b, c)
        def repair(library):
            return replace_positions(base, {1}, library)[0]
    result = repair([d, e])
    assert e in result.tracks and result.key_violations == 0
    with pytest.raises(ValueError, match="Tonart"):
        repair([d])


@pytest.mark.parametrize("action", ["insert", "replace", "positions"])
def test_unrelated_existing_fault_survives_but_is_reported(monkeypatch, rendered, action):
    tracks = pool(monkeypatch, {"ab": .9, "bc": .9, "cd": .9, "de": .9, "df": .95, "fe": .9},
                  ["8A", "8A", "8A", "9A", "2B", ""])
    a, b, c, d, e, f = tracks.values()
    if action == "insert":
        e.camelotCode = "9A"
    base = make_set(a, b, c, d, e)
    if action == "positions":
        result = replace_positions(base, {4}, [f])[0]
    else:
        result = verified.propose_transition_repair(base, 3, action, [f])
    assert f in result.tracks
    assert result.key_violations == result.unknown_keys == 1


def test_insert_catches_third_equal_key_after_new_track(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .9, "bc": .9, "ad": .9, "db": .9},
                  ["9A", "8A", "8A", "8A"])
    a, b, c, d = tracks.values()
    with pytest.raises(ValueError, match="Tonart"):
        verified.propose_transition_repair(make_set(a, b, c), 0, "insert", [d])


def test_anchored_repair_compares_later_better_suffix(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .9, "bc": .71, "bd": .79, "be": .98},
                  ["8A", "9A", "8A", "8A", "8A"])
    a, b, c, d, e = tracks.values()
    result = verified.propose_transition_repair(make_set(a, b, c), 1, "replace", [d, e])
    assert result.tracks == (a, b, e)


def test_higher_mean_wins_for_same_order(monkeypatch):
    tracks = _pool(monkeypatch, {
        "ab": [(200., 150., .86), (200., 30., .78)],
        "bc": [(120., 30., .95), (260., 30., .86)]})
    result = _generate(tracks, "abc")
    assert [r.compatibility_score for r in result.recommendations] == [78, 95]


def test_higher_mean_wins_also_after_another_order_was_found(monkeypatch):
    tracks = _pool(monkeypatch, {
        "ab": [(200., 40., .85)], "bc": [(200., 40., .85)],
        "de": [(200., 150., .86), (200., 30., .78)],
        "ef": [(120., 30., .95), (260., 30., .86)]})
    monkeypatch.setattr("hpg_core.pair_candidates._phrase_points_usable", lambda _: True)
    tracks["b"].camelotCode = tracks["e"].camelotCode = "9A"
    result = _generate(tracks, "abc", previous_songs=())
    assert [r.compatibility_score for r in result.recommendations] == [78, 95]


def test_old_fault_in_retained_suffix_does_not_block_repair(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .8, "bc": .8, "cd": .9, "de": .9, "af": .95, "fc": .95},
                  ["8A", "2B", "8A", "8A", "8A", "9A"])
    a, b, c, d, e, f = tracks.values()
    result = verified.propose_transition_repair(make_set(a, b, c, d, e), 0, "replace", [f])
    assert result.tracks == (a, f, c, d, e)
    assert result.key_violations == 1


def test_local_ceiling_counts_only_directed_prefiltered_pairs(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .8, "bc": .8, "cd": .9, "de": .9},
                  ["8A", "9A", "2B", "8A", "8A"])
    tracks["d"].bpm = 170
    tracks["e"].detected_genre = tracks["e"].genre = "Techno"
    scores = {(0, 1): 86, (1, 0): 91}
    ceiling = verified.pair_ceiling(list(tracks.values()), {}, 2., "Harmonic Flow",
                                    lambda a, b: scores.pop((a, b)))
    assert not scores and ceiling == 91


def test_key_note_and_mode_also_work_without_camelot_field(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .91, "bc": .91}, [""] * 3)
    for track in tracks.values():
        track.keyNote, track.keyMode = "F", "Minor"
    result = _generate(tracks, "abc", keep_all=True)
    assert result.key_violations == 1 and result.unknown_keys == 0
    with pytest.raises(ValueError, match="Tonart"):
        _generate(tracks, "abc", previous_songs=())


def test_one_song_finishes_after_first_eligible_winner(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .91, "bc": .91}, ["8A"] * 3)
    result = _generate(tracks, "a", previous_songs=())
    assert result.lists_compared == 1 and result.pairs_evaluated == 0


def test_zero_length_means_all_even_if_fixed_history_was_supplied(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .9, "bc": .9}, ["8A"] * 3)
    result = _generate(tracks, "", previous_songs=())
    assert result.tracks == tuple(tracks.values())
    assert result.key_violations == 1


def test_all_collapses_same_pcm_but_explicit_reorder_preserves_files(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .9, "bc": .9, "ac": .9}, ["8A", "9A", "8A"])
    tracks["a"]._pcm_identity = tracks["c"]._pcm_identity = "12" * 32
    tracks["c"].downbeat_confidence = .5
    tracks["a"].downbeat_confidence = .9
    assert _generate(tracks, "").tracks == (tracks["a"], tracks["b"])
    retained = _generate(tracks, "abc", keep_all=True)
    assert {t.fileName for t in retained.tracks} == set("abc")


def test_verified_reorder_keeps_each_occurrence_of_the_same_file(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .9, "ba": .9}, ["8A", "9A"])
    tracks["c"] = tracks["a"]
    retained = _generate(tracks, "abc", keep_all=True)
    assert retained.tracks == (tracks["a"], tracks["b"], tracks["a"])
    assert len({o.occurrence_id for o in retained.occurrences}) == 3


def test_removed_song_stays_blocked_after_its_bridge_copy_disappears(monkeypatch, rendered):
    tracks = pool(monkeypatch, {"ab": .9, "bc": .9, "ad": .9, "dc": .9,
                                "ae": .9, "ec": .9, "af": .9, "fc": .9},
                  ["8A", "9A"] * 3)
    a, b, c, d, bridge, alias = tracks.values()
    bridge.artist = b.artist = "DJ"
    bridge.title = b.title = "Song"
    bridge._pcm_identity = alias._pcm_identity = "ca" * 32
    changed, _, removed = replace_positions(make_set(a, b, c), {1}, [d, bridge])
    with pytest.raises(ValueError, match="weitere Titel"):
        replace_positions(changed, {1}, [alias], excluded=removed)


@pytest.mark.parametrize("action", ["insert", "positions"])
def test_copy_of_set_member_cannot_return_with_different_tags(monkeypatch, rendered, action):
    tracks = pool(monkeypatch, {"ab": .85, "bc": .85, "ad": .99, "dc": .99,
                                "ae": .8, "ec": .8, "ac": .85},
                  ["8A", "9A", "8A", "9A", "9A"])
    a, b, c, duplicate, other = tracks.values()
    a._pcm_identity = duplicate._pcm_identity = "ab" * 32
    if action == "positions":
        result = replace_positions(make_set(a, b, c), {1}, [duplicate, other])[0]
    else:
        result = verified.propose_transition_repair(make_set(a, c), 0, action, [duplicate, other])
    assert result.tracks == (a, other, c)


@pytest.mark.parametrize("invalid", [False, True])
def test_zero_length_empty_pool_preserves_bpm_counts_without_rendering(monkeypatch, invalid):
    monkeypatch.setattr(verified, "_render_session", lambda *_: pytest.fail("Renderer gestartet"))
    tracks = pool(monkeypatch, {"ab": .9}, ["8A", "9A"]) if invalid else {}
    for track in tracks.values():
        track.bpm = 0
    result = _generate(tracks, "", render_audio=True)
    assert not result.tracks
    assert result.graph_stats.invalid_bpm_excluded == len(tracks)


def test_render_pool_lowers_child_priority_only(monkeypatch):
    from unittest.mock import Mock
    from hpg_core import parallel_analyzer

    lower = Mock()
    monkeypatch.setattr(parallel_analyzer, "_lower_own_priority", lower)
    pool = Mock(return_value=Mock(_processes={}))
    monkeypatch.setattr(verified, "ProcessPoolExecutor", pool)
    with verified._render_session(False, None):
        pool.assert_not_called()
    with verified._render_session(True, None, workers=8):
        pool.assert_called_once_with(max_workers=4, initializer=lower)
    lower.assert_not_called()


@pytest.mark.parametrize("workers", [1, 4])
def test_render_session_overlaps_only_requested_lookahead(monkeypatch, tmp_path, workers):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from hpg_core import app_workers
    from hpg_core.transition_spec import TransitionClipSpec

    # Der Thread-Ersatz darf die Priorität des Testprozesses nicht ändern.
    monkeypatch.setattr("hpg_core.parallel_analyzer._lower_own_priority", lambda: None)
    monkeypatch.setattr(verified, "ProcessPoolExecutor", ThreadPoolExecutor)
    files = [tmp_path / f"{i}.wav" for i in range(5)]
    for file in files:
        file.touch()
    specs = [TransitionClipSpec(str(a), str(b), i+1., 1., 2.) for i, (a, b) in enumerate(zip(files, files[1:]))]
    rendezvous = Barrier(workers, timeout=3.)
    started = []

    def worker(args):
        spec, path, diagnostics = args
        assert diagnostics
        started.append((spec.mix_out_sec, path))
        rendezvous.wait()
        if spec.mix_out_sec == 2:
            raise verified.TransitionRejectedError("Referenz-Kickphase (Deck B)")
        from pathlib import Path
        Path(path).write_bytes(bytes([int(spec.mix_out_sec)]))
        return {"path": path, "diagnostics": {"value": spec.mix_out_sec}}

    monkeypatch.setattr(app_workers, "_render_clip_subprocess_wrapper", worker)
    target = tmp_path / "test.wav"
    with verified._render_session(True, None, workers=workers) as render:
        for i, spec in enumerate(specs):
            render.upcoming = iter(specs[i+1:])
            if i == 1:
                with pytest.raises(verified.TransitionRejectedError, match="Deck B"):
                    render(spec, str(target))
            else:
                assert render(spec, str(target))["diagnostics"]["value"] == i+1
                assert target.read_bytes() == bytes([i+1])
    assert len(started) == 4
    assert set(tmp_path.iterdir()) == {*files, target}


@pytest.mark.parametrize("error", ["cancel", "timeout", "crash", "missing"])
def test_render_session_releases_every_slot_on_error(monkeypatch, tmp_path, error):
    from concurrent.futures import Future
    from concurrent.futures.process import BrokenProcessPool
    from types import SimpleNamespace
    from hpg_core.transition_spec import TransitionClipSpec

    file = tmp_path / "source.wav"
    if error != "missing":
        file.touch()
    specs = [TransitionClipSpec(str(file), str(file), i+1., 0., 2.) for i in range(4)]
    events, clock = [], [0.]

    class Pool:
        def __init__(self, max_workers, *, initializer):
            assert max_workers == 4
        def submit(self, worker, args):
            events.append("submit")
            future = Future()
            if error == "crash":
                future.set_exception(BrokenProcessPool("abgestürzt"))
            return future
        def shutdown(self, **kwargs):
            events.append("shutdown")

    def cancel():
        if error == "timeout" and events:
            clock[0] += 61.
        return error == "cancel" and bool(events)

    monkeypatch.setattr(verified, "ProcessPoolExecutor", Pool)
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    expected = dict(cancel=InterruptedError, timeout=TimeoutError, crash=BrokenProcessPool,
                    missing=verified.TransitionSourceError)
    with pytest.raises(expected[error]):
        with verified._render_session(True, cancel, workers=4) as render:
            render.upcoming = iter(specs[1:])
            render(specs[0], str(tmp_path/"test.wav"))
    assert events[-1] == "shutdown"
    assert events.count("submit") <= 4
    if error == "missing":
        assert events == ["shutdown"]
    assert list(tmp_path.iterdir()) == ([file] if file.exists() else [])


def test_network_prepares_only_open_edges_in_plan_order(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    tracks = pool(monkeypatch, {"ab": .78, "bc": .79, "cd": .80, "ef": .92, "fg": .92, "gh": .92,
                                "ij": .89, "jk": .89, "kl": .89}, ["8A", "9A"] * 6)
    session = SimpleNamespace(workers=4, upcoming=iter(()))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext(session))
    monkeypatch.setattr(verified, "beam_orders", lambda *a, **kw: iter([(4, 5, 6, 7), (8, 9, 10, 11)]))
    visits = {}

    def render(r, p, plan, first, second):
        visits[first.fileName] = [s.track_a_path for s in session.upcoming]
        return True, {}

    monkeypatch.setattr(verified, "_render_with_evidence", render)
    result = _generate(tracks, "abcd", render_audio=True, previous_songs=())
    assert [t.fileName for t in result.tracks] == list("efgh")
    assert visits["e"] == [tracks[k].filePath for k in "fg"]
    assert visits["f"] == [tracks["g"].filePath]
    assert not visits["g"]


@pytest.mark.parametrize("state", ["queued", "running", "finished"])
def test_overdue_prefetch_only_times_out_when_requested(monkeypatch, tmp_path, state):
    from concurrent.futures import Future
    from types import SimpleNamespace
    from hpg_core.transition_spec import TransitionClipSpec

    source = tmp_path / "source.wav"
    source.touch()
    first, slow, other = [TransitionClipSpec(str(source), str(source), i, 0., 2.) for i in (1., 2., 3.)]
    clock = [0.]
    delayed = Future()

    class Pool:
        def __init__(self, max_workers, *, initializer):
            assert max_workers == 2

        def submit(self, worker, args):
            if args[0] == slow:
                return delayed
            done = Future()
            done.set_result(args[0])
            return done

        def shutdown(self, **kwargs):
            delayed.cancel()

    monkeypatch.setattr(verified, "ProcessPoolExecutor", Pool)
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    target = str(tmp_path / "out.wav")
    with verified._render_session(True, None, workers=2) as render:
        render.upcoming = iter([slow])
        assert render(first, target) == first
        if state != "queued":
            assert delayed.set_running_or_notify_cancel()
        clock[0] = 60.1
        if state == "finished":
            delayed.set_result(slow)
        assert render(other, target) == other
        assert delayed.cancelled() == (state == "queued")
        with pytest.raises(TimeoutError, match="Zeitlimit"):
            render(slow, target)


@pytest.mark.parametrize("side", [0, 1])
def test_prefetch_validates_both_sources_and_limits_the_horizon(monkeypatch, tmp_path, side):
    from concurrent.futures import Future
    from pathlib import Path
    from hpg_core.transition_spec import TransitionClipSpec

    files = [tmp_path / str(i) for i in range(7)]
    for file in files:
        file.touch()
    specs = [TransitionClipSpec(str(a), str(b), i+1., 1., 2.) for i, (a, b) in enumerate(zip(files, files[1:]))]
    started = []

    class Pool:
        def __init__(self, max_workers, *, initializer):
            assert max_workers == 2
        def submit(self, worker, args):
            spec, destination, _ = args
            started.append(spec)
            Path(destination).touch()
            done = Future()
            done.set_result(None)
            return done
        def shutdown(self, **kwargs):
            pass

    monkeypatch.setattr(verified.os, "cpu_count", lambda: 4)
    monkeypatch.setattr(verified, "ProcessPoolExecutor", Pool)
    with verified._render_session(True, None) as render:
        render.upcoming = iter(specs[1:])
        render(specs[0], str(tmp_path / "test.wav"))
        assert started == specs[:2]
        render.upcoming = iter(specs[1:])
        render(specs[0], str(tmp_path / "test.wav"))
        assert started == [specs[0], specs[1], specs[0]]
        files[1 + side].write_bytes(b"changed")
        with pytest.raises(verified.TransitionSourceError, match="Quelle|quelle") as exc:
            render(specs[1], str(tmp_path / "test.wav"))
        from types import SimpleNamespace
        tracks = [SimpleNamespace(filePath=str(file)) for file in files[1:3]]
        assert verified._source_index(exc.value, *tracks) == side
