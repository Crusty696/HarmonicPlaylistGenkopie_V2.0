"""Status der Dreierserie bei Historienfehler und Abbruch zwischen zwei Sets."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import main
from hpg_core import playlist_selection, saved_set
from tests.fixtures.track_factories import make_track
from tests.test_main_workers import _window
from tests.test_reparatur_oberflaeche import _evidence
from tests.test_transition_repair import make_set


@pytest.fixture
def series(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HPG_PLAYLIST_HISTORY_FILE", str(tmp_path / "history.json"))
    window = _window(qtbot, monkeypatch)
    monkeypatch.setattr(main.PlaylistGenerationWorker, "start", lambda self: None)
    monkeypatch.setattr(main.M3U8Exporter, "export", Mock(return_value=SimpleNamespace(status="success")))
    monkeypatch.setattr(saved_set, "save_result", Mock())
    monkeypatch.setattr(window, "grab", Mock())
    # Nur den Folgetimer im Hauptmodul kontrollieren. Die Qt-Signale bleiben echt.
    pending = []

    class SeriesTimer(main.QTimer):
        @staticmethod
        def singleShot(ms, fn):
            if getattr(fn, "__name__", "") != "_sync_candidate_check":  # Eigene Tests.
                pending.append(fn)

    monkeypatch.setattr(main, "QTimer", SeriesTimer)
    tracks = []
    for i in range(100):
        path = tmp_path / f"synthetic-{i}.wav"
        path.touch()
        tracks.append(make_track(filePath=str(path), fileName=path.name, title=f"Song {i}",
                                 genre="Techno", detected_genre="Techno", bpm=128.0))
    window.analyzed_raw_tracks = tracks
    window._run_settings = dict(strategy="Harmonic Flow", bpm_tolerance=2., advanced_params={},
                                collection_original=(62, False), collection_set_length=15,
                                playlist_length=15, verify_audio=True)
    window.on_ai_worker_finished()

    def publish(length):
        worker = window.playlist_worker
        assert worker.selection_length == length and worker.verify_audio
        worker.audio_evidence = _evidence(length - 1, full=True)
        result = make_set(*tracks[:length])
        worker.generation_done.emit(result)
        worker.finished.emit()
        assert window.current_generation_result is result, window.status_bar.status_label.text()
        assert window.playlist_worker is None
        assert len(pending) == int(length < 100)

    return window, publish, pending


def test_collection_preserves_first_song_history_warning(series, monkeypatch):
    window, publish, pending = series
    with monkeypatch.context() as patch:
        failed = Mock(side_effect=TimeoutError("Titelsperre Stufe eins"))
        patch.setattr(playlist_selection, "record_last_songs", failed)
        publish(15)
        failed.assert_called_once()
    for length in (30, 100):
        pending.pop()()
        publish(length)
    status = window.status_bar.status_label.text()
    assert "Drei Sets gespeichert" in status
    assert "Titelliste nicht gespeichert" in status, status


def test_collection_cancel_after_cleanup_keeps_terminal_status(series):
    window, publish, pending = series
    publish(15)
    assert window._run_is_active()
    window.cancel_analysis()
    pending.pop()()
    assert window.playlist_worker is None
    assert window.run_state == main.RunState.CANCELLED
    assert not window._run_is_active()
    assert len(playlist_selection.load_history(window._playlist_history_file())["last_set"]) == 15
    status = window.status_bar.status_label.text()
    assert "abgebrochen" in status.lower(), status
