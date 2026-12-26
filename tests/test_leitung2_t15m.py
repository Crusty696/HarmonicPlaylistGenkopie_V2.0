"""Kanonisch gleiche Tags bei Auswahl, Rotation und gespeicherten Schlüsseln."""

import json
from unicodedata import normalize

import pytest

from hpg_core.models import Track
from hpg_core.playlist_selection import (
    check_song_list, load_last_songs, record_last_songs, select_tracks, song_key, song_pool,
)


def _track(name, artist="DJ", title="Café"):
    return Track(name, name, artist=artist, title=title, bpm=138)


@pytest.mark.parametrize("artist,title", [
    ("DJ", "Café"),
    ("Björk", "Track"),
    ("Åsa", "Déjà Vu"),
    ("DJ", "한글"),
])
def test_canonical_duplicates(artist, title):
    first = _track("a.mp3", artist, title)
    other = _track("b.aiff", normalize("NFD", artist), normalize("NFD", title))
    assert song_key(first) == song_key(other)
    assert song_pool([first, other]) == [first]
    with pytest.raises(ValueError, match="Nur 1 von 2"):
        check_song_list([first, other], 2, ())


def test_old_nfc_key_counts_in_rotation(tmp_path):
    path = tmp_path / "last.json"
    raw = '{"version": 1, "songs": ["dj - café"], "before": ["björk - track"]}'
    path.write_text(raw, encoding="utf-8")
    old = load_last_songs(path)
    assert old == ("dj - café",)
    assert load_last_songs(path, before=True) == ("björk - track",)
    assert path.read_text(encoding="utf-8") == raw
    copy = _track("copy.aiff", title="Cafe\u0301")
    with pytest.raises(ValueError, match="Zu wenig neue Titel"):
        select_tracks([copy], 1, previous=old)


def test_nfd_record_keeps_existing_format(tmp_path):
    path = tmp_path / "last.json"
    record_last_songs(path, [_track("one", "Bjo\u0308rk", "Cafe\u0301"),
                             _track("two", "Björk", "Café")], before=("dj - cafe",))
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "version": 1, "songs": ["björk - café"], "before": ["dj - cafe"],
    }


def test_no_accent_guessing_or_path_normalization():
    assert song_key(_track("a", title="Cafe")) == "dj - cafe"
    assert song_key(_track("b", title="Café")) == "dj - café"
    a = _track("Café.mp3", artist="")
    b = _track("Cafe\u0301.mp3", artist="")
    assert song_key(a) == a.track_id != b.track_id == song_key(b)


def test_lossless_old_nfd_keys_are_read_without_rewriting_paths(tmp_path):
    path = tmp_path / "last.json"
    key = normalize("NFD", "dj - 한글")
    fallback = normalize("NFD", "C:/DJ - 한글.mp3")
    data = {"version": 1, "songs": [key, fallback], "before": [key, "dj - cafe"]}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_last_songs(path) == ("dj - 한글", fallback)
    assert load_last_songs(path, before=True) == ("dj - 한글", "dj - cafe")
    assert json.loads(path.read_text(encoding="utf-8")) == data
