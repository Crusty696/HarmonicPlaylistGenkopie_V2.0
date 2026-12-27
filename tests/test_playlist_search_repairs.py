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


def test_higher_sum_cannot_displace_better_minimum_for_same_order(monkeypatch):
    tracks = _pool(monkeypatch, {
        "ab": [(200., 150., .86), (200., 30., .78)],
        "bc": [(120., 30., .95), (260., 30., .86)]})
    result = _generate(tracks, "abc")
    assert [r.compatibility_score for r in result.recommendations] == [86, 86]


def test_preserve_better_minimum_also_after_another_order_was_found(monkeypatch):
    tracks = _pool(monkeypatch, {
        "ab": [(200., 40., .85)], "bc": [(200., 40., .85)],
        "de": [(200., 150., .86), (200., 30., .78)],
        "ef": [(120., 30., .95), (260., 30., .86)]})
    monkeypatch.setattr("hpg_core.pair_candidates._phrase_points_usable", lambda _: True)
    tracks["b"].camelotCode = tracks["e"].camelotCode = "9A"
    result = _generate(tracks, "abc", previous_songs=())
    assert [r.compatibility_score for r in result.recommendations] == [86, 86]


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


@pytest.mark.parametrize("invalid", [False, True])
def test_zero_length_empty_pool_preserves_bpm_counts_without_rendering(monkeypatch, invalid):
    monkeypatch.setattr(verified, "_render_session", lambda *_: pytest.fail("Renderer gestartet"))
    tracks = pool(monkeypatch, {"ab": .9}, ["8A", "9A"]) if invalid else {}
    for track in tracks.values():
        track.bpm = 0
    result = _generate(tracks, "", render_audio=True)
    assert not result.tracks
    assert result.graph_stats.invalid_bpm_excluded == len(tracks)
