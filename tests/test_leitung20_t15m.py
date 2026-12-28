"""Ein geöffnetes gemischtes Altset darf sichtbar bleiben, aber nicht neu entstehen."""
from pathlib import Path
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

from hpg_core import replacement_library
from hpg_core.saved_set import save_result
from hpg_core.track_filter import mixed_worlds
from hpg_core.ui.transition_repair import REPAIR_ACTIONS, TransitionRepairDialog
from tests.fixtures.track_factories import make_track
from tests.test_gui_einbau import _window
from tests.test_transition_repair import make_set


def _track(folder, name, bpm, genre="Psytrance"):
    path = folder / f"{name}.wav"
    path.touch()
    e_minor = name in ("P1", "P2")
    track = make_track(filePath=str(path), fileName=path.name, title=name, artist=f"DJ {name}", bpm=bpm,
                       keyNote="E" if e_minor else "A", camelotCode="9A" if e_minor else "8A",
                       genre=genre, detected_genre=genre, analysis_mode="librosa_full_or_tail",
                       bar_position_status="audio_estimate", beatgrid_max_phase_error_ms=1.)
    for point in track.mix_in_candidates + track.mix_out_candidates:
        point.provenance = "synthetic"
        point.confidence = 1.
        point.timbre_fingerprint_lokal = [1.] * 13
    for section in track.sections:
        for side in ("start", "end"):
            section[side + "_bar"] = round(section[side + "_time"] * bpm / 240)
    return track


@pytest.mark.parametrize("mixed", [False, True], ids=["psy-control", "mixed-old-set"])
def test_ctrl_o_insert_must_not_publish_new_mixed_set(qtbot, tmp_path, monkeypatch, mixed):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for key in ("PLAYLIST_HISTORY", "CANDIDATE_CHOICES", "TOLERANCES"):
        monkeypatch.setenv(f"HPG_{key}_FILE", str(tmp_path / f"{key}.json"))
    first = _track(tmp_path, "T1", 136., "Techno") if mixed else _track(tmp_path, "P0", 128.)
    left, right = _track(tmp_path, "P1", 136.), _track(tmp_path, "P2", 140.)
    bridge = _track(tmp_path, "P3", 138.)
    path = tmp_path / "old.hpgset"
    save_result(path, make_set(first, left, right))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(path), "HPG-Set (*.hpgset)"))
    cache = Mock(side_effect=lambda base, cancel: [*base.tracks, bridge])
    monkeypatch.setattr(replacement_library, "load_replacement_library", cache)
    window = _window(qtbot, monkeypatch, tmp_path)
    window.library_panel.verify_audio_box.setChecked(False)
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    qtbot.keyClick(window, Qt.Key.Key_O, Qt.KeyboardModifier.ControlModifier)
    base = window.current_generation_result
    assert [t.title for t in base.tracks] == [first.title, "P1", "P2"]
    assert bool(mixed_worlds(base.tracks)) == mixed
    assert all(edge.selected is None for edge in base.boundaries)
    window.sidebar.buttons[1].click()
    panel = window.mix_tips_panel
    panel.transition_list._cards[1].click()
    button = panel._repair_buttons[1]
    assert button.isVisible() and button.isEnabled()
    action, = [a for a in button.menu().actions() if a.text() == REPAIR_ACTIONS["insert"]]
    assert action.isEnabled()
    proposals, errors, blocked = [], [], []

    def decide():
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QMessageBox):
            errors.append(dialog.text())
            dialog.accept()
        elif isinstance(dialog, TransitionRepairDialog):
            if dialog.apply_button.isEnabled():
                proposals.append(dialog.worker.proposal)
                dialog.apply_button.click()
            elif dialog.worker.error and dialog.message.text() == dialog.worker.error:
                blocked.append((dialog.message.text(), dialog.message.isVisible(),
                                dialog.apply_button.isEnabled(), dialog.worker.proposal))
                dialog.discard_button.click()

    timer = QTimer(window)
    timer.timeout.connect(decide)
    timer.start(10)
    deadline = QTimer(window)
    deadline.setSingleShot(True)
    deadline.timeout.connect(lambda: QApplication.activeModalWidget().reject())
    deadline.start(5000)
    try:
        action.trigger()
        assert deadline.isActive(), "Dialog nicht rechtzeitig beendet"
    finally:
        timer.stop()
        deadline.stop()

    current = window.current_generation_result
    cache.assert_called_once()
    assert not errors
    if mixed:
        expected = "Die Auswahl enthält Techno und Psytrance. Bitte unter „Filter“ eine Richtung wählen."
        assert blocked == [(expected, True, False, None)]
        assert not proposals
        assert current is base
        assert [t.title for t in window.playlist] == ["T1", "P1", "P2"]
        return
    assert not blocked
    assert len(proposals) == 1 and current is proposals[0], errors
    names = [t.title for t in current.tracks]
    assert names == [first.title, "P1", "P3", "P2"]
    assert [r.plan is not None for r in current.recommendations] == [False, True, True]
    assert not mixed_worlds(current.tracks), (names, window.status_bar.status_label.text())
