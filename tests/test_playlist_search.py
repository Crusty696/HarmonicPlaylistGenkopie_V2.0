"""Ganze Listen vergleichen, einschließlich der letzten Camelot-Grenze."""
from collections import Counter
from contextlib import nullcontext

import pytest

from hpg_core import pair_candidates, verified_playlist as verified
from hpg_core.playlist import STRATEGIES
from hpg_core.playlist_selection import select_tracks, song_key
from tests.test_paket1_rotation import _generate, _points, _pool
from tests.test_playlist_generation_result import _track


def pool(monkeypatch, scores, codes):
    tracks = _pool(monkeypatch, {pair: [(200., 30., score)] for pair, score in scores.items()})
    monkeypatch.setattr(pair_candidates, "_phrase_points_usable", lambda t: True)
    for track, code in zip(tracks.values(), codes, strict=True):
        track.camelotCode = code
    return tracks


def test_later_seed_beats_first_complete_list(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .81, "bc": .79, "dc": .93, "ca": .91},
                  ["8A", "9A", "8A", "7A"])
    result = _generate(tracks, "abc", previous_songs=())
    assert _points(result)[0] == "dca"
    assert result.lists_compared >= 2
    assert 4 <= result.pairs_evaluated <= 12
    assert result.search_seconds >= 0 and result.search_end_reason


def test_list_score_is_the_plain_mean_of_its_transitions(monkeypatch):
    tracks = pool(monkeypatch, {"ab": 1., "bc": .70, "de": .84, "ef": .84},
                  ["8A", "9A", "8A"] * 2)
    assert _points(_generate(tracks, "def", previous_songs=()))[0] == "abc"


def test_quality_optimizes_whole_mix_chain_without_rotation(monkeypatch):
    tracks = _pool(monkeypatch, {
        "ab": [(200., 30., .71), (200., 60., .98)],
        "bc": [(200., 30., .77), (200., 60., .99)]})
    tracks["b"].camelotCode = "9A"
    assert _points(_generate(tracks, "abc"))[1] == [(200., 60.), (200., 60.)]


def test_optimize_jointly_when_best_first_mix_blocks_next_exit(monkeypatch):
    tracks = _pool(monkeypatch, {
        "ab": [(200., 30., .71), (200., 60., .88), (200., 150., .90)],
        "bc": [(145., 30., .99), (260., 30., .72)]})
    tracks["b"].camelotCode = "9A"
    assert _points(_generate(tracks, "abc"))[1] == [(200., 60.), (145., 30.)]


@pytest.mark.parametrize("score,winner", [(.90, "def"), (.89, "abc")])
def test_strategy_decides_only_between_equal_scores(monkeypatch, score, winner):
    tracks = pool(monkeypatch, {"ab": .9, "bc": .9, "de": score, "ef": score},
                  ["8A", "9A", "8A"] * 2)
    for track, energy in zip(tracks.values(), [80, 55, 20, 30, 60, 85]):
        track.energy = energy
    result = _generate(tracks, "abc", previous_songs=(), mode="Context Flow",
                       advanced_params={"energy_direction": "Build Up"})
    assert _points(result)[0] == winner and result.strategy_met is None


def test_same_artist_may_follow_directly(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .95, "ac": .80}, ["8A", "9A", "9A"])
    tracks["a"].artist = tracks["b"].artist = "Same Artist"
    assert _points(_generate(tracks, "ab", previous_songs=()))[0] == "ab"


@pytest.mark.parametrize("render_audio", [False, True])
def test_next_list_takes_only_new_songs_even_with_lower_scores(monkeypatch, render_audio):
    tracks = pool(monkeypatch, {"ab": .99, "bc": .99, "cd": .99, "de": .75, "ef": .75}, ["8A", "9A"] * 3)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (True, {}))
    previous = {song_key(tracks[name]) for name in "abc"}
    result = _generate(tracks, "abc", previous_songs=previous, render_audio=render_audio)
    assert _points(result)[0] == "def"


def test_next_list_reuses_up_to_half_when_the_new_songs_do_not_fit_together(monkeypatch):
    # D, E, F und G sind neu, zwischen ihnen gibt es aber keine Kette aus vier Titeln.
    tracks = pool(monkeypatch, {"ad": .9, "de": .9, "eb": .9, "fg": .9, "ab": .99, "bc": .99},
                  ["8A", "9A"] * 3 + ["8A"])
    previous = {song_key(tracks[name]) for name in "abc"}
    result = _generate(tracks, "abcd", previous_songs=previous)
    assert _points(result)[0] == "debc"


@pytest.mark.parametrize("render_audio", [False, True])
@pytest.mark.parametrize("old,elapsed", [("abe", 0.), ("ab", .61)])
def test_fallback_takes_as_few_old_songs_as_possible(monkeypatch, render_audio, old, elapsed):
    import time

    tracks = pool(monkeypatch, {"ab": .99, "bc": .99, "cd": .99, "de": .80, "ef": .80, "fg": .75},
                  ["8A", "9A"] * 3 + ["8A"])
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (True, {}))
    started = time.monotonic() - elapsed * verified.search_time_limit(4)
    result = _generate(tracks, "abcd", previous_songs={song_key(tracks[n]) for n in old},
                       render_audio=render_audio, started=started, only_new=True)
    assert _points(result)[0] == "cdef"


def test_insert_uses_an_old_song_only_when_no_new_one_fits(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .80, "ae": .80, "eb": .80, "ad": .99, "db": .99},
                  ["8A", "9A", "2B", "8A"])
    base = _generate({n: tracks[n] for n in "ab"}, "ab")
    previous = {song_key(tracks["e"])}
    result = verified.propose_transition_repair(base, 0, "insert", list(tracks.values()), previous=previous)
    assert _points(result)[0] == "aeb"
    tracks["d"].camelotCode = "8A"
    result = verified.propose_transition_repair(base, 0, "insert", list(tracks.values()), previous=previous)
    assert _points(result)[0] == "adb"


@pytest.mark.parametrize("key,expected", [("2B", "abe"), ("8A", "abd")])
def test_exchange_uses_an_old_song_only_when_no_new_one_fits(monkeypatch, tmp_path, key, expected):
    from hpg_core.playlist_replacement import replace_positions

    tracks = pool(monkeypatch, {"ab": .90, "bc": .90, "bd": .80, "be": .85},
                  ["8A", "9A", "8A", key, "8A"])
    for name, track in tracks.items():
        track.filePath = str(tmp_path / f"{name}.wav")
        (tmp_path / f"{name}.wav").write_bytes(b"x")
    base = _generate({n: tracks[n] for n in "abc"}, "abc")
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext(object()))
    monkeypatch.setattr(verified, "_render_with_evidence",
                        lambda *_: (True, {"source_proof_status": "source_and_pcm_bound"}))
    monkeypatch.setattr(verified, "_assert_current_observations", lambda *_: None)
    result, *_ = replace_positions(base, {2}, list(tracks.values()), previous={song_key(tracks["e"])})
    assert _points(result)[0] == expected


@pytest.mark.parametrize("options", [{"target_energy": 55}, {"energy_direction": "Build Up"}])
def test_unknown_playing_time_matters_only_for_a_peak(options):
    from hpg_core.playlist_search import strategy_fit

    tracks = [_track("a"), _track("b")]
    tracks[0].duration = 0.
    assert strategy_fit(tracks, "Context Flow", options).met is None
    assert strategy_fit(tracks, "Context Flow", {}).met is False


@pytest.mark.parametrize("mode", ["Harmonic Flow", "Energy Wave", "Consistent"])
def test_no_success_is_claimed_without_a_given_limit(mode):
    from hpg_core.playlist_search import strategy_fit

    assert strategy_fit([_track("a")], mode, {}).met is None
    assert strategy_fit([_track("a"), _track("b")], "Harmonic Flow", {}).met is None


def test_impossible_key_distribution_fails_before_rendering(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .9, "bc": .9}, ["8A"] * 3)
    monkeypatch.setattr(verified, "_render_session", lambda *_: pytest.fail("Renderer gestartet"))
    with pytest.raises(ValueError, match="Tonart"):
        _generate(tracks, "abc", previous_songs=())


def test_no_crossing_between_genre_worlds(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .99, "ac": .81}, ["8A", "8A", "9A"])
    tracks["b"].genre = tracks["b"].detected_genre = "Techno"
    assert _points(_generate(tracks, "ab", previous_songs=()))[0] == "ac"


def test_larger_pool_restarts_and_reuses_rankings(monkeypatch):
    names = "abcdefghijklmnopqrstuvwxyz012345"
    scores = {a + b: .96 if a in "z012345" else .78 for a in names for b in names if a != b}
    tracks = pool(monkeypatch, scores, ["8A", "9A"] * 16)
    calls = []
    rank = verified._rank_fixed_boundaries
    def count(pair, *args, **kwargs):
        calls.append(tuple(item.track.fileName for item in pair))
        return rank(pair, *args, **kwargs)
    monkeypatch.setattr(verified, "_rank_fixed_boundaries", count)
    result = _generate(tracks, "ab", previous_songs=())
    assert result.recommendations[0].compatibility_score == 96
    assert result.lists_compared > 20
    assert result.pairs_evaluated == len(set(calls)) == len(calls)


def test_search_keeps_only_winning_proofs(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .75, "bc": .87, "cd": .99}, ["8A", "9A"] * 2)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda r, p, plan, a, b:
                        (b.fileName != "d", {"pair": a.fileName + b.fileName}))
    observations = []
    result = _generate(tracks, "ab", previous_songs=(), render_audio=True,
                       audio_diagnostics=observations)
    assert _points(result)[0] == "bc"
    assert observations == [{"pair": "bc"}]


@pytest.mark.parametrize("mode", STRATEGIES)
def test_no_third_equal_key_even_at_the_end(monkeypatch, mode):
    tracks = pool(monkeypatch, {"ab": .9, "bc": .99, "bd": .75}, ["8A"] * 3 + ["9A"])
    result = _generate(tracks, "abc", previous_songs=(), mode=mode)
    assert _points(result)[0] == "abd"
    assert result.key_violations == 0


def test_no_incompatible_fallback_and_experimental_switch(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .9}, ["8A", "12A"])
    def generate(experimental):
        return verified.generate_verified_set(list(tracks.values()), 2, 2.,
            {"allow_experimental": experimental}, {}, None, previous_songs=(), render_audio=False)
    assert _points(generate(True))[0] == "ab"
    with pytest.raises(ValueError, match="Tonart"):
        generate(False)


def test_unknown_keys_break_a_run_and_are_counted(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .9, "bc": .9, "cd": .9}, ["8A", "", "?", "8A"])
    result = _generate(tracks, "abcd", previous_songs=())
    assert result.unknown_keys == 2 and result.key_violations == 0


@pytest.mark.parametrize("keep_all", [True, False])
def test_keep_membership_minimizes_and_reports_violations(monkeypatch, keep_all):
    tracks = pool(monkeypatch, {"ab": .9, "bc": .9, "cd": .9, "ad": .8, "db": .8},
                  ["8A", "8A", "8A", "9A"])
    result = _generate(tracks, "abcd", keep_all=keep_all)
    assert _points(result)[0] == "adbc"
    assert result.key_violations == 0
    tracks["d"].camelotCode = "8A"
    result = _generate(tracks, "abcd", keep_all=keep_all)
    assert len(result.tracks) == 4 and result.key_violations == 2


def test_no_twelve_track_cutoff():
    tracks = [_track(str(i)) for i in range(15)]
    class First:
        def choices(self, population, **kwargs):
            return population[:1]
    chosen, _ = select_tracks(tracks, 2, rng=First(),
                              compatibility=lambda a, b: 80 if b == tracks[-1] else 100,
                              transition_score=lambda a, b: 98 if b == tracks[-1] else 75)
    assert chosen == [tracks[0], tracks[-1]]


def test_linear_total_budget():
    assert [verified.search_time_limit(n) for n in (2, 15, 30, 60)] == [40, 300, 600, 1200]


def test_timeline_marks_real_maximum_even_far_from_target():
    from hpg_core.set_timeline import compute_set_timeline

    tracks = [_track(name) for name in "abc"]
    for track, energy in zip(tracks, [91, 10, 90]):
        track.energy = energy
    timeline = compute_set_timeline(tracks, peak_position_pct=.70)
    assert timeline.entries[0].is_peak


def test_single_track_has_no_energy_peak():
    from hpg_core.playlist_search import strategy_fit

    assert not strategy_fit([_track("a")], "Peak-Time", {}).met


def test_missing_duration_preserves_small_pool_and_reports_unmeasurable_peak():
    from hpg_core.playlist import _sort_peak_time
    from hpg_core.playlist_search import strategy_fit

    tracks = [_track("a"), _track("b")]
    tracks[0].duration = 0
    ordered = _sort_peak_time(tracks, 2.)
    assert set(map(id, ordered)) == set(map(id, tracks))
    fit = strategy_fit(ordered, "Peak-Time", {})
    assert not fit.met and "Spielzeit" in fit.reason


@pytest.mark.parametrize("peak,met", [(65, True), (75, True), (76, False), (64, False)])
def test_peak_uses_elapsed_time_and_real_mix_points(monkeypatch, peak, met):
    tracks = pool(monkeypatch, {"ab": .9, "bc": .9}, ["8A", "9A", "8A"])
    # 200 + (200 - 30) + (duration_c - 30) seconds. C starts at exactly 70%.
    tracks["c"].duration = 370 / .70 - 370 + 30
    tracks["c"].energy = 95
    result = _generate(tracks, "abc", mode="Peak-Time", previous_songs=(),
                       advanced_params={"peak_position": peak})
    assert result.strategy_met is met
    assert "70" in result.strategy_reason


@pytest.mark.parametrize("mode,options,energies,reason", [
    ("Energy Wave", {}, [50, 60, 40, 80, 20], "4 von 4"),
    ("Energy Wave", {}, [10, 20, 30, 40, 50], "2 von 4"),
    ("Context Flow", {"energy_direction": "Build Up"}, [20, 40, 60], "0 Gegenbewegungen"),
    ("Context Flow", {"energy_direction": "Cool Down"}, [20, 40, 60], "2 Gegenbewegungen"),
    ("Context Flow", {"target_energy": 50}, [50, 50, 50], "0.0 Punkte"),
    ("Genre Flow", {}, [50, 50, 50], "3 Blöcke"),
])
def test_strategy_without_a_given_limit_is_described_not_judged(monkeypatch, mode, options, energies, reason):
    names = "abcde"[:len(energies)]
    tracks = pool(monkeypatch, {a+b: .91 for a, b in zip(names, names[1:])},
                  (["8A", "9A"] * 3)[:len(names)])
    for track, energy in zip(tracks.values(), energies):
        track.energy = energy
    if mode == "Genre Flow":
        tracks["b"].detected_genre = "Progressive Psytrance"
    result = _generate(tracks, names, mode=mode, previous_songs=(), advanced_params=options)
    assert result.strategy_met is None and reason in result.strategy_reason


def test_after_first_verified_list_budget_preserves_winner_and_cancel_wins(monkeypatch):
    from types import SimpleNamespace

    tracks = pool(monkeypatch, {"ab": .75, "bc": .87}, ["8A", "9A", "8A"])
    clock = [0.]
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())

    def render(r, p, plan, a, b):
        if b.fileName == "c":
            clock[0] = 40.
        return True, {}

    monkeypatch.setattr(verified, "_render_with_evidence", render)
    def run(cancel):
        return verified.generate_verified_set(list(tracks.values()), 2, 2., {}, {}, cancel,
            preferred=list(tracks.values())[:2], previous_songs=())

    result = run(None)
    assert _points(result)[0] == "ab" and "zeitlimit" in result.search_end_reason.lower()
    clock[0] = 0.
    with pytest.raises(InterruptedError):
        run(lambda: clock[0] >= 40.)


def test_network_finds_best_late_chain_before_spending_budget_on_audio(monkeypatch):
    from types import SimpleNamespace

    names = "abcdefghijklmnopqr"
    scores = {a+b: (.99 if a+b in ("pq", "qr") else .75)
              for a, b in zip(names, names[1:])}
    tracks = pool(monkeypatch, scores, ["8A", "9A"] * 9)
    clock, heard = [0.], []
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())

    def render(r, p, plan, a, b):
        heard.append(a.fileName + b.fileName)
        clock[0] += 10.
        return True, {"edge": heard[-1]}

    monkeypatch.setattr(verified, "_render_with_evidence", render)
    result = _generate(tracks, "abc", previous_songs=(), render_audio=True)
    assert _points(result)[0] == "pqr"
    assert len(heard) <= 4
    assert result.lists_compared >= 16


@pytest.mark.parametrize("mode", ["Context Flow", "Harmonic Flow"])
def test_large_library_gives_every_track_the_same_chance(monkeypatch, mode):
    from types import SimpleNamespace

    # Kein Titel wird wegen seines Tempos oder seiner Nachbarn bevorzugt.
    names = [chr(0x4e00+i) for i in range(1200)]
    scores = {a+b: .91 for a, b in zip(names, names[1:])}
    tracks = pool(monkeypatch, scores, ["8A", "9A"] * 600)
    for i, track in enumerate(tracks.values()):
        track.energy = 90 if i < 300 else 60 + i % 4
        track.bpm = 140. if i >= 1196 else (139.6 if i % 2 else 140.4)
    clock = [0.]
    ranked = []
    rank = verified._rank_fixed_boundaries

    def timed(items, *args, **kwargs):
        clock[0] += .009
        ranked.append(tuple(t.ordinal for t in items))
        return rank(items, *args, **kwargs)

    class FirstNetwork(Exception):
        pass

    def examine(graph, *args, **kwargs):
        sources = Counter(a for a, _ in ranked)
        assert len(sources) >= 1199
        assert max(sources.values()) - min(sources.values()) <= 1
        raise FirstNetwork

    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_rank_fixed_boundaries", timed)
    monkeypatch.setattr(verified, "beam_orders", examine)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: pytest.fail("Ton vor Netzaufbau"))
    with pytest.raises(FirstNetwork):
        _generate(tracks, names[:4], previous_songs=(), mode=mode, render_audio=True)


@pytest.mark.parametrize("at_half_time, changes", [(True, 1), (False, 2), (True, 2)])
def test_early_network_reconnects_confirmed_prefix_instead_of_falling_back(monkeypatch, at_half_time, changes):
    from types import SimpleNamespace

    # Ein einfacher Tausch direkt nach Ablauf der halben Zeit oder eine
    # neue Kombination aus zwei Titeln retten den bestätigten Anfang.
    names = [chr(0x4e00+i) for i in range(62)]
    weak, strong = tuple(range(6)), tuple(range(6, 12))
    repaired = strong[:-changes] + (12, 13)[-changes:]
    scores = {names[a]+names[b]: rate for path, rate in (
        (weak, .74), (strong, .96), (repaired[-changes-1:], .91), (tuple(range(14, 62)), .71))
        for a,b in zip(path, path[1:])}
    scores[names[12]+names[13]] = .91
    tracks = pool(monkeypatch, scores, ["8A", "9A"] * 31)
    heard, clock = [], [0.]
    def render(r, p, plan, a, b):
        pair = names.index(a.fileName), names.index(b.fileName)
        heard.append(pair)
        clock[0] += 1.
        if pair == (11-changes, 12-changes):
            if at_half_time:
                clock[0] = verified.search_time_limit(6) / 2 + .01
            return False, {}
        return True, {}
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    monkeypatch.setattr(verified, "beam_orders", lambda *args, **kw: iter([strong]))
    result = _generate(tracks, names[:6], previous_songs=(), render_audio=True)
    assert _points(result)[0] == "".join(names[i] for i in repaired)
    expected = list(zip(repaired, repaired[1:]))
    expected.insert(5-changes, (11-changes, 12-changes))
    assert heard == expected


def test_unconfirmed_early_draft_still_counts_after_fallback(monkeypatch):
    names = [chr(0x4e00+i) for i in range(30)]
    scores = {a+b: .9 for a,b in zip(names[::2], names[1::2])}
    tracks = pool(monkeypatch, scores, ["8A", "9A"] * 15)
    for i, track in enumerate(tracks.values()):
        track.energy = 60 + i % 2
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    first_draft = iter([(0, 1)])
    monkeypatch.setattr(verified, "beam_orders", lambda *_a, **_k: first_draft)
    monkeypatch.setattr(verified, "_render_with_evidence",
                        lambda r, p, plan, a, b: (a.fileName != names[0], {}))
    result = _generate(tracks, names[:2], previous_songs=(), mode="Energy Wave", render_audio=True)
    assert result.tracks[0].fileName != names[0]
    assert result.lists_compared >= 2


def test_fallback_keeps_unchecked_network_offers(monkeypatch):
    from types import SimpleNamespace

    names = [chr(0x4e00+i) for i in range(62)]
    tracks = pool(monkeypatch, {a+b: .96 if 6 <= i < 11 else .74
                               for i, (a, b) in enumerate(zip(names, names[1:]))}, ["8A", "9A"] * 31)
    clock, heard = [0.], []
    def first_beam(*args, **kwargs):
        if not heard:
            yield tuple(range(6, 12))
            clock[0] = 61.
            args[-1]()
    def render(r, p, plan, a, b):
        clock[0] += 1.
        heard.append(a.fileName)
        return True, {}
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    monkeypatch.setattr(verified, "beam_orders", first_beam)
    result = _generate(tracks, names[:6], previous_songs=(), render_audio=True)
    assert heard[0] == names[0]
    assert _points(result)[0] == "".join(names[6:12])


def test_early_deck_a_hint_requires_same_window_and_unchanged_source(monkeypatch):
    from types import SimpleNamespace
    from hpg_core import transition_renderer
    from tests.test_dead_deck_a_windows import _spec

    source = [1]
    monkeypatch.setattr(transition_renderer, "_source_state", lambda path: (path, source[0]))
    monkeypatch.setattr(verified.TransitionClipSpec, "from_plan", lambda plan, a, b: _spec(
        track_b_path=b.filePath, crossfade_sec=plan.overlap))
    def fail(spec, dest):
        raise verified.ReferenceDeckABeatSyncError("A")
    render = verified._skip_dead_deck_a_windows(fail)
    with pytest.raises(verified.ReferenceDeckABeatSyncError):
        render(_spec(), "clip")
    a, b = SimpleNamespace(filePath="a.wav"), SimpleNamespace(filePath="other.wav")
    plan = SimpleNamespace(mix_out_a=300., overlap=27.)
    assert render.rejected(plan, a, b)
    plan.overlap = 14.
    assert not render.rejected(plan, a, b)
    plan.overlap = 27.
    source[0] += 1
    assert not render.rejected(plan, a, b)


def test_failed_top_network_pair_is_not_rendered_again_in_other_lists(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .71, "bc": .71, "de": .99, "ef": .99,
                                "eg": .98, "hi": .96, "ij": .96},
                  ["8A", "9A", "8A", "8A", "9A", "8A", "8A", "8A", "9A", "8A"])
    heard = []
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())

    def render(r, p, plan, a, b):
        heard.append(a.fileName + b.fileName)
        return heard[-1] != "de", {"edge": heard[-1]}

    monkeypatch.setattr(verified, "_render_with_evidence", render)
    evidence = []
    result = _generate(tracks, "abc", previous_songs=(), render_audio=True, audio_diagnostics=evidence)
    assert _points(result)[0] == "hij"
    assert heard.count("de") == 1 and "ef" not in heard and "eg" not in heard
    assert [row["edge"] for row in evidence] == ["hi", "ij"]


def test_network_preserves_song_quota_rotation_and_direction(monkeypatch):
    from hpg_core.playlist_selection import song_key

    tracks = pool(monkeypatch, {"ab": .76, "bc": .76, "de": .98, "ef": .98,
                                "gh": .97, "hi": .97, "jk": .96, "kl": .96,
                                "mn": .90, "no": .90}, ["8A", "9A", "8A"] * 5)
    tracks["k"].bpm += 1.
    old = {song_key(tracks[i]) for i in "de"}
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (True, {}))
    result = _generate(tracks, "abc", mode="Warm-Up", previous_songs=old,
                       render_audio=True, uses={"gh": 1})
    assert _points(result)[0] == "mno"


def test_network_retains_saved_mix_and_is_deterministic(monkeypatch):
    from tests.test_paket1_rotation import _choices

    tracks = _pool(monkeypatch, {"ab": [(200., 30., .82)], "bc": [(200., 30., .83)],
                                 "de": [(200., 30., .96), (200., 60., .81)],
                                 "ef": [(200., 30., .94)]})
    tracks["b"].camelotCode = tracks["e"].camelotCode = "9A"
    monkeypatch.setattr(pair_candidates, "_phrase_points_usable", lambda t: True)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (True, {}))
    def search():
        result = _generate(tracks, "abc", _choices(tracks, de=(200., 60.)),
                           previous_songs=(), render_audio=True)
        return _points(result), result.path_stats.saved_honored, result.lists_compared
    first = search()
    assert first == search()
    assert first[:2] == (("def", [(200., 60.), (200., 30.)]), 1)


@pytest.mark.parametrize("mode", ["Peak-Time", "Context Flow"])
@pytest.mark.parametrize("score", [.98, .82])
def test_network_prefers_80_percent_peak_using_actual_mix_times(monkeypatch, mode, score):
    from hpg_core.set_timeline import compute_set_timeline

    # Ungekürzt wären beide Spitzen bei 2/3 der Laufzeit. Mit den Mixpunkten
    # liegt C bei 370/640, F dagegen bei (215 + 215 - 30) / (400 + 300 - 200).
    tracks = _pool(monkeypatch, {"ab": [(200., 30., .98)], "bc": [(200., 30., .98)],
                                 "de": [(215., 30., score)], "ef": [(215., 200., score)]})
    tracks["b"].camelotCode = tracks["e"].camelotCode = "9A"
    tracks["c"].energy = tracks["f"].energy = 95
    monkeypatch.setattr(pair_candidates, "_phrase_points_usable", lambda t: True)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (True, {}))
    result = _generate(tracks, "abc", previous_songs=(), mode=mode, render_audio=True,
                       advanced_params={"peak_position": 80})
    assert _points(result)[0] == "def"
    assert result.strategy_met and "80.0%" in result.strategy_reason
    timeline = compute_set_timeline(result.tracks, peak_position_pct=.8,
                                    transition_plans=[r.plan for r in result.recommendations])
    assert timeline.peak_position_minutes / timeline.total_duration_minutes == pytest.approx(.8)


def test_network_repairs_failed_wave_before_spending_budget_on_one_pair(monkeypatch):
    from types import SimpleNamespace

    tracks = _pool(monkeypatch, {
        "ab": [(200., 30., .75)], "bc": [(200., 30., .75)], "cd": [(200., 30., .75)],
        "ef": [(200., 30., .99)], "fg": [(200., 30., .99)], "gi": [(200., 30., .92)],
        "gh": [(200., 30.+5*i, .99-.001*i) for i in range(20)]})
    for i, (track, energy) in enumerate(zip(tracks.values(), [60, 60, 53, 78, 60, 65, 53, 78, 78])):
        track.energy, track.camelotCode = energy, ("8A", "9A")[i % 2]
    monkeypatch.setattr(pair_candidates, "_phrase_points_usable", lambda t: True)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    clock, heard, evidence = [0.], [], []
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def render(r, p, plan, a, b):
        clock[0] += 5.
        heard.append(a.fileName + b.fileName)
        return heard[-1] != "gh", {"edge": heard[-1]}

    monkeypatch.setattr(verified, "_render_with_evidence", render)
    result = _generate(tracks, "abcd", mode="Energy Wave", previous_songs=(),
                       render_audio=True, audio_diagnostics=evidence)
    assert _points(result)[0] == "efgi"
    assert heard.count("ef") == heard.count("fg") == 1
    assert [e["edge"] for e in evidence] == ["ef", "fg", "gi"]


@pytest.mark.parametrize("mode", ["Context Flow", "Peak-Time"])
def test_network_restores_peak_after_audio_changes_mix_point(monkeypatch, mode):
    tracks = _pool(monkeypatch, {
        "ab": [(200., 30., .75)], "bc": [(200., 30., .75)], "de": [(200., 30., .99)],
        "ef": [(200., 141., .99), (200., 200., .97), (200., 135., .90)]})
    tracks["b"].camelotCode = tracks["e"].camelotCode = "9A"
    tracks["c"].energy = tracks["f"].energy = 95
    monkeypatch.setattr(pair_candidates, "_phrase_points_usable", lambda t: True)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    heard = []
    def render(r, p, plan, a, b):
        heard.append((a.fileName + b.fileName, plan.mix_in_b))
        return heard[-1] != ("ef", 141.), {"entry": plan.mix_in_b}
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    result = _generate(tracks, "abc", mode=mode, previous_songs=(), render_audio=True)
    assert _points(result) == ("def", [(200., 30.), (200., 135.)])
    assert result.strategy_met and heard.count(("de", 30.)) == 1


def test_seed_can_reach_peak_by_changing_only_its_last_mix(monkeypatch):
    tracks = _pool(monkeypatch, {"ab": [(200., 30., .99)],
                                 "bc": [(200., 30., .99), (200., 135., .90)]})
    tracks["b"].camelotCode = "9A"
    tracks["c"].energy = 95
    monkeypatch.setattr(pair_candidates, "_phrase_points_usable", lambda t: True)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (True, {}))
    result = _generate(tracks, "abc", mode="Context Flow", previous_songs=(), render_audio=True)
    assert result.strategy_met
    assert _points(result)[1][-1] == (200., 135.)


def test_seed_with_many_rejected_peak_changes_yields_to_next_list(monkeypatch):
    from types import SimpleNamespace

    tracks = _pool(monkeypatch, {"ab": [(200., 30., .99)],
                                 "bc": [(200., 30., .99)] + [(200., 130.+i, .98-.001*i) for i in range(20)],
                                 "de": [(200., 30., .89)], "ef": [(200., 135., .89)]})
    tracks["b"].camelotCode = tracks["e"].camelotCode = "9A"
    tracks["c"].energy = tracks["f"].energy = 95
    clock = [0.]
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(pair_candidates, "_phrase_points_usable", lambda t: True)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    def render(r, p, plan, a, b):
        clock[0] += 6.
        return b.fileName != "c" or plan.mix_in_b == 30., {}
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    result = _generate(tracks, "abc", mode="Context Flow", previous_songs=(), render_audio=True)
    assert result.strategy_met and _points(result)[0] == "def"


def test_different_peak_curves_choose_different_sets_from_one_pool(monkeypatch):
    tracks = pool(monkeypatch, {p: .90 for p in ("ab", "bc", "cd", "ef", "fg", "gh")},
                  ["8A", "9A"] * 4)
    for track, energy, bpm in zip(tracks.values(), [30, 50, 70, 85, 50, 52, 61, 85],
                                  [141, 140, 139, 138, 138, 138.5, 140, 141]):
        track.energy, track.bpm = energy, bpm
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (True, {}))
    def run(mode):
        result = _generate(tracks, "abcd", mode=mode, previous_songs=(), render_audio=True)
        assert result.strategy_met
        return _points(result)[0]
    assert run("Context Flow") == "abcd"
    assert run("Peak-Time") == "efgh"


@pytest.mark.parametrize("mode", ["Context Flow", "Genre Flow"])
def test_genre_weight_changes_fit_and_switch_disables_it(mode):
    from hpg_core.playlist_search import strategy_fit

    tracks = [_track(n) for n in "abcd"]
    for t, energy in zip(tracks, [30, 50, 85, 65]):
        t.energy = energy
    def value(weight, enabled=True):
        return strategy_fit(tracks, mode, {"genre_weight": weight, "genre_mixing": enabled,
                                            "peak_position": 50}).value
    assert value(.1) != value(.9)
    assert value(.1, False) == value(.9, False) == value(0.)


def test_direction_changes_context_curve_and_fixed_energy_overrides_it():
    from hpg_core.playlist_search import strategy_fit

    tracks = [_track(n) for n in "abcd"]
    for t, energy in zip(tracks, [30, 45, 60, 75]):
        t.energy = energy
    def fit(direction, target=None):
        return strategy_fit(tracks, "Context Flow", {"energy_direction": direction, "target_energy": target})
    assert fit("Build Up").met is None and fit("Build Up").value > fit("Cool Down").value
    assert fit("Build Up", 50) == fit("Cool Down", 50)
    assert fit("Build Up", 50) != fit("Build Up", 80)
    before = fit("Build Up").value
    tracks[1].duration *= 4
    assert fit("Build Up").value != before


def test_maintain_uses_library_mean_instead_of_first_track_or_selected_mean(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .85, "cd": .85, "ef": .85}, ["8A", "9A"] * 3)
    for track, energy in zip(tracks.values(), [30, 30, 60, 60, 90, 90]):
        track.energy = energy
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (True, {}))
    def run(target):
        return _generate(tracks, "ab", previous_songs=(), mode="Context Flow", render_audio=True,
                         advanced_params={"energy_direction": "Maintain", "target_energy": target})
    assert _points(run(None))[0] == "cd"
    assert _points(run(90))[0] == "ef"


def test_consistent_seed_balances_bpm_and_energy():
    from hpg_core.playlist_search import seed_order

    tracks = [_track(n) for n in "abc"]
    for t, bpm, energy in zip(tracks, [135, 140, 145], [60, 65, 55]):
        t.energy, t.bpm = energy, bpm
    def first():
        return seed_order(tracks, "Consistent", {}, {"last_exported": {}})[0].fileName
    assert first() == "b"
    tracks[0].bpm = tracks[2].bpm = 140.
    assert first() == "a"


def test_peak_seed_uses_normalized_tempo_and_energy():
    from hpg_core.playlist_search import seed_order

    tracks = [_track(n) for n in "abc"]
    for track, energy, bpm in zip(tracks, [40, 41, 90], [142, 140, 141]):
        track.energy, track.bpm = energy, bpm
    def first():
        return seed_order(tracks, "Peak-Time", {}, {"last_exported": {}})[0].fileName
    assert first() == "b"
    tracks[0].bpm = 140
    assert first() == "a"


def test_lowercase_auto_also_needs_a_peak():
    from hpg_core.playlist_search import strategy_fit

    track = _track("a")
    assert strategy_fit([track], "Context Flow", {"energy_direction": "auto"}) == strategy_fit(
        [track], "Context Flow", {"energy_direction": "Auto"})


@pytest.mark.parametrize("mode", ["Context Flow", "Genre Flow", "Peak-Time"])
def test_direct_worker_evaluates_same_settings_and_scores(monkeypatch, mode):
    from hpg_core import playlist_search
    from hpg_core.app_workers import PlaylistGenerationWorker

    tracks = pool(monkeypatch, {"ab": .89, "ba": .86}, ["8A", "9A"])
    tracks["b"].energy = 70
    observed = []
    original = playlist_search.strategy_fit
    def capture(sequence, strategy, settings, plans=None, scores=None):
        fit = original(sequence, strategy, settings, plans, scores)
        observed.append((settings, scores, fit))
        return fit
    monkeypatch.setattr(playlist_search, "strategy_fit", capture)
    params = {"energy_direction": "Maintain"} if mode == "Context Flow" else {}
    worker = PlaylistGenerationWorker(list(tracks.values()), mode=mode,
        advanced_params=params, scoring_context={}, candidate_choice_snapshot={},
        bpm_tolerance=2, verify_audio=False, selection_length=0)
    done, errors = [], []
    worker.generation_done.connect(done.append)
    worker.generation_failed.connect(errors.append)
    worker.run()
    assert not errors and len(done) == 1
    settings, scores, fit = observed[-1]
    if mode == "Context Flow":
        assert settings["pool_average"] == 65
    if mode == "Peak-Time":
        assert set(settings["peak_metrics"]) == {id(t) for t in done[0].tracks}
    assert scores and tuple(scores) == tuple(r.compatibility_score for r in done[0].recommendations)
    assert (done[0].strategy_met, done[0].strategy_reason) == (fit.met, fit.reason)


@pytest.mark.parametrize("mode", ["Energy Wave", "Context Flow", "Peak-Time"])
def test_first_audible_strategy_hit_precedes_half_budget(monkeypatch, mode):
    from types import SimpleNamespace

    names = [chr(0x4e00+i) for i in range(60)]
    wrong, right = names[:30], names[30:]
    scores = {a+b: rate for seq,rate in ((wrong,.75),(right,.90)) for a,b in zip(seq, seq[1:])}
    tracks = pool(monkeypatch, scores, ["8A", "9A"] * 30)
    for i, name in enumerate(right):
        tracks[name].energy = 60 + (i if i%2 else -i) if mode == "Energy Wave" else 60 + min(i, 42-i)
    clock, proof = [0.], []
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    def render(r, p, plan, a, b):
        clock[0] += 5.5
        if b.fileName == right[-1]:
            proof.append(clock[0])
        return True, {}
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    result = _generate(tracks, wrong, previous_songs=(), mode=mode, render_audio=True)
    assert result.strategy_met is not False and _points(result)[0] == "".join(right)
    assert proof and proof[0] <= 300.


def test_after_first_hit_better_list_precedes_smaller_changes_with_cached_audio(monkeypatch):
    from types import SimpleNamespace

    names = [chr(0x4e00+i) for i in range(30)]
    initial = (0, 1, 2, 3)
    neighbour = (0, 1, 4, 5)
    better = (6, 7, 8, 9)
    scores = {names[a]+names[b]: rate for path, rate in
              ((neighbour, .89), (initial, .87), (better, .92), (tuple(range(10, 30)), .71))
              for a, b in zip(path, path[1:])}
    tracks = pool(monkeypatch, scores, ["8A", "9A"] * 15)
    for path in (initial, neighbour, better):
        for i, energy in zip(path, [60, 65, 52, 80]):
            tracks[names[i]].energy = energy
    clock, heard = [0.], []
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    def render(r, p, plan, a, b):
        heard.append((a.fileName, b.fileName))
        clock[0] += 12.
        return True, {}
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    def beam(*args, **kwargs):
        yield from ([initial] if not heard else [neighbour, better])
    monkeypatch.setattr(verified, "beam_orders", beam)
    result = _generate(tracks, names[:4], previous_songs=(), mode="Energy Wave", render_audio=True)
    assert _points(result)[0] == "".join(names[i] for i in better)
    assert len(heard) == 6


@pytest.mark.parametrize("score,winner", [(.90, "efgh"), (.79, "abcd")])
def test_energy_wave_decides_only_between_equal_scores(monkeypatch, score, winner):
    tracks = pool(monkeypatch, {"ab": .90, "bc": .90, "cd": .90,
                                "ef": score, "fg": score, "gh": score},
                  ["8A", "9A"] * 4)
    for name, energy in zip("abcdefgh", (60, 60, 55, 78, 60, 65, 52, 80)):
        tracks[name].energy = energy
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (True, {}))
    result = _generate(tracks, "abcd", previous_songs=(), mode="Energy Wave", render_audio=True)
    assert _points(result)[0] == winner


def test_beam_protects_a_wave_when_a_louder_invalid_prefix_competes():
    from hpg_core.playlist_search import NetworkOption, beam_orders

    tracks = [_track(str(i)) for i in range(5)]
    for track, energy in zip(tracks, (60, 59, 65, 47, 85)):
        track.energy = energy
    high = (NetworkOption(200., 30., 16., "direct", .99, False),)
    valid = (NetworkOption(200., 30., 16., "direct", .99, False),)
    graph = [{1: high, 2: valid}, {3: high}, {3: valid}, {4: valid}, {}]
    paths = beam_orders(graph, tracks, [0], 4, [""]*5, [False]*5, 4, "Energy Wave", {},
                        300., set(), lambda *_: 0, lambda: None, width=1)
    assert list(paths) == [(0, 2, 3, 4)]


def test_beam_keeps_other_starts_and_tempos_when_one_prefix_dominates():
    from hpg_core.playlist_search import NetworkOption, beam_orders

    tracks = [_track(str(i)) for i in range(11)]
    for i, track in enumerate(tracks):
        track.bpm = 125. if i < 8 else 128.
    def edge(score):
        return (NetworkOption(200., 30., 16., "direct", score, False),)
    graph = [{1: edge(.99), 2: edge(.98)}, {3: edge(.71)}, {4: edge(.72)}, {}, {},
             {6: edge(.92)}, {7: edge(.99)}, {}, {9: edge(.90)}, {10: edge(.98)}, {}]
    paths = verified.beam_orders(graph, tracks, [0, 5, 8], 3, [""]*11, [False]*11, 3,
                                 "Harmonic Flow", {}, 300., set(), lambda *_: 0, lambda: None, width=2)
    assert {path[0] for path in paths} == {0, 5, 8}


def test_remaining_time_can_verify_one_changed_transition(monkeypatch):
    from types import SimpleNamespace

    tracks = pool(monkeypatch, {"ab": .94, "bc": .93, "cd": .74, "ce": .95},
                  ["8A", "9A", "8A", "9A", "9A"])
    clock, heard = [0.], []
    def render(r, p, plan, a, b):
        heard.append(a.fileName + b.fileName)
        clock[0] += 1.
        return True, {}
    def costly_beam(*args, **kwargs):
        # Vier Titel, Zeit für eine neue Blende, aber keine drei.
        clock[0] = 77.
        args[-1]()
        yield (0, 1, 2, 4)
    monkeypatch.setattr(verified, "beam_orders", costly_beam)
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    result = _generate(tracks, "abcd", previous_songs=(), render_audio=True)
    assert _points(result)[0] == "abce"
    assert heard == ["ab", "bc", "cd", "ce"]
    assert clock[0] < 80.


def test_audio_prefers_larger_gain_when_all_tempos_are_equally_open(monkeypatch):
    from types import SimpleNamespace

    tracks = pool(monkeypatch, {"ab": .72, "cd": .99, "ef": .98, "gh": .97, "ij": .96},
                  ["8A", "9A"] * 5)
    for name, track in tracks.items():
        track.bpm = 128. if name in "ij" else 125.
    heard, clock = [], [0.]
    def render(r, p, plan, a, b):
        heard.append(a.fileName + b.fileName)
        clock[0] += 1.
        return a.fileName in "ai", {}
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    result = _generate(tracks, "ab", previous_songs=(), render_audio=True)
    assert heard[:4] == ["ab", "cd", "ef", "gh"]
    assert _points(result)[0] == "ij"


def test_nearly_confirmed_chain_is_repaired_before_starting_unrelated_lists(monkeypatch):
    from types import SimpleNamespace

    # Nach einer ersten vollständigen Liste reichen 143 s für etwa 120 Prüfungen.
    # Vier disjunkte Folgen scheitern spät. Zwei Tausche retten den starken Pfad.
    names = [chr(0x4e00+i) for i in range(182)]
    initial, strong, *others = [tuple(range(i, i+30)) for i in range(0, 180, 30)]
    scores = {names[a]+names[b]: rate for path, rate in
              [(initial, .75), (strong, .99), *((p, .98) for p in others)]
              for a, b in zip(path, path[1:])}
    repaired = list(strong)
    for pos, replacement in ((18, 180), (22, 181)):
        scores[names[strong[pos-1]]+names[replacement]] = .94
        scores[names[replacement]+names[strong[pos+1]]] = .94
        repaired[pos] = replacement
    tracks = pool(monkeypatch, scores, ["8A", "9A"] * 90 + ["8A", "8A"])
    for i, name in enumerate(names):
        tracks[name].energy = 60 if i < 180 and i%30 == 0 else (70 if i < 180 and i%2 else 50)
        tracks[name].bpm = 128. if i in strong or i >= 180 else 125. + (i//30)%2
    # Zweite Hälfte ausschlagstärker als die erste.
    for path in [initial, strong, *others]:
        for i in path[15:]:
            tracks[names[i]].energy += 5 if i%2 else -5
    clock, heard = [0.], []
    failed = {(strong[i-1], strong[i]) for i in (18, 22)} | {(p[22], p[23]) for p in others}
    def render(r, p, plan, a, b):
        pair = names.index(a.fileName), names.index(b.fileName)
        heard.append(pair)
        clock[0] += 1.18
        return pair not in failed, {}
    def beam(*args, **kwargs):
        if not heard:
            yield initial
        else:
            clock[0] = max(clock[0], 456.875)
            yield strong
            yield from others
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    monkeypatch.setattr(verified, "beam_orders", beam)
    result = _generate(tracks, names[:30], previous_songs=(), mode="Energy Wave", render_audio=True)
    assert _points(result)[0] == "".join(names[i] for i in repaired)
    assert heard.index((181, strong[23])) < 29 + 35
    assert clock[0] < 600.


@pytest.mark.parametrize("length", [30, 100])
def test_fresh_full_improvement_precedes_polishing_a_weak_winner(monkeypatch, length):
    from types import SimpleNamespace

    names = [chr(0x4e00+i) for i in range(2*length+1)]
    initial = tuple(range(length))
    strong = tuple(range(length, 2*length))
    pos = 15 if length == 30 else length-1
    neighbour = initial[:pos]+(2*length,)+initial[pos+1:]
    scores = {names[a]+names[b]: score for path, score in ((initial, .80), (strong, .90))
              for a, b in zip(path, path[1:])}
    if length == 30:
        scores[names[pos-1]+names[pos]] = .74
        scores[names[-1]+names[pos+1]] = .80
    scores[names[pos-1]+names[-1]] = .98
    tracks = pool(monkeypatch, scores, ["8A", "9A"]*length + ["9A"])
    later = {}
    for path in (initial, strong, neighbour):
        for i, track in enumerate(path):
            tracks[names[track]].energy = 60 if not i else 60 + (1 if i%2 else -1)*(5 + 5*(i >= length//2))
    clock, heard = [0.], []
    def render(r, p, plan, a, b):
        heard.append((a.fileName, b.fileName))
        clock[0] += 2.95
        return True, {}
    def beam(*args, **kwargs):
        graph = args[0]
        if not heard:
            # Die Tausch-Kante wird erst beim Ausbau des Netzes bewertet.
            later[2*length] = graph[pos-1].pop(2*length)
            yield initial
        else:
            graph[pos-1].update(later)
            clock[0] = max(clock[0], verified.search_time_limit(length) - 1.3*(length-1)*2.95)
            yield neighbour
            yield strong
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    monkeypatch.setattr(verified, "beam_orders", beam)
    result = _generate(tracks, names[:length], previous_songs=(), mode="Energy Wave", render_audio=True)
    assert heard[length-2] == (names[length-2], names[length-1])
    assert heard[length-1] == (names[length], names[length+1])
    assert _points(result)[0] == "".join(names[i] for i in strong)


def test_winner_gets_weak_end_repaired_during_network_growth(monkeypatch):
    from types import SimpleNamespace

    names = [chr(0x4e00+i) for i in range(70)]
    initial = tuple(range(6))
    table = {names[i]+names[i+1]: .75 if i == 4 else .90 for i in range(5)}
    table[names[4]+names[6]] = .94
    table.update({name+name: .70 for name in names[7:]})
    tracks = pool(monkeypatch, table, ["8A", "9A"] * 35)
    tracks[names[6]].camelotCode = "9A"
    for i, name in enumerate(names):
        tracks[name].energy = 50 if i < 6 else 100 if i == 6 else 60
    clock, ranked, heard, phases = [0.], [], [], []
    session = SimpleNamespace(workers=1, on_wait=None)
    rank = verified._rank_fixed_boundaries

    def timed(items, *args, **kwargs):
        ranked.append((clock[0], tuple(t.ordinal for t in items)))
        clock[0] += .04
        return rank(items, *args, **kwargs)

    def beam(*args, **kw):
        phases.append(clock[0])
        yield initial

    def render(r, p, plan, a, b):
        end = clock[0] + 1.
        if session.on_wait:
            while clock[0] < end and session.on_wait():
                pass
        clock[0] = max(clock[0], end)
        heard.append((clock[0], b.fileName))
        return True, {}

    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_rank_fixed_boundaries", timed)
    monkeypatch.setattr(verified, "beam_orders", beam)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext(session))
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    result = _generate(tracks, names[:6], previous_songs=(), render_audio=True)
    first = heard[4][0]
    assert first < next(t for t, pair in ranked if pair == (4, 6)) < first + 5
    assert _points(result)[0] == "".join(names[:5]+[names[6]])
    assert heard[5][0] < phases[1]
    assert any(heard[5][0] - 1 <= t < heard[5][0] and pair[0] > 6 for t, pair in ranked)


def test_replace_both_sides_of_weakest_confirmed_pair_without_single_swap(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .90, "bc": .77, "cd": .90,
                                "ae": .89, "ef": .99, "fd": .92},
                  ["8A", "9A", "8A", "9A", "9A", "8A"])
    heard = []
    def render(r, p, plan, a, b):
        heard.append(a.fileName + b.fileName)
        return True, {}

    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    monkeypatch.setattr(verified, "beam_orders", lambda *args, **kw: iter(()))
    result = _generate(tracks, "abcd", previous_songs=(), render_audio=True)
    assert heard[:3] == ["ab", "bc", "cd"]
    assert _points(result)[0] == "aefd"


@pytest.mark.parametrize("side", ["A", "B"])
def test_bad_deck_across_pairs_yields_to_successive_winner_repairs(monkeypatch, side):
    from types import SimpleNamespace

    initial = (0, 1, 2, 3, 4, 5)
    strong = (6, 7, 8, 9, 10, 11)
    other = (6, 7, 12, 9, 10, 11) if side == "A" else (6, 12, 8, 9, 10, 11)
    names = [chr(0x4e00 + i) for i in range(30)]
    table = {}
    for path, scores in [(other, [.98]*5), (strong, [.99]*5),
                         (initial, [.90, .77, .90, .78, .90]),
                         ((1, 13, 3), [.91, .91]), ((3, 14, 5), [.90, .90])]:
        for (a, b), score in zip(zip(path, path[1:]), scores):
            table[names[a] + names[b]] = [(200., 30., score)]
    for path in (strong, other):
        key = names[path[1]] + names[path[2]]
        table[key] = [(200. + j, 30. + j, table[key][0][2]) for j in range(16)]
    for name in names[15:]:
        table[name + name] = []
    tracks = _pool(monkeypatch, table)
    monkeypatch.setattr(pair_candidates, "_phrase_points_usable", lambda t: True)
    for path in (initial, strong, other, (0, 1, 13, 3, 14, 5)):
        for i, idx in enumerate(path):
            tracks[names[idx]].energy = (60, 65, 55, 70, 50, 75)[i]
            tracks[names[idx]].camelotCode = "9A" if i % 2 else "8A"

    clock, heard, delayed = [0.], [], {}
    def beam(graph, *args, **kwargs):
        if not heard:
            for a, b in ((1, 13), (3, 14)):
                delayed[a, b] = graph[a].pop(b)
            yield initial
        else:
            for (a, b), edges in delayed.items():
                graph[a][b] = edges
            clock[0] = max(clock[0], 108.)
            yield strong
            yield other

    def render(r, p, plan, a, b):
        pair = names.index(a.fileName), names.index(b.fileName)
        heard.append(pair)
        clock[0] += 1.
        if pair in ((7, 8), other[1:3]):
            return False, {"rejection": f"Referenz-Kickphase ab 0.000 s nicht messbar (Deck {side})"}
        return True, {}

    monkeypatch.setattr(verified, "beam_orders", beam)
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    result = _generate(tracks, names[:6], previous_songs=(), mode="Energy Wave", render_audio=True)
    assert _points(result)[0] == "".join(names[i] for i in (0, 1, 13, 3, 14, 5))
    assert heard[5:8] == [(6, 7), (7, 8), (7, 8)]
    assert heard[8:12] == [(1, 13), (13, 3), (3, 14), (14, 5)]


def test_repeated_rejections_at_one_transition_release_other_full_lists():
    fresh = verified._verification_order(-87.9, 0, 29, -80., ())
    assert verified._verification_order(-88., 20, 29, -80., (2,)) < fresh
    assert verified._verification_order(-88., 20, 29, -80., (6,)) > fresh


def test_network_repairs_strong_missed_peak_before_discarding_it(monkeypatch):
    tracks = _pool(monkeypatch, {"ab": [(215., 30., .75)], "bc": [(215., 200., .75)],
                                 "de": [(215., 30., .95)], "ef": [(215., 30., .98)],
                                 "eg": [(215., 200., .94)]})
    tracks["b"].camelotCode = tracks["e"].camelotCode = "9A"
    for name in "cfg":
        tracks[name].energy = 95
    monkeypatch.setattr(pair_candidates, "_phrase_points_usable", lambda t: True)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (True, {}))
    # ABC ist bereits bestätigt. DEF ist lokal besser, aber F beginnt zu früh.
    monkeypatch.setattr(verified, "beam_orders", lambda *args, **kwargs: iter([(3, 4, 5)]))
    result = _generate(tracks, "abc", previous_songs=(), mode="Context Flow", render_audio=True,
                       advanced_params={"peak_position": 80})
    assert result.strategy_met and _points(result)[0] == "deg"


def test_network_checks_all_audio_reserves_before_blocking_pair(monkeypatch):
    tracks = _pool(monkeypatch, {"ab": [(200., 30., .80)],
                                 "cd": [(200., 30., .96), (200., 60., .95), (200., 90., .92)]})
    monkeypatch.setattr(pair_candidates, "_phrase_points_usable", lambda t: True)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    heard = []
    def render(r, p, plan, a, b):
        heard.append((a.fileName, plan.mix_in_b))
        return a.fileName == "a" or plan.mix_in_b == 90., {"entry": plan.mix_in_b}
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    evidence = []
    result = _generate(tracks, "ab", previous_songs=(), render_audio=True, audio_diagnostics=evidence)
    assert _points(result) == ("cd", [(200., 90.)])
    assert heard == [("a", 30.), ("c", 30.), ("c", 60.), ("c", 90.)]
    assert evidence == [{"entry": 90.}]


@pytest.mark.parametrize("vary_entry", [False, True])
def test_network_compares_chainable_later_rank_on_either_side(monkeypatch, vary_entry):
    tracks = _pool(monkeypatch, {"ab": [(200., 30., .80)], "bc": [(200., 30., .80)],
        "de": [(200., 180., .99)] + ([(200., 30., .92)] if vary_entry else []),
        "ef": [(140., 30., .96)] + ([] if vary_entry else [(260., 30., .92)])})
    tracks["b"].camelotCode = tracks["e"].camelotCode = "9A"
    monkeypatch.setattr(pair_candidates, "_phrase_points_usable", lambda t: True)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (True, {}))
    result = _generate(tracks, "abc", previous_songs=(), render_audio=True)
    assert _points(result)[0] == "def"
    assert min(rec.compatibility_score for rec in result.recommendations) == 92


def test_network_reserves_a_complete_render_when_first_proof_was_slow(monkeypatch):
    from types import SimpleNamespace

    tracks = pool(monkeypatch, {"ab": .80, "cd": .91, "ef": .97}, ["8A", "9A"] * 3)
    clock = [0.]
    evaluated_after_proof = []
    real_rank = verified._rank_fixed_boundaries
    def rank(*args, **kwargs):
        if clock[0] >= 39.:
            evaluated_after_proof.append(clock[0])
            clock[0] += .1
        return real_rank(*args, **kwargs)
    def render(*args):
        clock[0] += 39.
        return True, {}
    monkeypatch.setattr(verified, "_rank_fixed_boundaries", rank)
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    result = _generate(tracks, "ab", previous_songs=(), render_audio=True)
    assert _points(result)[0] == "ab"
    assert not evaluated_after_proof


def test_last_beam_layer_yields_before_reading_the_remaining_seeds():
    from hpg_core.playlist_search import NetworkOption, beam_orders

    tracks = [_track(str(i)) for i in range(3)]
    edge = NetworkOption(200., 30., 16., "direct", .93, False)
    graph = [{1: (edge,)}, {2: (edge,)}, {}]
    visits = []
    proposals = beam_orders(graph, tracks, [0, 1], 2, [""] * 3, [False] * 3, 2,
                            "Harmonic Flow", {}, 300., set(), lambda *_: 0, lambda: visits.append(1))
    assert next(proposals) == (0, 1)
    assert len(visits) == 1
    assert list(proposals) == [(1, 2)]


def test_network_starts_verifying_existing_offers_when_beam_reaches_reserve(monkeypatch):
    from types import SimpleNamespace

    tracks = pool(monkeypatch, {"ab": .80, "cd": .91}, ["8A", "9A"] * 2)
    clock = [0.]

    def render(*args):
        clock[0] += 1.
        return True, {}

    def costly_beam(*args):
        cancel = args[-1]
        clock[0] = 38.
        yield (2, 3)
        clock[0] = 38.5
        cancel()
        clock[0] = 40.
        cancel()

    monkeypatch.setattr(verified, "beam_orders", costly_beam)
    monkeypatch.setattr(verified, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    result = _generate(tracks, "ab", previous_songs=(), render_audio=True)
    assert _points(result)[0] == "cd"
    assert clock[0] < 40.


@pytest.mark.parametrize("audio", [False, True])
def test_worker_compares_all_eligible_songs_without_shortlist(monkeypatch, audio):
    from hpg_core.app_workers import PlaylistGenerationWorker
    from hpg_core import playlist_selection

    tracks = pool(monkeypatch, {"ab": .79, "cd": .96}, ["8A", "9A"] * 2)
    for track in tracks.values():
        track.keyNote, track.keyMode = "A", "Minor"
    monkeypatch.setattr("pathlib.Path.is_file", lambda path: True)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (True, {}))
    monkeypatch.setattr(playlist_selection, "select_tracks",
                        lambda *_args, **_kw: pytest.fail("Vorauswahl vor der Suche"))
    worker = PlaylistGenerationWorker(list(tracks.values()), mode="Harmonic Flow",
        advanced_params={}, scoring_context={}, candidate_choice_snapshot={},
        bpm_tolerance=2, verify_audio=audio, selection_length=2)
    done, errors = [], []
    worker.generation_done.connect(done.append)
    worker.generation_failed.connect(errors.append)
    worker.run()
    assert not errors and len(done) == 1
    assert _points(done[0])[0] == "cd"
    assert worker.selection_report.eligible == 4 and worker.selection_report.selected == 2
    assert done[0].lists_compared == 2


def test_fixed_search_honors_every_allowed_camelot_relation():
    from hpg_core.playlist_search import key_fault
    from hpg_core.models import camelot_relation_score

    codes = [f"{i}{letter}" for i in range(1, 13) for letter in "AB"]
    for strictness in (1, 7, 10):
        for experimental in (True, False):
            context = {"harmonic_strictness": strictness, "allow_experimental": experimental}
            for a in codes:
                for b in codes:
                    score = camelot_relation_score(a, b, **context)
                    assert key_fault("", a, b, context) == (score <= max(5, 15 - strictness))
                    assert key_fault(a, a, b, context) == (a == b or score <= max(5, 15 - strictness))


def test_replacement_checks_both_sides_and_three_key_runs():
    from hpg_core.playlist_search import replacements, key_stats
    tracks = [_track(str(i)) for i in range(7)]
    codes = ["8A", "9A", "8A", "8A", "12B", "7A", "9A"]
    for track, code in zip(tracks, codes):
        track.camelotCode = code
    tracks[-1].bpm = 170.
    trials = list(replacements((0, 1, 2), (90, 73), tracks, codes, {}, "Harmonic Flow", 2.,
                               [False] * len(tracks), 3, lambda: None))
    assert (0, 5, 2) in trials
    assert all(4 not in trial and 6 not in trial and not key_stats([tracks[i] for i in trial], {})[0]
               for trial in trials)
