"""Der Austausch markierter Titel folgt der Laufsperre auch nach Panelwechsel."""
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QThread

import main
from tests.fixtures.track_factories import make_track
from tests.test_main_workers import _window
from tests.test_transition_repair import make_set


@pytest.fixture
def published(qtbot, monkeypatch, tmp_path):
    window = _window(qtbot, monkeypatch)
    result = make_set(*(make_track(filePath=str(tmp_path / name), fileName=name, bpm=128.)
                        for name in ("a.wav", "b.wav")))
    window._publiziere_generation_result(result)
    assert window.playlist_panel.replace_button.isEnabled()
    return window


@pytest.mark.parametrize("state", sorted(main.ACTIVE_RUN_STATES, key=lambda state: state.value))
def test_replace_locked_across_publication(published, state, monkeypatch):
    window = published
    repair = Mock()
    monkeypatch.setattr(window, "_on_transition_repair_requested", repair)
    first = window.playlist_panel
    window._set_run_state(state)
    window.status_bar.set_status("Lauf aktiv")
    first.table.clearSelection()
    first.replace_button.click()
    assert window.status_bar.status_label.text() == "Lauf aktiv"
    assert not first.replace_button.isEnabled()
    window._publiziere_generation_result(window.current_generation_result)
    panel = window.playlist_panel
    assert panel is not first
    assert not panel.replace_button.isEnabled()
    panel.table.selectRow(0)
    panel.replace_button.click()
    repair.assert_not_called()
    window._finish_run(main.RunState.CANCELLED, "Ende")
    assert panel.replace_button.isEnabled()
    panel.replace_button.click()
    repair.assert_called_once_with((0,), "positions")


def test_queued_replace_preserves_status(published):
    published._set_run_state(main.RunState.AUDIO)
    published.playlist_panel.table.clearSelection()
    published.status_bar.set_status("Analyse läuft")
    published.playlist_panel.replace_requested.emit()
    assert published.status_bar.status_label.text() == "Analyse läuft"


def test_replace_disabled_without_playlist(qtbot, monkeypatch):
    window = _window(qtbot, monkeypatch)
    assert not window.playlist_panel.replace_button.isEnabled()
    window._set_run_state(main.RunState.ERROR)
    assert not window.playlist_panel.replace_button.isEnabled()


def test_replace_waits_for_thread_cleanup(published, qtbot):
    window = published
    thread = QThread(window)
    window.playlist_worker = thread
    thread.finished.connect(lambda: window._cleanup_playlist_worker(thread))
    window._set_run_state(main.RunState.PLAYLIST)
    thread.start()
    try:
        qtbot.waitUntil(thread.isRunning)
        window._finish_run(main.RunState.ERROR, "Fehler")
        assert not window.playlist_panel.replace_button.isEnabled()
    finally:
        thread.quit()
        assert thread.wait(3000)
        qtbot.waitUntil(lambda: window.playlist_worker is None)
    assert window.playlist_panel.replace_button.isEnabled()


@pytest.mark.parametrize("action", ["cohort", "prepare", "apply", "open"])
def test_replace_follows_hearing_run_guard(published, action):
    worker = Mock()
    assert published._start_hearing_worker(worker, action)
    try:
        assert published.playlist_panel.replace_button.isEnabled() == (action == "open")
    finally:
        published._cleanup_hearing_worker(worker)
    assert published.playlist_panel.replace_button.isEnabled()
