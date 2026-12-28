"""Reale Qt-Abläufe mit temporären Set-, Einstellungs- und Exportpfaden."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QDialog, QFileDialog, QMessageBox

import main
from hpg_core.models import Track
from hpg_core.saved_set import save_result
from hpg_core.ui.transition_repair import TransitionRepairDialog
from tests.fixtures.track_factories import make_track
from tests.test_transition_repair import make_set


@pytest.fixture
def window(qtbot, monkeypatch, tmp_path):
    monkeypatch.setenv("HPG_PLAYLIST_HISTORY_FILE", str(tmp_path / "history.json"))
    monkeypatch.setenv("HPG_CANDIDATE_CHOICES_FILE", str(tmp_path / "choices.json"))
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(tmp_path / "preferences.json"))
    monkeypatch.setenv("HPG_TOLERANCES_FILE", str(tmp_path / "tolerances.json"))
    monkeypatch.setattr(main.MainWindow, "check_dependencies_and_warn", lambda self: None)
    monkeypatch.setattr(QMessageBox, "warning", Mock())
    monkeypatch.setattr(QMessageBox, "information", Mock())
    w = main.MainWindow(settings=QSettings(str(tmp_path / "window.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(w)
    return w


def test_resort_read_error_keeps_opened_set_exportable(window, tmp_path):
    source = tmp_path / "a.wav"
    source.touch()
    track = Track(str(source), source.name, duration=120., bpm=128., analysis_mode="librosa_full_or_tail")
    path = tmp_path / "saved.hpgset"
    save_result(path, make_set(track))
    window.open_saved_set(str(path))
    original = window.current_generation_result
    assert original is not None and window._replacement_from_cache
    assert window.playlist_panel.export_button.isEnabled()
    # Der echte Snapshot-Leser kann einen Ordner nicht als JSON-Datei öffnen.
    (tmp_path / "choices.json").mkdir()
    assert not window.regenerate_loaded_playlist()
    assert "Neusortieren nicht gestartet" in window.status_bar.status_label.text()
    assert "choices.json" in window.status_bar.status_label.text()
    assert window.current_generation_result is original and window.playlist_worker is None
    assert not window._export_blocked and window.playlist_panel.export_button.isEnabled()


def test_repair_worker_releases_export_for_new_set(window, tmp_path, monkeypatch):
    tracks = {}
    for name, bpm in zip("ACBXY", (124, 126, 130, 128, 130)):
        path = tmp_path / f"{name}.wav"
        if name != "Y":
            path.touch()
        # B und Y bleiben musikalisch gleichwertig wie im ursprünglichen Test.
        e_minor = name == "C"
        tracks[name] = make_track(filePath=str(path), fileName=name, title=name, artist=f"DJ {name}", bpm=bpm,
                                  keyNote="E" if e_minor else "A", camelotCode="9A" if e_minor else "8A")
    window.library_panel.verify_audio_box.setChecked(False)
    window.analyzed_raw_tracks = list(tracks.values())
    worker = SimpleNamespace(verify_audio=False, finalize_run=True, ai_failure="",
                             tracks=window.analyzed_raw_tracks, selection_length=0, isRunning=lambda: False)
    window._set_run_state(main.RunState.PLAYLIST)
    window.playlist_worker = worker
    window._on_playlist_generation_done(make_set(*(tracks[k] for k in "ACBY")), worker)
    window.playlist_worker = None
    assert not window._replacement_from_cache and window._export_blocked
    target = tmp_path / "repaired.m3u8"
    choose = Mock(return_value=(str(target), "M3U8 Playlist (*.m3u8)"))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    window.export_playlist()
    choose.assert_not_called()

    def accept(dialog):
        assert dialog.worker.wait(5000)
        assert dialog.worker.proposal is not None, dialog.worker.error
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(TransitionRepairDialog, "exec", accept)
    window._on_transition_repair_requested(1, "replace")
    assert "".join(track.fileName for track in window.playlist) == "ACXB"
    assert window.playlist_panel.export_button.isEnabled() and window.toolbar.export_btn.isEnabled()
    window.playlist_panel.export_button.click()
    choose.assert_called_once()
    lines = target.read_text(encoding="utf-8-sig").splitlines()
    assert [Path(line).name for line in lines if line and not line.startswith("#")] == [
        "A.wav", "C.wav", "X.wav", "B.wav"]
