"""Echte Qt-Klicks mit steuerbarem Renderende, ohne Audio oder Kindprozess."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtMultimedia import QMediaPlayer

import main
from hpg_core import hearing_playback, render_selection_worker
from hpg_core.playlist import rebuild_result_for_order
from hpg_core.ui import preview_widgets
from tests.fixtures.track_factories import make_track
from tests.test_main_workers import _window
from tests.test_transition_repair import make_set


class Renderer(QObject):
    finished = pyqtSignal()
    clip_error = pyqtSignal(int, str)

    def __init__(self, result, index, parent, *, weighted_preview):
        super().__init__(parent)
        self.base_result, self.index = result, index
        self.selection = None
        self.running = self.cancelled = False
        self.peaks, self.duration = [.1], 1.

    def start(self):
        self.running = True

    def isRunning(self):
        return self.running

    def request_cancel(self):
        self.cancelled = True

    def wait(self, timeout):
        return True

    def get_temp_files(self):
        return []

    def get_temp_dir(self):
        return None

    def finish(self, *, swap=False, error=False):
        assert self.running
        if error:
            self.clip_error.emit(self.index, "Renderfehler")
        else:
            result = self.base_result
            if swap:
                edge = result.boundaries[self.index]
                alternative = next(c for c in edge.snapshots if c.key != edge.selected.key)
                result = rebuild_result_for_order(
                    result, [o.occurrence_id for o in result.occurrences],
                    fixed_candidate=(self.index, alternative), reserve_index=self.index)
                assert result.recommendations[self.index].plan != self.base_result.recommendations[self.index].plan
            a, b = result.tracks[self.index:self.index + 2]
            spec = main.TransitionClipSpec.from_plan(result.recommendations[self.index].plan, a, b)
            self.selection = SimpleNamespace(playlist=result, boundary_index=self.index,
                                             spec=spec, audio=bytes([self.index]) * 4)
        self.running = False
        self.finished.emit()


@pytest.fixture
def win(monkeypatch, qtbot, tmp_path):
    monkeypatch.setenv("HPG_TOLERANCES_FILE", str(tmp_path / "tolerances.json"))
    monkeypatch.setattr(render_selection_worker, "RenderSelectionWorker", Renderer)
    monkeypatch.setattr(main.MixTipsPanel, "_preview_source_signature", lambda self, i: (i, i+1))
    player = Mock(PlaybackState=QMediaPlayer.PlaybackState)
    player.return_value.playbackState.return_value = QMediaPlayer.PlaybackState.StoppedState
    monkeypatch.setattr(preview_widgets, "QMediaPlayer", player)
    monkeypatch.setattr(preview_widgets, "QAudioOutput", Mock())
    monkeypatch.setattr(preview_widgets, "release_player_source", Mock())
    window = _window(qtbot, monkeypatch)
    tracks = [make_track(filePath=str(tmp_path / f"{i}.wav"), fileName=f"{i}.wav",
                         title=str(i)) for i in range(6)]
    for track in tracks:
        point = track.mix_out_candidates[0]
        track.mix_out_candidates.append(replace(point, t=point.t + 15.))
    result = make_set(*tracks)
    assert all(r.plan for r in result.recommendations)
    window._publiziere_generation_result(result)
    window.resize(1650, 1000)
    window.show()
    qtbot.waitUntil(window.isVisible)
    window.endings = []
    end = window._finish_run

    def finish(state, message):
        window.endings.append(state)
        end(state, message)

    monkeypatch.setattr(window, "_finish_run", finish)
    yield window
    for worker in window.mix_tips_panel._render_workers:
        worker.running = False
    window._verified_edit_worker = None


def card(win, qtbot, index, *, render=True):
    qtbot.mouseClick(win.sidebar.buttons[1], Qt.MouseButton.LeftButton)
    panel = win.mix_tips_panel
    entry = panel.transition_list._cards[index]
    panel.transition_list._scroll.ensureWidgetVisible(entry)
    qtbot.mouseClick(entry, Qt.MouseButton.LeftButton)
    assert panel.selected_transition() == index
    button = panel._preview_buttons[index]
    panel.scroll.ensureWidgetVisible(button)
    assert button.isVisible()
    if render:
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    return button


def triangle(win, qtbot, index):
    qtbot.mouseClick(win.sidebar.buttons[0], Qt.MouseButton.LeftButton)
    table = win.playlist_panel.table
    cell = table.model().index(index + 1, main.PlaylistColumn.TRANSITION)
    assert cell.data(main.TransitionScoreDelegate.PREVIEW_ROLE)
    table.scrollTo(cell)
    rect = table.visualRect(cell)
    point = rect.center()
    point.setX(rect.left() + 12)
    assert table.viewport().rect().contains(point)
    qtbot.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)


@pytest.mark.parametrize("swap", [False, True])
def test_five_cards_one_batch(win, qtbot, swap):
    for i in range(5):
        card(win, qtbot, i)
    assert list(win.mix_tips_panel._preview_queue) == [1, 2, 3, 4]
    for i in range(5):
        panel = win.mix_tips_panel
        assert panel.selected_transition() == 4
        assert win.run_state == main.RunState.PREVIEW and not win.endings
        assert panel._render_worker.index == i
        panel._render_worker.finish(swap=swap and i == 2)
    assert win.endings == [main.RunState.SUCCESS]
    assert list(win.mix_tips_panel._ram_preview_cache) == list(range(5))
    assert win.mix_tips_panel._preview_batch_successes == 5


def test_triangle_queues_once_and_tolerates_error(win, qtbot):
    for index in (0, 1, 1, 2):
        triangle(win, qtbot, index)
    panel = win.mix_tips_panel
    assert list(panel._preview_queue) == [1, 2]
    panel._render_worker.finish(error=True)
    panel._render_worker.finish(swap=True)
    win.mix_tips_panel._render_worker.finish()
    assert win.endings == [main.RunState.PARTIAL]
    assert win.mix_tips_panel._preview_batch_failures == 1
    assert win.mix_tips_panel._preview_batch_successes == 2


@pytest.mark.parametrize("problem", ["source", "publish", "install"])
def test_no_success_before_installation(win, qtbot, monkeypatch, problem):
    panel = win.mix_tips_panel
    buttons = [card(win, qtbot, i) for i in (0, 1)]
    if problem == "source":
        monkeypatch.setattr(panel, "_preview_source_signature", Mock(side_effect=[(0, 1), None]))
    elif problem == "publish":
        monkeypatch.setattr(win, "_publiziere_generation_result", Mock(side_effect=ValueError("Plan")))
    else:
        monkeypatch.setattr(panel, "_show_ram_preview", Mock(side_effect=ValueError("Audio")))
    panel._render_worker.finish(swap=problem == "publish")
    assert win.endings == [main.RunState.ERROR]
    assert all(button.isEnabled() for button in buttons)
    assert not panel._ram_preview_cache and not panel._preview_queue


def test_cancel_drains_before_new_card(win, qtbot):
    panel = win.mix_tips_panel
    first, waiting = [card(win, qtbot, i) for i in (0, 1)]
    worker = panel._render_worker
    qtbot.mouseClick(win.status_bar.cancel_btn, Qt.MouseButton.LeftButton)
    assert worker.cancelled and not panel._preview_queue
    lazy = card(win, qtbot, 2, render=False)
    assert not any(b.isEnabled() for b in (first, waiting, lazy))
    triangle(win, qtbot, 3)
    assert win.sidebar.current_index == 0
    worker.finish()
    assert win.endings == [main.RunState.CANCELLED]
    assert not panel._ram_preview_cache
    assert all(b.isEnabled() for b in (first, waiting, lazy))
    card(win, qtbot, 2)
    panel._render_worker.finish()
    assert win.run_state == main.RunState.SUCCESS


@pytest.mark.parametrize("state", [main.RunState.AUDIO, main.RunState.AI, main.RunState.PLAYLIST])
def test_busy_blocks_existing_and_lazy_cards(win, qtbot, state):
    current = card(win, qtbot, 0, render=False)
    if state == main.RunState.PLAYLIST:
        win._verified_edit_worker = Mock()
    win._set_run_state(state)
    lazy = card(win, qtbot, 1)
    assert not current.isEnabled() and not lazy.isEnabled()
    assert not win.mix_tips_panel._render_workers


def test_eviction_restores_card_and_allows_retry(win, qtbot, monkeypatch):
    monkeypatch.setattr(hearing_playback, "MAX_PLAYBACK_BYTES", 8)
    panel = win.mix_tips_panel
    for index in range(3):
        card(win, qtbot, index)
    for _ in range(3):
        panel._render_worker.finish()
    assert list(panel._ram_preview_cache) == [1, 2]
    assert 0 not in panel._preview_widgets and 0 not in panel._ram_preview_sources
    assert card(win, qtbot, 0, render=False).isEnabled()
    card(win, qtbot, 0)
    assert panel._render_worker.index == 0


def test_too_large_clip_cannot_report_success(win, qtbot, monkeypatch):
    monkeypatch.setattr(hearing_playback, "MAX_PLAYBACK_BYTES", 3)
    button = card(win, qtbot, 0)
    panel = win.mix_tips_panel
    panel._render_worker.finish()
    assert not panel._ram_preview_cache
    assert win.endings == [main.RunState.ERROR]
    assert button.isEnabled()


def test_no_parallel_preview_during_edit_or_close(win, qtbot):
    panel = win.mix_tips_panel
    card(win, qtbot, 0)
    win._verified_edit_worker = Mock()
    card(win, qtbot, 1)
    triangle(win, qtbot, 2)
    assert win.sidebar.current_index == 0 and not panel._preview_queue
    win._verified_edit_worker = None
    win._close_pending = True
    try:
        card(win, qtbot, 2)
        triangle(win, qtbot, 3)
        assert win.sidebar.current_index == 0 and not panel._preview_queue
    finally:
        win._close_pending = False


def test_swap_ends_with_failure_after_success(win, qtbot, monkeypatch):
    for i in (0, 1):
        card(win, qtbot, i)
    win.mix_tips_panel._render_worker.finish()
    assert not win.endings
    monkeypatch.setattr(main.MixTipsPanel, "_show_ram_preview", Mock(side_effect=ValueError("Audio")))
    win.mix_tips_panel._render_worker.finish(swap=True)
    assert win.endings == [main.RunState.PARTIAL]
    assert win.mix_tips_panel._preview_batch_successes == 1
    assert win.mix_tips_panel._preview_batch_failures == 1


def test_cancel_late_result_without_window(win, qtbot):
    panel = win.mix_tips_panel
    button = card(win, qtbot, 0)
    panel.preview_state_changed.disconnect(win._on_preview_state_changed)
    panel.cancel_previews()
    assert not button.isEnabled()
    panel._render_worker.finish()
    assert button.isEnabled() and not panel._ram_preview_cache


def test_close_during_delivery_never_announces_success(win, qtbot):
    card(win, qtbot, 0)
    panel = win.mix_tips_panel
    win._close_pending = True
    try:
        panel._render_worker.finish()
        assert not panel._ram_preview_cache and not win.endings
        assert not panel._preview_batch_successes
    finally:
        win._close_pending = False


def test_source_changes_while_new_panel_is_built(win, qtbot, monkeypatch):
    card(win, qtbot, 0)
    old = win.mix_tips_panel
    publish = win._publiziere_generation_result

    def change_source(result):
        publish(result)
        monkeypatch.setattr(win.mix_tips_panel, "_preview_source_signature", lambda i: None)

    monkeypatch.setattr(win, "_publiziere_generation_result", change_source)
    old._render_worker.finish(swap=True)
    assert win.mix_tips_panel is not old
    assert not win.mix_tips_panel._ram_preview_cache
    assert win.endings == [main.RunState.ERROR]


def test_success_then_render_failure_is_partial(win, qtbot):
    first = card(win, qtbot, 0)
    second = card(win, qtbot, 1)
    panel = win.mix_tips_panel
    panel._render_worker.finish()
    assert not win.endings and first.isEnabled() and not second.isEnabled()
    panel._render_worker.finish(error=True)
    assert win.endings == [main.RunState.PARTIAL]
    assert second.isEnabled() and list(panel._ram_preview_cache) == [0]


def test_preview_cancel_status_after_renderer_cleanup(win, qtbot):
    card(win, qtbot, 0)
    worker = win.mix_tips_panel._render_worker
    qtbot.mouseClick(win.status_bar.cancel_btn, Qt.MouseButton.LeftButton)
    assert win.run_state == main.RunState.CANCELLING
    worker.finish()
    assert win.status_bar.status_label.text() == "Übergangsvorschau abgebrochen."
    win._set_run_state(main.RunState.AUDIO)
    win.worker = Mock()
    win.cancel_analysis()
    win.worker.request_cancel.assert_called_once()
    win._cleanup_analysis_worker(win.worker)
    assert win.status_bar.status_label.text() == "Analyse abgebrochen."
