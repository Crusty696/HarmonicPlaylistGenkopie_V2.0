"""Fortschrittsanzeige nach abgewiesenem Ctrl+R-Workerstart im geladenen Set."""
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt

import main
from hpg_core.models import Track
from hpg_core.saved_set import save_result
from tests.test_gui_einbau import _window
from tests.test_transition_repair import make_set


@pytest.mark.parametrize("available", [True, False], ids=["lesbar", "fehlend"])
def test_saved_set_ctrl_r_start_failure_restores_idle_progress(
    qtbot, monkeypatch, tmp_path, available
):
    window = _window(qtbot, monkeypatch, tmp_path)
    monkeypatch.setattr(main.candidate_choices, "snapshot", dict)
    monkeypatch.setattr(main, "get_error_reporter", Mock())
    monkeypatch.setattr(main.QMessageBox, "warning", lambda _, title, text: pytest.fail(text))
    source = tmp_path / "synthetisch.wav"
    if available:
        source.touch()
    path = tmp_path / "vorher.hpgset"
    save_result(path, make_set(Track(str(source), source.name, duration=120., bpm=128.,
                                     analysis_mode="librosa_full_or_tail")))
    window.open_saved_set(str(path))
    old = window.current_generation_result
    assert old is not None and window._replacement_from_cache
    assert "Gespeicherte Playlist geladen" in window.status_bar.status_label.text()
    progress = window.library_panel.progress_widget
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    assert progress.percent_label.isVisible()
    assert progress.percent_label.text() == "0,00 %"
    step = progress.steps[2]
    idle_style = step.styleSheet()
    start = Mock(side_effect=RuntimeError("Sortierstart blockiert"))
    monkeypatch.setattr(main.PlaylistGenerationWorker, "start", start)
    qtbot.keyClick(window, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
    start.assert_called_once()
    assert window.run_state == main.RunState.ERROR
    assert "Sortierstart blockiert" in window.status_bar.status_label.text()
    assert window.playlist_worker is None and not window._run_is_active()
    assert window.current_generation_result is old and window._run_settings is None
    panel = window.playlist_panel
    assert panel._table_stack.currentWidget() is panel.table
    assert window.toolbar.generate_btn.isEnabled()
    assert window.toolbar.export_btn.isEnabled() is available
    assert panel.export_button.isEnabled() is available
    assert window.status_bar.progress_bar.isHidden() and window.status_bar.cancel_btn.isHidden()
    assert progress.percent_label.isVisible()
    qtbot.mouseClick(progress.log_toggle, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(step.isVisible)
    label = step.layout().itemAt(0).widget()
    assert label.isVisible() and "SORTIERUNG" in label.text()
    observed = (progress.progress_bar.value(), progress.percent_label.text(),
                progress._step_states[2], step.styleSheet() == idle_style)
    progress.log_details.close()
    assert observed == (0, "0,00 %", "inactive", True)
