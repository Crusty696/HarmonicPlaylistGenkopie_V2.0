"""Ctrl+O nach einem gescheiterten Sortierlauf eines anderen Sets."""
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt

import main
from hpg_core.models import Track
from hpg_core.run_state import RUN_STATE_GUIDANCE, RunState
from hpg_core.saved_set import save_result
from tests.test_gui_einbau import _window
from tests.test_transition_repair import make_set


@pytest.fixture(params=["online", "offline"])
def reopened(qtbot, monkeypatch, tmp_path, request):
    monkeypatch.setattr(main.candidate_choices, "snapshot", dict)
    monkeypatch.setattr(main, "get_error_reporter", Mock())
    warning = Mock()
    monkeypatch.setattr(main.QMessageBox, "warning", warning)
    paths = []
    for name in ("vorher", "danach"):
        source = tmp_path / f"{name}.wav"
        if name == "vorher" or request.param == "online":
            source.touch()
        path = tmp_path / f"{name}.hpgset"
        save_result(path, make_set(Track(str(source), source.name, duration=120., bpm=128.,
                                         analysis_mode="librosa_full_or_tail")))
        paths.append((str(path), "HPG-Set (*.hpgset)"))
    choose = Mock(side_effect=paths)
    monkeypatch.setattr(main.QFileDialog, "getOpenFileName", choose)
    window = _window(qtbot, monkeypatch, tmp_path)
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    ctrl = Qt.KeyboardModifier.ControlModifier
    qtbot.keyClick(window, Qt.Key.Key_O, ctrl)
    assert window.current_generation_result.tracks[0].fileName == "vorher.wav"
    start = Mock(side_effect=RuntimeError("Sortierstart blockiert"))
    monkeypatch.setattr(main.PlaylistGenerationWorker, "start", start)
    qtbot.keyClick(window, Qt.Key.Key_R, ctrl)
    start.assert_called_once()
    assert window.run_state == RunState.ERROR
    label = window.status_bar.status_label
    assert "Sortierstart blockiert" in label.text()
    assert label.toolTip() == label.text()
    assert label.accessibleDescription() == RUN_STATE_GUIDANCE[RunState.ERROR]
    qtbot.keyClick(window, Qt.Key.Key_O, ctrl)
    assert choose.call_count == 2
    warning.assert_not_called()
    assert window.current_generation_result.tracks[0].fileName == "danach.wav"
    assert ("Export gesperrt" in window.status_bar.status_label.text()) == (request.param == "offline")
    return window


def test_ctrl_o_replaces_error_text_and_tooltip(reopened):
    label = reopened.status_bar.status_label
    assert "Gespeicherte Playlist geladen" in label.text()
    assert "Sortierstart blockiert" not in label.text()
    assert label.toolTip() == label.text()


def test_ctrl_o_does_not_keep_previous_run_error(reopened):
    assert reopened.run_state == RunState.IDLE


def test_ctrl_o_does_not_describe_previous_error(reopened):
    label = reopened.status_bar.status_label
    assert label.accessibleDescription() == label.text()
