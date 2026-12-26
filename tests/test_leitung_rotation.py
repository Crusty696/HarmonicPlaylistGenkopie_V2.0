"""Nur eine neu generierte Playlist fester Länge hat eine Vorgängerliste."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import main
from hpg_core.models import Track
from hpg_core.playlist import generate_playlist_result
from hpg_core.playlist_selection import song_key
from tests.test_main_workers import _window, _export_source, _playlist_result_publish_stub


@pytest.mark.parametrize("resort", [False, True])
def test_all_edit_ignores_fixed_history(qtbot, monkeypatch, tmp_path, resort):
    window = _window(qtbot, monkeypatch)
    monkeypatch.setattr(window, "_playlist_history_file", lambda: tmp_path / "history.json")
    monkeypatch.setattr(window, "_publiziere_generation_result", _playlist_result_publish_stub(window))
    a, b, c = [Track(_export_source(tmp_path, n + ".wav"), n, artist="DJ", title=n, bpm=128.)
               for n in "abc"]
    window._remember_songs([a])
    window._remember_songs([b])
    assert window._songs_before([b]) == {song_key(a)}
    path = window._last_songs_file()
    before = path.read_bytes()
    result = generate_playlist_result([b], "Harmonic Flow", 2.0)
    for preserve in ([False, True] if resort else [False]):
        window._run_settings = {"preserve_playlist_membership": preserve, "playlist_length": 15 if preserve else 0}
        window.playlist_worker = SimpleNamespace(selection_length=0, isRunning=lambda: False)
        window._set_run_state(main.RunState.PLAYLIST)
        window._on_playlist_generation_done(result, window.playlist_worker)
        assert window.run_state == main.RunState.SUCCESS
    assert not window._songs_before([b])
    window._remember_songs([c], replacing=[b])
    assert path.read_bytes() == before


def test_all_excluded_from_history_even_if_unreadable(qtbot, monkeypatch, tmp_path):
    window = _window(qtbot, monkeypatch)
    monkeypatch.setattr(window, "_publiziere_generation_result", _playlist_result_publish_stub(window))
    track = Track(_export_source(tmp_path, "one.wav"), "one", bpm=130.)
    result = generate_playlist_result([track], "Harmonic Flow", 2.0)
    window._run_settings = {"playlist_length": 0}
    worker = SimpleNamespace(selection_length=0, isRunning=lambda: False)
    window.playlist_worker = worker
    window._on_playlist_generation_done(result, worker)
    monkeypatch.setattr(window, "_last_songs_file", Mock(side_effect=AssertionError("Alle")))
    assert not window._songs_before([track])
    window._remember_songs([track], replacing=[track])
