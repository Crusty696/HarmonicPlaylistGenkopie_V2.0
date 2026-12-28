"""Künstlergrenzen in Auswahl, Netz, Reparatur und direktem Worker."""
from contextlib import nullcontext
from itertools import permutations

import pytest

from hpg_core import playlist_search as search, playlist_selection as selection, verified_playlist as verified
from hpg_core.playlist_replacement import replace_positions
from tests.test_paket1_rotation import _generate, _points
from tests.test_playlist_generation_result import _track
from tests.test_playlist_search import pool
from tests.test_titeltausch import rendered
from tests.test_transition_repair import make_set


def library(monkeypatch, names, artists):
    scores = {a+b: .99 if a+b in ("ab", "bc", "bd", "ad", "dc") else .82
              for a, b in permutations(names, 2)}
    tracks = pool(monkeypatch, scores, [""] * len(names))
    for name, artist in zip(names, artists, strict=True):
        tracks[name].artist = artist
        tracks[name].title = "Song " + name
    return tracks


@pytest.mark.parametrize("separator", [",", "&", " Feat. ", " ft. ", " vs ", " VS. ", ";", "/", " x ", " X "])
def test_shared_credit_blocks_pair_before_ranking(monkeypatch, separator):
    tracks = library(monkeypatch, "abc", ["A" + separator + "Bjo\u0308rk", "BJÖRK, B", "C"])
    visited = []
    rank = verified._rank_fixed_boundaries

    def observe(pair, *args, **kwargs):
        visited.append("".join(item.track.fileName for item in pair))
        return rank(pair, *args, **kwargs)

    monkeypatch.setattr(verified, "_rank_fixed_boundaries", observe)
    result = _generate(tracks, "ab", previous_songs=())
    assert "c" in _points(result)[0] and not {"ab", "ba"}.intersection(visited)
    assert result.key_violations == 0


@pytest.mark.parametrize("artist", ["", None, "Unknown", "UNKNOWN Artist", "Various Artists", "VA", "V.A."])
def test_unknown_credits_and_remixers_in_titles_do_not_block(monkeypatch, artist):
    tracks = library(monkeypatch, "ab", [artist, artist])
    for t in tracks.values():
        t.title += " (Identical Remixer Remix)"
    assert len(_generate(tracks, "ab", previous_songs=()).tracks) == 2


def test_x_is_a_separator_only_between_names(monkeypatch):
    tracks = library(monkeypatch, "ab", ["X-NoiZe", "Noize"])
    assert len(_generate(tracks, "ab", previous_songs=()).tracks) == 2


def test_dominant_artist_fails_before_renderer_with_counts(monkeypatch):
    tracks = library(monkeypatch, "abcdef", ["One & A", "One", "One", "One", "One", "Two"])
    monkeypatch.setattr(verified, "_render_session", lambda *_: pytest.fail("Renderer gestartet"))
    with pytest.raises(ValueError, match="Künstler") as exc:
        _generate(tracks, "abcd", previous_songs=())
    assert all(str(n) in str(exc.value) for n in (4, 5, 6))


@pytest.mark.parametrize("audio", [True, False])
def test_prefix_rules_out_first_artist_also_in_network(monkeypatch, audio):
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (True, {}))
    tracks = library(monkeypatch, "abc", ["Hero", "Hero & Friend", "Other"])
    prefix = _track("intro")
    prefix.artist = "Hero"
    result = _generate(tracks, "ab", previous_songs=(), prefix_tracks=[prefix], render_audio=audio)
    assert result.tracks[0] is tracks["c"]


def test_start_track_constrains_next_title(monkeypatch):
    tracks = library(monkeypatch, "abc", ["One", "One", "Other"])
    result = _generate(tracks, "ab", start_track=tracks["a"], previous_songs=())
    assert _points(result)[0] == "ac"


@pytest.mark.parametrize("start", [False, True])
def test_collaboration_blocks_all_connections_before_audio(monkeypatch, start):
    tracks = library(monkeypatch, "abc", ["One & Two", "One", "Two"])
    first = tracks["a"]
    if start:
        options = dict(start_track=first)
        order = "ab"
    else:
        del tracks["a"]
        options = dict(prefix_tracks=[first])
        order = "bc"
    monkeypatch.setattr(verified, "_render_session", lambda *_: pytest.fail("Renderer gestartet"))
    with pytest.raises(ValueError, match="0 von 2.*Künstler"):
        _generate(tracks, order, previous_songs=(), render_audio=True, **options)


def test_names_parsed_once_across_network_and_final_check(monkeypatch):
    from hpg_core.playlist_selection import _artist_names

    tracks = library(monkeypatch, "abcd", ["Straße", "STRASSE", "C", "D"])
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_render_with_evidence", lambda *_: (True, {}))
    _artist_names.cache_clear()
    result = _generate(tracks, "abc", previous_songs=(), render_audio=True)
    assert not any(pair in _points(result)[0] for pair in ("ab", "ba"))
    assert _artist_names.cache_info().misses == 5  # Vier Felder und der leere Vorgänger.


def test_final_check_rejects_a_changed_credit(monkeypatch):
    tracks = library(monkeypatch, "ab", ["One", "Two"])
    build = verified._build_generation_result

    def changed(**kwargs):
        result = build(**kwargs)
        result.tracks[1].artist = result.tracks[0].artist
        return result

    monkeypatch.setattr(verified, "_build_generation_result", changed)
    with pytest.raises(ValueError, match="Künstler.*fertigen Liste"):
        _generate(tracks, "ab", previous_songs=())


def test_beam_replacement_and_ceiling_reject_artist_overlap(monkeypatch):
    tracks = list(library(monkeypatch, "abc", ["Hero", "Hero & Friend", "Other"]).values())
    edge = search.NetworkOption(200., 30., 16., "direct", .91, False)
    graph = [{1: (edge,), 2: (edge,)}, {}, {}]
    paths = search.beam_orders(graph, tracks, [0], 2, [""]*3, [False]*3, 2,
                               "Harmonic Flow", {}, 300., set(), lambda *_: 0, lambda: None)
    assert list(paths) == [(0, 2)]
    trials = search.replacements((0, 2), (80,), tracks, [""]*3, {}, "Harmonic Flow", 2.,
                                  [False]*3, 2, lambda: None)
    assert list(trials) == [(1, 2)]
    assert verified.pair_ceiling(tracks, {}, 2., "Harmonic Flow",
                                 lambda a, b: 99 if {a, b} == {0, 1} else 82) == 82


def test_all_minimizes_but_never_counts_artists_as_key_faults(monkeypatch):
    tracks = library(monkeypatch, "abc", ["Same", "Same", "Other"])
    assert _points(_generate(tracks, "abc"))[0][1] == "c"
    tracks["c"].artist = "Same"
    result = _generate(tracks, "abc")
    assert len(result.tracks) == 3 and result.key_violations == 0


def test_all_without_audio_worker_reconsiders_artist_conflict(monkeypatch):
    from hpg_core import playlist
    from hpg_core.app_workers import PlaylistGenerationWorker

    tracks = library(monkeypatch, "abc", ["Same", "Same", "Other"])
    initial = make_set(*tracks.values())
    monkeypatch.setattr(playlist, "generate_playlist_result", lambda *a, **kw: initial)
    worker = PlaylistGenerationWorker(list(tracks.values()), mode="Harmonic Flow", advanced_params={},
        scoring_context={}, candidate_choice_snapshot={}, bpm_tolerance=2, verify_audio=False, selection_length=0)
    done, errors = [], []
    worker.generation_done.connect(done.append)
    worker.generation_failed.connect(errors.append)
    worker.run()
    assert not errors and _points(done[0])[0][1] == "c" and done[0].key_violations == 0


@pytest.mark.parametrize("action", ["insert", "replace", "positions"])
def test_repairs_avoid_new_artist_faults(monkeypatch, rendered, action):
    tracks = library(monkeypatch, "abcde", ["A", "B", "C", "B & C", "E"])
    a, b, c, d, e = tracks.values()
    base = make_set(a, b, c)

    def repair(extras):
        if action == "positions":
            return replace_positions(base, {1}, extras)[0]
        return verified.propose_transition_repair(base, 1, action, extras)

    if action == "replace":
        # Die bisherige Fortsetzung ist unspielbar, ein Austausch ist nötig.
        rank = verified._rank_fixed_boundaries
        def alternatives(pair, *args, **kwargs):
            if pair[0].track is b and pair[1].track is c:
                return ([[]], [{}], 0)
            return rank(pair, *args, **kwargs)
        monkeypatch.setattr(verified, "_rank_fixed_boundaries", alternatives)
    result = repair([d, e])
    assert e in result.tracks and result.key_violations == 0
    with pytest.raises(ValueError, match="Künstler"):
        repair([d])


@pytest.mark.parametrize("action", ["insert", "replace", "positions"])
def test_old_artist_fault_elsewhere_allowed_in_repair(monkeypatch, rendered, action):
    tracks = library(monkeypatch, "abcde", ["Hero", "Hero", "C", "D", "E"])
    a, b, c, d, e = tracks.values()
    base = make_set(a, b, c, d)
    if action == "positions":
        result = replace_positions(base, {3}, [e])[0]
    else:
        result = verified.propose_transition_repair(base, 2, action, [e])
    assert result.tracks[:2] == (a, b) and result.key_violations == 0


def test_replace_can_keep_the_same_fault_in_the_untouched_tail(monkeypatch):
    tracks = pool(monkeypatch, {"ab": .9, "bc": .9, "cd": .9, "ae": .9, "ec": .9}, [""] * 5)
    a, b, c, d, e = tracks.values()
    a.artist, b.artist, c.artist, d.artist, e.artist = "A", "A", "C", "C", "E"
    result = verified.propose_transition_repair(make_set(a, b, c, d), 0, "replace", [e])
    assert result.tracks == (a, e, c, d) and result.key_violations == 0


def test_manual_reorder_still_allowed(monkeypatch, rendered):
    tracks = library(monkeypatch, "abc", ["Same", "Same", "Other"])
    base = make_set(tracks["a"], tracks["c"], tracks["b"])
    ids = [base.occurrences[i].occurrence_id for i in [0, 2, 1]]
    result, _ = verified.change_verified_order(base, ids, {})
    assert _points(result)[0] == "abc" and result.key_violations == 0


@pytest.mark.parametrize("first, second", [
    ("Sub 6", "Darwish, Sub6"), ("T.S.P.", "TSP"), ("Two_Suspects_", "Two Suspects"),
    ("Sphera,_Symbolic_", "Lifeforms, Symbolic"), ("A_feat._B", "B"),
])
def test_other_spelling_is_the_same_artist(monkeypatch, first, second):
    a, b = library(monkeypatch, "ab", [first, second]).values()
    assert selection.artist_issues((a, b)) == {(id(a), id(b))}


@pytest.mark.parametrize("artist", ["Unknown_Artist", "Various_Artists_", "V. A."])
def test_other_spelling_of_a_placeholder_is_no_artist(monkeypatch, artist):
    a, b = library(monkeypatch, "ab", [artist, artist]).values()
    assert not selection.artist_issues((a, b))
