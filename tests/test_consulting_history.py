"""Vorgängerliste bei Auswahl, Übernahme und Speicherung einer festen Playlist schützen."""
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QApplication

import main
from hpg_core import playlist_selection
from hpg_core.playlist_selection import load_last_songs, song_key
from tests.fixtures.track_factories import make_track
from tests.test_main_workers import _window


@pytest.fixture
def fixed_history(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for key in ("PLAYLIST_HISTORY", "CANDIDATE_PREFERENCES", "CANDIDATE_CHOICES",
                "TOLERANCES", "UI_SETTINGS"):
        monkeypatch.setenv(f"HPG_{key}_FILE", str(tmp_path / f"{key}.json"))
    window = _window(qtbot, monkeypatch)
    window.resize(1280, 800)
    window.show()
    history = window._last_songs_file()
    assert history == tmp_path / "playlist_last_songs.json"
    assert not history.exists()
    tracks = []
    for i in range(30):
        path = tmp_path / f"synthetic-{i}.wav"
        path.touch()
        tracks.append(make_track(filePath=str(path), fileName=path.name, artist="DJ",
                                 title=f"Song {i}", genre="Techno", detected_genre="Techno", bpm=128.))
        if i % 2:
            tracks[-1].keyNote, tracks[-1].camelotCode = "E", "9A"

    def generate(length=15, pool=tracks[:15]):
        # Einstieg mit synthetischen Analyseergebnissen vor dem Qt-Playlistworker.
        window.analyzed_raw_tracks = list(pool)
        window._run_settings = dict(strategy="Harmonic Flow", bpm_tolerance=2.,
                                    advanced_params={}, playlist_length=length, verify_audio=False)
        window.on_ai_worker_finished()
        qtbot.waitUntil(lambda: window.playlist_worker is None, timeout=15000)
        QApplication.processEvents()
        return window.status_bar.status_label.text()

    first = generate()
    assert window.run_state == main.RunState.SUCCESS, first
    keys = set(map(song_key, window.playlist))
    assert len(keys) == 15 and keys == set(load_last_songs(history)), first
    return window, history, generate, tracks[15:]


def test_fixed_fifteen_with_damaged_history(fixed_history, monkeypatch):
    window, history, generate, _ = fixed_history
    original = window.current_generation_result
    order = tuple(window.playlist)
    keys = set(map(song_key, order))
    intact = history.read_bytes()
    control = generate()
    assert window.run_state == main.RunState.ERROR and "Zu wenig neue Titel" in control, control
    assert window.current_generation_result is original
    assert history.read_bytes() == intact

    assert intact.rstrip().endswith(b"}")
    damaged = intact.rstrip()[:-1]
    history.write_bytes(damaged)
    with pytest.raises(ValueError):
        load_last_songs(history)
    with monkeypatch.context() as patch:
        worker = Mock(wraps=main.PlaylistGenerationWorker)
        publish = Mock(wraps=window._publish_with_settings)
        patch.setattr(main, "PlaylistGenerationWorker", worker)
        patch.setattr(window, "_publish_with_settings", publish)
        status = generate()
        assert window.run_state == main.RunState.ERROR, status
        worker.assert_not_called()
        publish.assert_not_called()
    assert "titelliste" in status.lower() and "quote" in status.lower(), status
    assert "nicht" in status.lower() and "prüf" in status.lower(), status
    assert window.current_generation_result is original
    assert tuple(window.playlist) == order
    assert history.read_bytes() == damaged

    # „Alle“ verwendet und ersetzt die Vorgängerliste fester Länge nicht.
    all_status = generate(0)
    assert window.run_state == main.RunState.SUCCESS, all_status
    assert window.current_generation_result is not original
    assert len(window.playlist) == 15 and set(map(song_key, window.playlist)) == keys
    assert history.read_bytes() == damaged


@pytest.mark.parametrize("change", ["damaged", "different-valid-list", "missing"])
def test_history_changes_during_worker(fixed_history, monkeypatch, change):
    window, history, generate, next_tracks = fixed_history
    original = window.current_generation_result
    order = tuple(window.playlist)
    previous = frozenset(load_last_songs(history))
    assert previous.isdisjoint(map(song_key, next_tracks))
    run = main.PlaylistGenerationWorker.run
    observed = []
    intact = history.read_bytes()
    moved = history.with_suffix(".moved")

    def change_then_run(worker):
        # Die Auswahl kennt noch den ersten Stand. Eine zweite gültige Liste
        # mit genau den neuen 15 Titeln macht die geplante Auswahl unzulässig.
        if change == "damaged":
            history.write_bytes(b'{"songs":[')
        elif change == "missing":
            history.rename(moved)
        else:
            playlist_selection.record_last_songs(history, next_tracks)
        observed.append((worker.previous_songs, history.read_bytes() if history.exists() else None))
        run(worker)

    publish = Mock(wraps=window._publish_with_settings)
    monkeypatch.setattr(main.PlaylistGenerationWorker, "run", change_then_run)
    monkeypatch.setattr(window, "_publish_with_settings", publish)
    status = generate(pool=next_tracks)
    assert len(observed) == 1 and observed[0][0] == previous
    assert window.run_state == main.RunState.ERROR, status
    assert "Übergangsplanung" not in status and "Quote" in status, status
    publish.assert_not_called()
    assert window.current_generation_result is original
    assert tuple(window.playlist) == order
    if change == "missing":
        assert not history.exists() and moved.read_bytes() == intact
    else:
        assert history.read_bytes() == observed[0][1]


def test_concurrent_history_meeting_quota_becomes_before(fixed_history, monkeypatch):
    window, history, generate, next_tracks = fixed_history
    original = window.current_generation_result
    previous = frozenset(load_last_songs(history))
    # Sieben bekannte und acht neue Titel erfüllen die Quote gerade noch.
    concurrent = list(window.playlist[:8]) + next_tracks[:7]
    expected = tuple(map(song_key, concurrent))
    run = main.PlaylistGenerationWorker.run
    observed = []

    def replace_then_run(worker):
        observed.append(worker.previous_songs)
        playlist_selection.record_last_songs(history, concurrent)
        run(worker)

    monkeypatch.setattr(main.PlaylistGenerationWorker, "run", replace_then_run)
    status = generate(pool=next_tracks)
    assert observed == [previous]
    assert window.run_state == main.RunState.SUCCESS, status
    assert window.current_generation_result is not original
    assert set(map(song_key, window.playlist)) == set(map(song_key, next_tracks))
    assert load_last_songs(history) == tuple(map(song_key, window.playlist))
    assert load_last_songs(history, before=True) == expected
    assert "7 von 15 Titeln waren schon in der letzten Liste" in status
    assert "Die letzte Liste hat sich während der Suche geändert." in status


@pytest.mark.parametrize("timeout", [False, True], ids=["damaged", "timeout"])
def test_history_at_write_lock(fixed_history, monkeypatch, timeout):
    window, history, generate, next_tracks = fixed_history
    original = window.current_generation_result
    order = tuple(window.playlist)
    intact = history.read_bytes()
    publish = Mock(wraps=window._publish_with_settings)
    monkeypatch.setattr(window, "_publish_with_settings", publish)
    lock = playlist_selection.file_lock
    damaged = b'{"songs":['
    injected = []

    @contextmanager
    def damage_on_entry(path, *args, **kwargs):
        with lock(path, *args, **kwargs) as held:
            if Path(path) == Path(f"{history}.lock") and not injected:
                # Der Speicherpfad sieht die Beschädigung erstmals unter der echten Sperre.
                history.write_bytes(damaged)
                injected.append(True)
            yield held

    if timeout:
        monkeypatch.setattr(playlist_selection, "_LOCK_TIMEOUT", 0.05)
        with lock(f"{history}.lock"):
            status = generate(pool=next_tracks)
        assert history.read_bytes() == intact, status
        assert history.name in status, status
    else:
        monkeypatch.setattr(playlist_selection, "file_lock", damage_on_entry)
        status = generate(pool=next_tracks)
        assert injected, status
        assert history.read_bytes() == damaged, status
    assert "Quote neuer Titel nicht prüfbar" in status and "Übergangsplanung" not in status, status
    assert window.run_state == main.RunState.ERROR, status
    publish.assert_not_called()
    assert window.current_generation_result is original
    assert tuple(window.playlist) == order
