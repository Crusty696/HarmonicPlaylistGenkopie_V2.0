"""Techno-Welt, Blenden bei Punktgleichheit und Songidentität."""
import json
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from hpg_core import verified_playlist
from hpg_core.candidate_path import _select_snapshot_path
from hpg_core.genres import genre_world
from hpg_core.pair_candidates import CandidateSnapshot, blend_bars_options, rank_pair_candidates
from hpg_core.playlist import compute_transition_recommendations, predict_transition_type, resolve_run_scoring_context
from hpg_core.playlist_results import TrackOccurrence
from hpg_core.playlist_search import network_options
from hpg_core.playlist_selection import check_song_list, load_last_songs, song_key
from hpg_core.verified_playlist import _audio_candidate_priority, _candidate_priority
from tests.test_playlist_kandidaten import _track, _voll


def _pair(genre="Progressive", bpm=128):
    grid = 240 / bpm * 16
    a = _track("a.mp3", bpm=bpm, outs=[_voll(round(4 * grid, 3), kick_aktiv=True)])
    b = _track("b.mp3", bpm=bpm, ins=[_voll(round(3 * grid, 3), kick_aktiv=True)])
    a.detected_genre = b.detected_genre = genre
    return a, b


@pytest.mark.parametrize("energy, harmonic", [(95, 1.), (5, .1), (50, .5)])
def test_direct_techno_pair_ignores_energy_and_harmony(energy, harmonic):
    a, b = _pair()
    b.detected_genre = "Deep House"
    a.energy, b.energy, b.bpm = 50, energy, 131
    candidate = SimpleNamespace(teilwerte={"harmonic": harmonic})
    assert predict_transition_type(a, b, 3, kandidat=candidate) == "pro_eq_swap"
    assert predict_transition_type(a, b, 2) in ("cold_cut", "breakdown_bridge")
    b.bpm = 64
    assert predict_transition_type(a, b) == "halftime_switch"


def test_both_worlds_must_match():
    a, b = _pair()
    b.detected_genre = "Trance"
    assert genre_world(a) != genre_world(b)
    assert predict_transition_type(a, b, kandidat=SimpleNamespace(teilwerte={"harmonic": .95})) == "filter_ride"


@pytest.mark.parametrize("exhaustive", [False, True])
@pytest.mark.parametrize("genre", ["Progressive", "Minimal", "Deep House"])
def test_techno_profiles_offer_sixteen_through_ranking_and_network(genre, exhaustive):
    a, b = _pair(genre)
    ranked = rank_pair_candidates(a, b, render_reserve=True, exhaustive=exhaustive, wahl={})
    assert [c.blend_bars for c in ranked] == [16, 8, 32]
    assert len({c.score for c in ranked}) == 1
    assert all(c.flags["bass_swap_pflicht"] for c in ranked)
    assert [o.overlap_sec for o in network_options(ranked, a, b)] == [30, 15]
    rec = compute_transition_recommendations([a, b])[0]
    assert rec.transition_type == rec.plan.transition_type == "pro_eq_swap"
    assert "Pro EQ Swap" in rec.notes and "16 Takte" in rec.notes


def test_techno_short_outro_does_not_admit_sixteen():
    a, _ = _pair()
    assert blend_bars_options(a, _voll(217.5), "direct") == [12]


def test_explicit_eight_bars_override_automatic_sixteen():
    a, b = _pair()
    choice = {"t_out": 120., "t_in": 90., "blend_bars": 8}
    ranked = rank_pair_candidates(a, b, wahl=choice)
    assert [c.blend_bars for c in ranked] == [8, 16, 32]
    assert ranked[0].flags["gespeicherte_wahl"]


def test_verified_search_tries_sixteen_bars_before_the_short_reserve(tmp_path, monkeypatch):
    from tests.test_leitung17_t15r import _synthetic_session

    a, b = _pair()
    for track in (a, b):
        source = tmp_path / track.fileName
        source.write_bytes(track.fileName.encode())
        track.filePath = str(source)
    attempts = []

    @contextmanager
    def session(enabled, cancel_check):
        with _synthetic_session(enabled, cancel_check) as success:
            def render(spec, destination):
                attempts.append(spec.crossfade_sec)
                if spec.crossfade_sec > 15:
                    raise verified_playlist.TransitionRejectedError("Blende zu lang")
                return success(spec, destination)
            yield render

    monkeypatch.setattr(verified_playlist, "_render_session", session)
    context = resolve_run_scoring_context("Harmonic Flow")
    result = verified_playlist.generate_verified_set([a, b], 2, 2., context, {}, None)
    assert attempts == [30., 15.]
    assert result.boundaries[0].selected.blend_bars == 8


@pytest.mark.parametrize("priority", [_candidate_priority, _audio_candidate_priority])
def test_techno_priority_after_score_before_coverage_or_earlier_entry(priority):
    a, b = _pair()
    base = rank_pair_candidates(a, b, wahl={})[0]
    variants = [replace(base, blend_bars=n, overlap_sec=n * 1.875, in_b=_voll(80 + n))
                for n in (8, 12, 24, 32, 16, 20)]
    variants.append(replace(variants[0], score=base.score + .001))
    result = sorted(variants, key=lambda c: priority(c, a, b))
    assert [c.blend_bars for c in result] == [8, 16, 12, 8, 20, 24, 32]


@pytest.mark.parametrize("genre,bpm,expected", [
    ("Progressive", 128, [16, 8, 32]),
    ("Psytrance", 140, [8, 16, 32]),
    ("Progressive", 140, [8, 32]),
    ("Drum & Bass", 174, [8, 16]),
])
def test_chain_and_audio_respect_world_and_keep_canonical_keys(genre, bpm, expected):
    a, b = _pair(genre, bpm)
    ranked = rank_pair_candidates(a, b, render_reserve=True, wahl={})
    assert [c.blend_bars for c in ranked] == expected
    snapshots = tuple(CandidateSnapshot.from_pair_candidate(c, original_ordinal=i)
                      for i, c in enumerate(ranked))
    occurrences = tuple(TrackOccurrence("test", i, t) for i, t in enumerate((a, b)))
    selected, *_ = _select_snapshot_path((tuple(reversed(snapshots)),), occurrences)
    assert selected[0].key[2] == selected[0].blend_bars == expected[0]
    assert [c.blend_bars for c in sorted(reversed(snapshots),
            key=lambda c: _audio_candidate_priority(c, a, b))] == expected
    if genre == "Psytrance":
        assert predict_transition_type(a, b) == "pro_eq_swap"


def test_artist_order_in_new_keys_and_both_previous_lists(tmp_path):
    a, b = _pair()
    a.artist, b.artist = "Nipp, DJ Slater", "DJ Slater & Nipp"
    a.title = b.title = "One Two"
    assert song_key(a) == song_key(b) == "dj nipp slater - one two"
    with pytest.raises(ValueError, match="verschiedenen Titeln"):
        check_song_list([a, b], 2, ())
    path = tmp_path / "playlist_last_songs.json"
    file_key = r"C:\Music\Nipp - One Two.aiff"
    legacy = {"version": 1, "songs": ["nipp dj slater - one two", file_key],
              "before": ["dj slater nipp - one two"]}
    path.write_text(json.dumps(legacy), encoding="utf-8")
    assert load_last_songs(path) == (song_key(b), file_key)
    assert load_last_songs(path, before=True) == (song_key(a),)
    with pytest.raises(ValueError, match="Zu wenig neue Titel"):
        check_song_list([b], 1, load_last_songs(path))
    b.title = "Two One"
    assert song_key(b) != song_key(a)
    assert json.loads(path.read_text(encoding="utf-8")) == legacy
