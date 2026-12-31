"""Songvarianten in Auswahl, Schlussprüfung und Rotation ohne Zugriff auf Audio."""
from types import SimpleNamespace

import pytest

from hpg_core.models import Track
from hpg_core.playlist_selection import (
    SongHistoryError,
    check_song_list,
    checked_song_history,
    expand_song_keys,
    load_last_songs,
    record_last_songs,
    select_tracks,
    song_groups,
    song_identities,
    song_key,
    song_pool,
)

PCM_A = "ab12" * 16
PCM_B = "cdef" * 16


def _song(filename, title="Orbit", pcm=None, **measurements):
    fields = dict(beatgrid_source="audio", beatgrid_status="verified",
                  beatgrid_windows_checked=3, beatgrid_max_phase_error_ms=3.0,
                  bar_position_status="audio_estimate", downbeat_confidence=0.8)
    fields.update(measurements)
    track = Track(filename, filename, artist="DJ", title=title, bpm=130, **fields)
    track._pcm_identity = pcm
    return track


@pytest.mark.parametrize("invalid", [None, "", "a" * 63, "b" * 65, "g" * 64, PCM_A + "\n", b"a" * 64, 12])
def test_invalid_pcm_is_never_a_shared_identity(invalid):
    first = _song("original.mp3", pcm=invalid)
    remix = _song("remix.aif", "Orbit (Dawn Remix)", invalid)
    assert song_identities(first) == frozenset({song_key(first)})
    assert song_pool([first, remix]) == [first, remix]


def test_exact_pcm_connects_different_tags_and_preserves_song_key():
    first = _song("a.wav", "Orbit", PCM_A)
    other = _song("b.flac", "Another Title", PCM_A.upper())
    assert song_key(first) != song_key(other)
    assert song_identities(other) == frozenset({song_key(other), "pcm:" + PCM_A})
    assert song_pool([first, other]) == [first]
    with pytest.raises(ValueError, match="Nur 1 von 2"):
        check_song_list([first, other], 2, ())


def test_late_bridge_connects_groups_even_when_the_bridge_has_no_anchor():
    first = _song("a.wav", "Orbit", PCM_A)
    remix = _song("remix.mp3", "Orbit (Dawn Remix)")
    best = _song("b.flac", "Alternate", PCM_B, downbeat_confidence=0.95)
    bridge = _song("bridge.wav", "Orbit", PCM_B, downbeat_confidence=0.0)
    tracks = [first, remix, best, bridge]
    assert song_groups(tracks) == [[first, best, bridge], [remix]]
    assert song_pool(tracks, anchored=True) == [best, remix]
    assert expand_song_keys(tracks, {"absent", "pcm:" + PCM_A}) == frozenset({
        "absent", song_key(first), song_key(best), "pcm:" + PCM_A, "pcm:" + PCM_B,
    })
    with pytest.raises(ValueError, match="Nur 2 von 4"):
        check_song_list(tracks, 4, ())


@pytest.mark.parametrize("worse,better", [
    ({"downbeat_confidence": 0.0, "outro_covered": True}, {}),
    ({"beatgrid_max_phase_error_ms": -1.0}, {}),
    ({"beatgrid_max_phase_error_ms": float("nan")}, {}),
    ({"beatgrid_windows_checked": 1}, {}),
    ({}, {"mix_in_candidates": [{"t": 10}], "mix_out_candidates": [{"t": 160}]}),
    ({}, {"outro_covered": True}),
    ({}, {"downbeat_confidence": 0.9}),
    ({}, {"phrase_confidence": 0.9}),
    ({}, {"key_confidence": 0.9}),
    ({}, {"beatgrid_max_phase_error_ms": 1.0}),
])
def test_best_measured_copy_wins_regardless_of_file_order(worse, better):
    first = _song("a.wav", **worse)
    second = _song("b.aif", **better)
    assert song_pool([first, second]) == [second]
    assert song_pool([second, first]) == [second]


@pytest.mark.parametrize("length", [None, 0, 2, 10])
def test_select_tracks_counts_songs_and_keeps_first_copy_on_ties(length):
    first = _song("a.wav", pcm=PCM_A)
    same = _song("b.wav", "Different", PCM_A)
    remix = _song("c.mp3", "Orbit (Dawn Remix)", PCM_B)
    selected, report = select_tracks([same, first, remix], length)
    assert selected == [same, remix]
    assert report.selected == report.eligible == 2


def test_bad_bpm_copy_links_tags_to_pcm_without_becoming_selectable():
    first = _song("first.wav", "Orbit", PCM_A)
    link = _song("link.wav", "Orbit", PCM_B, downbeat_confidence=1.0)
    other = _song("other.wav", "Different", PCM_B, downbeat_confidence=.95)
    link.bpm = 0
    assert song_pool([first, link, other]) == [other]
    assert song_pool([first, other], catalog=[first, link, other]) == [other]
    assert song_pool([link]) == []


def test_unavailable_copy_may_link_only_available_tracks():
    first = _song("first.wav", "Orbit", PCM_A)
    missing = _song("gone.wav", "Orbit", PCM_B, downbeat_confidence=1.0)
    other = _song("other.wav", "Different", PCM_B, downbeat_confidence=.95)
    assert song_pool([first, other], catalog=[first, missing, other]) == [other]


def test_unanalysed_file_entries_do_not_require_anchor_fields():
    files = [SimpleNamespace(filePath=path, artist="A", title="Song", bpm=130)
             for path in ("a.wav", "b.wav")]
    assert song_pool(files) == files[:1]
    assert song_pool(files, anchored=True) == []


def test_export_rotation_remembers_discarded_copy_and_preserves_history(tmp_path):
    from hpg_core.playlist_selection import load_history, record_successful_export

    old = _song("old.wav", "Old", PCM_A)
    best = _song("best.wav", "Best", PCM_A, downbeat_confidence=.95)
    other = _song("other.wav", "Other")
    path = tmp_path / "export.json"
    history = record_successful_export(path, [old], timestamp=42)

    class First:
        def choices(self, population, weights, k):
            return [population[0]]

    selected, report = select_tracks([best, old, other], 1, history, rng=First())
    assert selected == [other]
    assert report.avoided_previous_set
    assert history == load_history(path)


def test_previous_title_identifies_better_copy_even_after_concurrent_publish(tmp_path):
    first = _song("a.wav", "Old Title", PCM_A)
    best = _song("b.wav", "Better Copy", PCM_A, downbeat_confidence=0.95)
    tracks = [best, first]
    previous = frozenset({song_key(first)})
    with pytest.raises(ValueError, match="Zu wenig neue Titel"):
        select_tracks(tracks, 1, previous=previous)
    path = tmp_path / "last.json"
    record_last_songs(path, [first])
    assert load_last_songs(path) == (song_key(first),)
    with pytest.raises(SongHistoryError, match="Quote neuer Titel"):
        with checked_song_history(path, [best], frozenset(), library=tracks):
            pytest.fail("Änderung der Vorgängerliste wurde übersehen")
    assert load_last_songs(path) == (song_key(first),)
