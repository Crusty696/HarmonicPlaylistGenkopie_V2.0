"""Nach einem Laufzeitfehler bleibt der erreichte Fortschritt erhalten."""
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt

import main
from hpg_core.models import Track
from hpg_core.saved_set import save_result
from tests.test_gui_einbau import _window
from tests.test_transition_repair import make_set


@pytest.mark.parametrize("missing", [True, False], ids=["SORTIERUNG", "QUALITAET"])
def test_ctrl_r_error_stops_only_working_phase(qtbot, monkeypatch, tmp_path, missing):
    monkeypatch.setenv("HPG_PLAYLIST_HISTORY_FILE", str(tmp_path / "history.json"))
    monkeypatch.setattr(main.candidate_choices, "snapshot", dict)
    monkeypatch.setattr(main, "get_error_reporter", Mock())
    monkeypatch.setattr(main.QMessageBox, "warning", lambda _, title, text: pytest.fail(text))
    window = _window(qtbot, monkeypatch, tmp_path)
    source = tmp_path / "synthetisch.wav"
    if not missing:
        source.touch()
    path = tmp_path / "vorher.hpgset"
    save_result(path, make_set(Track(str(source), source.name, duration=120., bpm=128.,
                                     analysis_mode="librosa_full_or_tail")))
    window.open_saved_set(str(path))
    old = window.current_generation_result
    assert old is not None and window._replacement_from_cache
    window.library_panel.verify_audio_box.setChecked(missing)
    progress = window.library_panel.progress_widget
    phase = 2 if missing else 3
    step = progress.steps[phase]
    idle_style = step.styleSheet()
    # Schon abgeschlossene Analysephasen dürfen beim Neusortieren erhalten bleiben.
    for index in (0, 1):
        progress.set_step_status(index, "completed")

    def reading():
        return progress.progress_bar.value(), progress.percent_label.text()

    at_publication = []

    def reject_publication(result):
        at_publication.append((reading(), tuple(progress._step_states[2:4])))
        raise RuntimeError("Publikation blockiert")

    if not missing:
        monkeypatch.setattr(window, "_publiziere_generation_result", reject_publication)
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    qtbot.keyClick(window, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
    assert window.playlist_worker is not None
    assert progress._step_states[2] == "working"
    qtbot.waitUntil(lambda: window.playlist_worker is None, timeout=5000)
    assert window.run_state == main.RunState.ERROR and not window._run_is_active()
    assert window.current_generation_result is old
    message = window.status_bar.status_label.text()
    if missing:
        assert "nicht erreichbar" in message and source.name in message
        assert reading() == (80, "80,00 %")
    else:
        assert "Publikation blockiert" in message
        assert at_publication == [(reading(), ("completed", "working"))]
        assert 80 <= reading()[0] <= 99
    assert progress._step_states[:phase] == ["completed"] * phase
    assert window.status_bar.progress_bar.isHidden() and progress.percent_label.isVisible()
    qtbot.mouseClick(progress.log_toggle, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(step.isVisible)
    label = step.layout().itemAt(0).widget().text()
    observed = progress._step_states[phase], step.styleSheet() == idle_style
    progress.log_details.close()
    assert observed == ("inactive", True), (label, observed, reading(), message)
