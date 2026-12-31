import json
import os
import random
from types import SimpleNamespace

import pytest

from hpg_core.playlist_selection import (
    check_song_list,
    empty_history,
    load_history,
    load_last_songs,
    record_last_songs,
    song_key,
    song_pool,
    retain_membership,
    record_successful_export,
    select_tracks,
    validate_history,
    validate_playlist_length,
)


def _track(name, bpm=120):
    return SimpleNamespace(filePath=f"C:/music/{name}.mp3", bpm=bpm)


def _identity(track):
    return os.path.normcase(os.path.abspath(os.path.normpath(track.filePath)))


def test_harmonic_selection_prefers_matching_followup_over_rotation():
    tracks = [_track(name) for name in ("seed", "unrelated", "match")]
    class First:
        def choices(self, population, weights, k):
            return [population[0]]
    selected, _ = select_tracks(tracks, 2, rng=First(),
                                 compatibility=lambda a, b: int(b is tracks[2]))
    assert selected == [tracks[0], tracks[2]]


@pytest.mark.parametrize("unmixable_count", [1, 12, 24])
def test_mixable_followup_beats_a_closer_key_without_a_mixpoint(unmixable_count):
    tracks = [_track("seed"), *[_track(str(i)) for i in range(unmixable_count)], _track("mixable")]
    class First:
        def choices(self, population, weights, k):
            return [population[0]]
    selected, _ = select_tracks(
        tracks, 2, rng=First(),
        compatibility=lambda a, b: 80 if b is tracks[-1] else 100,
        transition_score=lambda a, b: 75 if b is tracks[-1] else 0,
    )
    assert selected == [tracks[0], tracks[-1]]


@pytest.mark.parametrize("value,expected", [(None, None), (0, None), (1, 1), (1000, 1000)])
def test_playlist_length_accepts_all_and_inclusive_range(value, expected):
    assert validate_playlist_length(value) == expected


@pytest.mark.parametrize("value", [True, False, -1, 1001, 2.0, "2"])
def test_playlist_length_rejects_non_integer_and_out_of_range(value):
    with pytest.raises(ValueError):
        validate_playlist_length(value)


def test_all_selects_one_valid_copy_without_modifying_input():
    first = _track("first")
    duplicate = _track("first")
    invalid = _track("invalid", float("nan"))

    tracks = [first, duplicate, invalid]
    selected, report = select_tracks(tracks, 0)

    assert selected == [first]
    assert tracks == [first, duplicate, invalid]
    assert report.requested is None
    assert report.eligible == report.selected == 1


@pytest.mark.parametrize("bad", [True, "120", 10 ** 400, None, float("nan")])
def test_invalid_tempo_does_not_displace_valid_duplicate(bad):
    valid = _track("same")
    selected, report = select_tracks([_track("same", bad), valid], 1)
    assert report.eligible == 1
    assert selected[0] is valid


def test_bounded_selection_uses_valid_unique_tracks_without_replacement():
    first = _track("first")
    selected, report = select_tracks(
        [first, _track("first"), _track("invalid", 0), _track("second")],
        8,
        empty_history(),
        rng=random.Random(1),
    )

    assert selected == [first, _track("second")]
    assert report.requested == 8
    assert report.eligible == 2
    assert report.selected == 2


def test_tracks_exported_longer_ago_receive_greater_selection_weight():
    tracks = [_track("old"), _track("middle"), _track("recent")]
    history = {
        "version": 1,
        "last_exported": {
            _identity(tracks[0]): 100,
            _identity(tracks[1]): 200,
            _identity(tracks[2]): 300,
        },
        "last_set": [],
    }

    class ChooseHighestWeight:
        def choices(self, population, weights, k):
            assert k == 1
            assert weights == [3, 2, 1]
            return [max(range(len(population)), key=weights.__getitem__)]

    selected, _report = select_tracks(tracks, 1, history, rng=ChooseHighestWeight())

    assert selected == [tracks[0]]


def test_same_last_track_set_is_avoided_when_an_alternative_exists():
    tracks = [_track("a"), _track("b"), _track("c")]
    history = {
        "version": 1,
        "last_exported": {
            _identity(tracks[0]): 10,
            _identity(tracks[1]): 20,
            _identity(tracks[2]): 0,
        },
        "last_set": [_identity(tracks[0]), _identity(tracks[1])],
    }

    class FirstChoice:
        def choices(self, population, weights, k):
            return [0]

    selected, report = select_tracks(tracks, 2, history, rng=FirstChoice())

    assert {_identity(track) for track in selected} != set(history["last_set"])
    assert report.avoided_previous_set is True


def test_ranking_refresh_reuses_current_membership_with_fresh_track_objects():
    current = [_track("b"), _track("d")]
    source = [_track(name, bpm=120 + index) for index, name in enumerate("abcd")]

    retained = retain_membership(source, current)

    assert [track.filePath for track in retained] == ["C:/music/b.mp3", "C:/music/d.mp3"]
    assert retained == [source[1], source[3]]
    assert retained[0] is source[1]


def test_ranking_refresh_fails_closed_when_a_current_track_is_missing():
    with pytest.raises(ValueError, match="fehlt im aktuellen Analyselauf"):
        retain_membership([_track("a")], [_track("missing")])


def test_refresh_retains_repeated_positions_from_one_updated_file():
    a, b = _track("a"), _track("b")
    assert retain_membership([a, b], [_track("a"), _track("b"), _track("a")]) == [a, b, a]


def test_successful_export_updates_history_atomically(tmp_path):
    path = tmp_path / "rotation.json"
    tracks = [_track("a"), _track("b")]

    history = record_successful_export(path, tracks, timestamp=1234)

    assert history["last_set"] == [_identity(track) for track in tracks]
    assert history["last_exported"] == {_identity(track): 1234 for track in tracks}
    assert load_history(path) == history
    assert json.loads(path.read_text(encoding="utf-8")) == history


def test_invalid_history_is_not_overwritten_by_export(tmp_path):
    path = tmp_path / "rotation.json"
    original = b"{invalid"
    path.write_bytes(original)

    with pytest.raises(ValueError):
        record_successful_export(path, [_track("a")], timestamp=1234)

    assert path.read_bytes() == original


def test_history_schema_rejects_duplicate_last_set_identity():
    with pytest.raises(ValueError):
        validate_history({
            "version": 1,
            "last_exported": {},
            "last_set": ["a", "a"],
        })


def _song(name, *, artist="Artist", suffix="mp3", bpm=126.0, **extra):
    return SimpleNamespace(filePath=f"C:/music/{name}.{suffix}", fileName=f"{name}.{suffix}",
                           artist=artist, title=name, bpm=bpm, **extra)


@pytest.mark.parametrize("length, new", [(1, 1), (2, 2), (30, 30), (40, 40), (50, 40), (80, 40)])
def test_next_list_is_all_new_while_there_are_enough_new_songs(length, new):
    pool = [_song(str(i)) for i in range(80)]
    previous = {song_key(track) for track in pool[:40]}
    for seed in range(5):
        selected, _ = select_tracks(pool, length, rng=random.Random(seed), previous=previous)
        songs = {song_key(track) for track in selected}
        assert len(songs) == length
        assert len(songs - previous) >= new


@pytest.mark.parametrize("before, after, new", [(30, 15, 15), (15, 30, 30), (15, 14, 14), (30, 40, 30)])
def test_rule_counts_on_the_new_list_when_lengths_differ(before, after, new):
    pool = [_song(str(i)) for i in range(60)]
    first, _ = select_tracks(pool, before, rng=random.Random(1))
    previous = {song_key(track) for track in first}
    # Die Wertung bevorzugt alte Titel; die Regel gilt trotzdem.
    second, _ = select_tracks(
        pool, after, rng=random.Random(2), previous=previous,
        compatibility=lambda a, b: 100 if song_key(b) in previous else 80)
    assert len({song_key(track) for track in second} - previous) >= new


def test_too_few_new_songs_are_reported_with_numbers():
    pool = [_song(str(i)) for i in range(22)]
    previous = {song_key(track) for track in pool[:15]}
    with pytest.raises(ValueError, match="mindestens 8.*Es gibt 7, es fehlen 1.*höchstens 14"):
        select_tracks(pool, 15, previous=previous)
    assert len(select_tracks(pool, 14, previous=previous)[0]) == 14


def test_same_song_in_another_file_is_not_new(monkeypatch):
    from hpg_core import pair_candidates
    monkeypatch.setattr(pair_candidates, "_phrase_points_usable", lambda track: True)
    original = _song("Track (Original Mix)", artist="Some One")
    copy = _song("track - original mix", artist="SOME  ONE", suffix="aiff")
    remix = _song("Track (Night Remix)", artist="Some One")
    assert song_key(original) == song_key(copy) != song_key(remix)
    assert song_pool([original, copy, remix]) == [original, remix]
    with pytest.raises(ValueError, match="Zu wenig neue Titel"):
        select_tracks([copy], 1, previous={song_key(original)})


@pytest.mark.parametrize("credit", ["feat. U-Prag", "(FT. U-Prag)", "[Featuring U-Prag]", "(feat. A, B) feat. A"])
def test_guest_before_a_bracket_is_ignored_but_remix_and_artists_count(credit):
    first = _song(f"King of the Night {credit} (Weekend Heroes Remix)", artist="DJ ft. Flippers")
    copy = _song("King of the Night (Weekend Heroes Remix)", artist="Flippers & DJ")
    assert song_key(first) == song_key(copy)
    assert song_key(first) != song_key(_song(copy.title, artist="DJ"))
    assert song_key(first) != song_key(_song("King of the Night", artist=copy.artist))
    assert song_key(first) != song_key(_song(f"King of the Night {credit} (Other Remix)", artist=first.artist))


@pytest.mark.parametrize("mark", ["'", "’"])
def test_possessive_in_the_remix_name_is_ignored(mark):
    assert (song_key(_song(f"Stilettos (Jerome Isma-Ae{mark}s Louboutin Mix)"))
            == song_key(_song("Stilettos (Jerome Isma-Ae Louboutin Mix)")))


@pytest.mark.parametrize("titles", [
    ("The Feat of Strength (Original Mix)", "The Feat of Courage (Original Mix)", "The (Original Mix)"),
    ("6 ft Under (Original Mix)", "6 ft Deep (Original Mix)", "6 (Original Mix)"),
    ("Let's Go (Original Mix)", "Let Go (Original Mix)"),
    ("Song (Let's Go) (Original Mix)", "Song (Let Go) (Original Mix)"),
    ("Song feat. Guest - West Remix (Extended Mix)", "Song feat. Guest - East Remix (Extended Mix)"),
    ("Song", "Song feat. Guest West Remix", "Song feat. Guest East Rework"),
    ("(Dio S Remix)", "(Dio Remix)"),
    ("Song (feat. X Remix)", "Song", "Song (feat. Y Remix)"),
    ("(feat. Guest)", "(feat. Other)", "Defeat"),
])
def test_different_songs_stay_different(titles):
    keys = {song_key(_song(title)) for title in titles}
    assert len(keys) == len(titles) and all(key.startswith("artist - ") for key in keys)


@pytest.mark.parametrize("artist, title", [("", "x"), ("Unknown Artist", "x"), ("x", ""), ("x", None)])
def test_missing_names_fall_back_to_the_file(artist, title):
    tracks = [SimpleNamespace(filePath=f"C:/music/{i}.mp3", artist=artist, title=title) for i in range(2)]
    assert song_key(tracks[0]) != song_key(tracks[1])


def test_copy_with_usable_downbeat_wins(monkeypatch):
    from hpg_core import pair_candidates
    monkeypatch.setattr(pair_candidates, "_phrase_points_usable", lambda track: track.anchor)
    plain, anchored, lost = (_song("a", anchor=False), _song("a", suffix="aiff", anchor=True),
                             _song("b", anchor=False))
    assert song_pool([plain, anchored, lost]) == [anchored, lost]
    assert song_pool([plain, anchored, lost], anchored=True) == [anchored]


def test_final_check_rejects_double_songs_and_too_many_old_ones():
    pool = [_song(str(i)) for i in range(4)]
    check_song_list(pool, 4, {song_key(track) for track in pool[:2]})
    with pytest.raises(ValueError, match="Zu wenig neue Titel"):
        check_song_list(pool, 4, {song_key(track) for track in pool[:3]})
    with pytest.raises(ValueError, match="Nur 1 von 2 verschiedenen"):
        check_song_list([pool[0], _song("0", suffix="aiff")], 2, ())


def test_last_songs_survive_a_restart_and_reject_garbage(tmp_path):
    path = tmp_path / "last.json"
    assert load_last_songs(path) == ()
    tracks = [_song("a"), _song("b")]
    record_last_songs(path, tracks)
    assert load_last_songs(path) == tuple(song_key(track) for track in tracks)
    for text in ("{", "[]", '{"songs": [1]}', '{"version": 1}'):
        path.write_text(text, encoding="utf-8")
        with pytest.raises(ValueError, match="nicht lesbar"):
            load_last_songs(path)


def test_last_songs_keep_the_list_before(tmp_path):
    path = tmp_path / "last.json"
    old, new = [_song("a"), _song("b")], [_song("c"), _song("d")]
    record_last_songs(path, old)
    assert load_last_songs(path, before=True) == ()
    record_last_songs(path, new, before=load_last_songs(path))
    assert load_last_songs(path) == tuple(map(song_key, new))
    assert load_last_songs(path, before=True) == tuple(map(song_key, old))
    # Dateien von vor dieser Änderung kennen die Liste davor nicht.
    path.write_text('{"version": 1, "songs": ["c"]}', encoding="utf-8")
    assert load_last_songs(path, before=True) == ()


def test_advice_never_suggests_a_shorter_list_without_new_songs():
    pool = [_song(str(i)) for i in range(4)]
    with pytest.raises(ValueError) as error:
        select_tracks(pool, 2, empty_history(), previous={song_key(track) for track in pool})
    assert "kürzere" not in str(error.value) and "mehr Musik" in str(error.value)


def test_a_repair_counts_only_new_pairs(tmp_path):
    from types import SimpleNamespace
    from hpg_core.playlist_selection import (
        load_transition_history, record_generated_transitions, transition_history_key,
    )
    a, b, c = (_song(name) for name in "abc")
    path = tmp_path / "pairs.json"

    def result(*tracks):
        return SimpleNamespace(tracks=tracks, recommendations=[SimpleNamespace(plan=1)] * (len(tracks) - 1))

    record_generated_transitions(path, result(a, b))
    record_generated_transitions(path, result(a, b, c), unchanged=(a, b))
    assert load_transition_history(path) == {transition_history_key(a, b): 1, transition_history_key(b, c): 1}
