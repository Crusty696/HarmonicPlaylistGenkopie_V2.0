from types import SimpleNamespace

from hpg_core import track_filter as f


def track(genre, bpm):
    return SimpleNamespace(detected_genre=genre, genre="", bpm=bpm)


LIBRARY = [track("Psytrance", 140), track("Psytrance", 145.2), track("Techno", 132),
           track("Techno", 138), track("Sludge", 90), track("Minimal", 125)]


def test_only_the_directions_are_offered():
    assert f.genre_options(LIBRARY) == [("Techno", 3), ("Psytrance", 2), (f.OTHER, 1)]
    assert f.genre_options([track("Techno", 132)]) == [("Techno", 1)]


def test_mixed_selection_names_its_directions_and_ignores_tracks_without_tempo():
    assert f.mixed_worlds(LIBRARY[:3]) == ["Techno", "Psytrance"]
    assert f.mixed_worlds([track("Techno", 132), track("Progressive House", 124)]) == []
    assert f.mixed_worlds([track("Techno", 132), track("Psytrance", 0)]) == []


def test_no_selection_keeps_everything():
    assert f.filter_tracks(LIBRARY) == LIBRARY


def test_several_genres_can_be_combined():
    assert len(f.filter_tracks(LIBRARY, genres=["Psytrance", "Techno"])) == 5
    assert [t.bpm for t in f.filter_tracks(LIBRARY, genres=[f.OTHER])] == [90]


def test_fixed_values_and_range_add_up():
    got = f.filter_tracks(LIBRARY, bpm_values=[145], bpm_range=(130, 138))
    assert [t.bpm for t in got] == [145.2, 132, 138]


def test_genre_and_bpm_both_apply():
    got = f.filter_tracks(LIBRARY, genres=["Techno"], bpm_range=(135, 150))
    assert [t.bpm for t in got] == [138]


def test_track_without_bpm_fails_a_bpm_filter():
    assert f.filter_tracks([track("Techno", 0)], bpm_values=[0]) == []


def test_selected_direction_stays_visible_without_tracks():
    assert f.genre_options([track("Psytrance", 140)], keep=["Techno"]) == [("Techno", 0), ("Psytrance", 1)]
