"""Progressive Psytrance bei frischen Tags und bereits analysierten Tracks."""

import pytest

from hpg_core.genre_classifier import classify_genre
from hpg_core.genres import GENRE_MIX_PROFILES, resolve_track_genre
from hpg_core.models import Track
from hpg_core.pair_candidates import blend_bars_options
from hpg_core.playlist import compute_transition_recommendations, predict_transition_type
from tests.test_playlist_kandidaten import _track, _voll


TAGS = ("Progressive Psytrance", "Progressive Psy-Trance", "  PROGRESSIVE PSY TRANCE  ")


@pytest.mark.parametrize("tag, expected", [
    *((tag, "Psytrance") for tag in TAGS),
    ("Progressive House", "Progressive"),
    ("Progressive Trance", "Progressive"),
    ("Trance", "Trance"),
])
def test_fresh_tag(tag, expected):
    result = classify_genre(None, 44100, 138, 50, id3_genre=tag)
    assert (result.genre, result.source, result.confidence) == (expected, "id3_tag", 1.0)


@pytest.mark.parametrize("tag", TAGS)
@pytest.mark.parametrize("detected, source", [("Progressive", "id3_tag"), ("Unknown", "")])
def test_existing_analysis_uses_psy_profile_without_mutation(tag, detected, source):
    track = Track("a.mp3", "a.mp3", genre=tag, detected_genre=detected,
                  genre_source=source, phrase_unit=8, bpm=140)
    assert GENRE_MIX_PROFILES[resolve_track_genre(track)].phrase_unit == 16
    assert (track.genre, track.detected_genre, track.genre_source, track.phrase_unit) == (
        tag, detected, source, 8)


@pytest.mark.parametrize("tag, detected, source", [
    ("Progressive Psytrance", "Progressive", "manual"),
    ("Progressive Psytrance", "Techno", "manual"),
    ("Progressive Psytrance", "Progressive", "audio_analysis"),
    ("Progressive House", "Progressive", "id3_tag"),
    ("Progressive", "Progressive", "id3_tag"),
    ("Trance", "Trance", "id3_tag"),
])
def test_independent_classification_and_tempo_preserved(tag, detected, source):
    track = Track("a.mp3", "a.mp3", genre=tag, detected_genre=detected,
                  genre_source=source, bpm=138, camelotCode="8A")
    assert resolve_track_genre(track) == detected
    if tag == "Trance":
        other = Track("b.mp3", "b.mp3", genre=tag, detected_genre=detected,
                      genre_source=source, bpm=138, camelotCode="8A")
        assert predict_transition_type(track, other) == "filter_ride"


def test_cached_progressive_psy_kick_conflict():
    grid = 60 / 140 * 4 * 16
    out = _voll(round(4 * grid, 3), kick_aktiv=True)
    a = _track("a.mp3", outs=[out])
    b = _track("b.mp3", ins=[_voll(round(3 * grid, 3), kick_aktiv=True)])
    for track in (a, b):
        track.genre = "Progressive Psytrance"
        track.detected_genre = "Progressive"
        track.genre_source = "id3_tag"
    rec = compute_transition_recommendations([a, b], bpm_tolerance=2.0)[0]
    assert rec.kandidaten[0]["flags"]["bass_swap_pflicht"] is True
    assert rec.transition_type == rec.plan.transition_type == "pro_eq_swap"
    assert blend_bars_options(a, out, "direct") == [16, 32]
