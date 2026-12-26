"""Geprüfter Austausch und späterer Quellverlust im Qt-Export."""
from pathlib import Path
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest
from PyQt6.QtWidgets import QDialog, QFileDialog, QMessageBox

from hpg_core.ui.transition_repair import TransitionRepairDialog
from tests.test_leitung2_t15n import library
from tests.test_leitung6_t15n import window
from tests.test_transition_repair import make_set


@pytest.fixture
def accept_repair(window, library, monkeypatch, tmp_path):
    window.library_panel.verify_audio_box.setChecked(True)
    window.analyzed_raw_tracks = list(library.values())
    window._publiziere_generation_result(make_set(*(library[k] for k in "ACBY")))
    monkeypatch.setattr(QMessageBox, "critical", Mock())

    def accept(dialog):
        assert dialog.worker.wait(5000)
        assert dialog.worker.proposal is not None, dialog.worker.error
        assert dialog.worker.proofs
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(TransitionRepairDialog, "exec", accept)

    def apply():
        window._on_transition_repair_requested(1, "replace")
        assert [t.fileName for t in window.playlist] == list("ACXB")
        QMessageBox.warning.assert_not_called()
        return tmp_path / "X.wav"

    return apply


@pytest.mark.parametrize("stale", [False, True])
def test_source_missing_after_accept_before_file_dialog(
        window, accept_repair, monkeypatch, stale):
    if stale:
        with monkeypatch.context() as patch:
            patch.setattr("hpg_core.candidate_preferences.reset_cache",
                          Mock(side_effect=ValueError("Reload")))
            window._refresh_hearing_ranking()
        assert "Reload fehlgeschlagen" in window.analytics_panel.hearing_status.text()
    source = accept_repair()
    assert window._ranking_stale is stale
    assert window.toolbar.export_btn.isEnabled() == (not stale)
    assert window.playlist_panel.export_button.isEnabled() == (not stale)
    choose = Mock(return_value=("", ""))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    offline = source.rename(source.with_suffix(".offline"))
    window.export_playlist()
    choose.assert_not_called()
    if stale:
        QMessageBox.warning.assert_not_called()
    else:
        QMessageBox.warning.assert_called_once()
        assert "Quelldateien fehlen" == QMessageBox.warning.call_args.args[1]
    offline.rename(source)
    window.export_playlist()
    assert choose.call_count == int(not stale)
    assert window._ranking_stale is stale


@pytest.mark.parametrize("suffix", ["m3u8", "xml"])
@pytest.mark.parametrize("existing", [True, False])
def test_source_lost_inside_export_dialog_after_verified_repair(
        window, accept_repair, monkeypatch, tmp_path, suffix, existing):
    source = accept_repair()
    target = tmp_path / f"export.{suffix}"
    if existing:
        target.write_bytes(b"previous export")
    result = window.current_generation_result

    def choose(*args):
        source.rename(source.with_suffix(".offline"))
        return str(target), "Rekordbox XML (*.xml)" if suffix == "xml" else "M3U8 Playlist (*.m3u8)"

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    window.playlist_panel.export_button.click()
    assert not source.exists()
    assert window.current_generation_result is result
    assert not window._ranking_stale
    assert not window._playlist_history_file().exists()
    assert not target.with_suffix(".hpgset").exists()
    QMessageBox.information.assert_not_called()
    if existing:
        assert target.read_bytes() == b"previous export"
        QMessageBox.critical.assert_called_once()
        assert "Bisherige Datei bleibt erhalten" in QMessageBox.critical.call_args.args[2]
        QMessageBox.warning.assert_not_called()
    else:
        QMessageBox.critical.assert_not_called()
        QMessageBox.warning.assert_called_once()
        assert QMessageBox.warning.call_args.args[1] == "Export teilweise abgeschlossen"
        assert "Titel: 3" in QMessageBox.warning.call_args.args[2]
        if suffix == "xml":
            tracks = ElementTree.parse(target).findall("./COLLECTION/TRACK")
            names = [Path(track.attrib["Location"]).name for track in tracks]
        else:
            lines = target.read_text(encoding="utf-8-sig").splitlines()
            names = [Path(line).name for line in lines if line and not line.startswith("#")]
        assert names == ["A.wav", "C.wav", "B.wav"]
