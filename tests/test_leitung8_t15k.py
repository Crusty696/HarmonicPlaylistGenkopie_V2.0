"""Vorschauabbruch bis zur GUI-Freigabe mit echtem QThread ohne Audiozugriff."""
from threading import Event
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import Qt, QThread, pyqtSignal

import main
from hpg_core import render_selection_worker
from tests.test_leitung_t15k import card, triangle, win


class ControlledRenderer(QThread):
    clip_error = pyqtSignal(int, str)

    def __init__(self, result, index, parent, *, weighted_preview):
        super().__init__(parent)
        self.base_result = result
        self.index = index
        self.release = Event()
        self.cancelled = False
        self.late_error = False
        self.peaks, self.duration = [.1], 1.
        a, b = result.tracks[index:index + 2]
        spec = main.TransitionClipSpec.from_plan(result.recommendations[index].plan, a, b)
        self.selection = SimpleNamespace(playlist=result, boundary_index=index,
                                         spec=spec, audio=b"test")

    def run(self):
        # Erst die Testfreigabe beendet den Thread, auch nach request_cancel.
        if self.release.wait(10) and self.late_error:
            self.selection = None
            self.clip_error.emit(self.index, "Verspäteter Fehler")

    def request_cancel(self):
        self.cancelled = True

    def get_temp_dir(self):
        return None

    def get_temp_files(self):
        return []


@pytest.fixture
def workers(win, monkeypatch):
    created = []

    def create(*args, **kwargs):
        worker = ControlledRenderer(*args, **kwargs)
        created.append(worker)
        return worker

    monkeypatch.setattr(render_selection_worker, "RenderSelectionWorker", create)
    yield created
    for worker in tuple(win.mix_tips_panel._render_workers):
        worker.release.set()
        assert worker.wait(3000)


@pytest.mark.parametrize("late_error", [False, True])
@pytest.mark.parametrize("restart_first", [False, True])
def test_cancel_restart_and_retry_after_queued_finish(win, workers, qtbot, late_error, restart_first):
    result = win.current_generation_result
    panel = win.mix_tips_panel
    button = card(win, qtbot, 0)
    first, = workers
    first.late_error = late_error
    qtbot.waitUntil(first.isRunning)
    triangle(win, qtbot, 1)
    assert list(panel._preview_queue) == [1]
    qtbot.mouseClick(win.sidebar.buttons[0], Qt.MouseButton.LeftButton)
    restart = win.playlist_panel.restart_button
    assert restart.isVisible() and restart.isEnabled()
    qtbot.mouseClick(restart, Qt.MouseButton.LeftButton)
    assert win.current_generation_result is result
    assert win.run_state == main.RunState.PREVIEW
    assert not first.cancelled
    qtbot.mouseClick(win.status_bar.cancel_btn, Qt.MouseButton.LeftButton)
    assert first.cancelled and first.isRunning()
    assert not panel._preview_queue and not button.isEnabled()
    restart.click()
    triangle(win, qtbot, 0)
    assert win.run_state == main.RunState.CANCELLING
    assert win.current_generation_result is result and workers == [first]

    # Kein processEvents zwischen wait und Klick. finished ist noch eingereiht.
    first.release.set()
    assert first.wait(3000) and not first.isRunning()
    assert panel._render_worker is first
    restart.click()
    button.click()
    assert win.current_generation_result is result
    assert win.run_state == main.RunState.CANCELLING
    assert not win.endings and workers == [first]

    qtbot.waitUntil(lambda: win.run_state == main.RunState.CANCELLED)
    assert win.endings == [main.RunState.CANCELLED]
    assert win.status_bar.status_label.text() == "Übergangsvorschau abgebrochen."
    assert not panel._render_workers and panel._render_worker is None
    assert not panel._ram_preview_cache and not panel._preview_queue
    assert button.isEnabled() and "Fehler" not in button.text()
    assert win.analytics_panel.hearing_prepare_button.isEnabled()

    if restart_first:
        restart.click()
        assert win.run_state == main.RunState.IDLE
        assert win.current_generation_result is None and not win.playlist
        assert not panel._preview_transitions and not panel._preview_widgets
        win._publiziere_generation_result(result)
        assert win.mix_tips_panel is not panel
        panel = win.mix_tips_panel
        triangle(win, qtbot, 0)
    else:
        card(win, qtbot, 0)

    assert len(workers) == 2
    second = workers[-1]
    qtbot.waitUntil(second.isRunning)
    assert panel._render_worker is second and second.index == 0
    assert win.run_state == main.RunState.PREVIEW
    assert not win.analytics_panel.hearing_prepare_button.isEnabled()
    second.release.set()
    qtbot.waitUntil(lambda: win.run_state == main.RunState.SUCCESS)
    assert win.endings == [main.RunState.CANCELLED, main.RunState.SUCCESS]
    assert list(panel._ram_preview_cache) == [0]
    assert not panel._render_workers and not panel._preview_queue
    assert win.analytics_panel.hearing_prepare_button.isEnabled()
    win.playlist_panel.restart_button.click()
    assert win.run_state == main.RunState.IDLE
    assert not panel._ram_preview_cache and not panel._preview_widgets
    assert win.current_generation_result is None and not win.playlist
    assert len(workers) == 2
