from types import SimpleNamespace

from hpg_core import track_filter as f


def track(genre, bpm):
    return SimpleNamespace(detected_genre=genre, genre="", bpm=bpm)


LIBRARY = [track("Psytrance", 140), track("Psytrance", 145.2), track("Techno", 132),
           track("Techno", 138), track("Sludge", 90), track("Minimal", 125)]


def test_single_track_genres_share_one_entry():
    assert f.genre_options(LIBRARY) == [("Psytrance", 2), ("Techno", 2), (f.OTHER, 2)]


def test_no_selection_keeps_everything():
    assert f.filter_tracks(LIBRARY) == LIBRARY


def test_several_genres_can_be_combined():
    assert len(f.filter_tracks(LIBRARY, genres=["Psytrance", "Techno"])) == 4
    assert [t.bpm for t in f.filter_tracks(LIBRARY, genres=[f.OTHER])] == [90, 125]


def test_fixed_values_and_range_add_up():
    got = f.filter_tracks(LIBRARY, bpm_values=[145], bpm_range=(130, 138))
    assert [t.bpm for t in got] == [145.2, 132, 138]


def test_genre_and_bpm_both_apply():
    got = f.filter_tracks(LIBRARY, genres=["Techno"], bpm_range=(135, 150))
    assert [t.bpm for t in got] == [138]


def test_track_without_bpm_fails_a_bpm_filter():
    assert f.filter_tracks([track("Techno", 0)], bpm_values=[0]) == []


def test_other_keeps_the_meaning_seen_at_start():
    # Beim Start (Teil-Cache) hatte nur Psytrance einen Eintrag.
    got = f.filter_tracks(LIBRARY, genres=[f.OTHER], own_genres=["Psytrance"])
    assert [t.bpm for t in got] == [132, 138, 90, 125]


def test_selected_genre_stays_visible_with_a_single_track():
    one = [track("Techno", 132), track("Psytrance", 140), track("Psytrance", 141)]
    assert f.genre_options(one, keep=["Techno"]) == [("Psytrance", 2), ("Techno", 1)]
