"""Export nach Wiederanschluss einer Quelle und geprüftem Drag im geladenen Set."""
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QModelIndex
from PyQt6.QtWidgets import QFileDialog, QMessageBox

from hpg_core import verified_playlist
from hpg_core.saved_set import missing_source_paths, save_result
from tests.test_leitung6_t15n import window
from tests.test_leitung17_t15r import _synthetic_session
from tests.test_leitung20_t15m import _track
from tests.test_transition_repair import make_set


@pytest.mark.parametrize("stale", [False, True], ids=["wieder_online", "ranking_veraltet"])
def test_online_verified_drag_rechecks_offline_export_lock(window, qtbot, tmp_path, monkeypatch, stale):
    tracks = [_track(tmp_path, name, 126., "Techno") for name in "ABC"]
    path = tmp_path / "abc.hpgset"
    save_result(path, make_set(*tracks))
    source = tmp_path / "C.wav"
    offline = source.rename(tmp_path / "C.offline")
    window.open_saved_set(str(path))
    QMessageBox.warning.assert_not_called()
    base = window.current_generation_result
    assert missing_source_paths(base) == (str(source),)
    assert window._export_blocked and not window._ranking_stale
    assert not window.toolbar.export_btn.isEnabled()
    assert not window.playlist_panel.export_button.isEnabled()

    offline.rename(source)
    assert not missing_source_paths(base)
    if stale:
        with monkeypatch.context() as patch:
            patch.setattr("hpg_core.candidate_preferences.reset_cache",
                          Mock(side_effect=ValueError("Reload blockiert")))
            window._refresh_hearing_ranking()
        assert "Reload fehlgeschlagen" in window.analytics_panel.hearing_status.text()
    assert window._ranking_stale is stale
    window.library_panel.verify_audio_box.setChecked(True)
    monkeypatch.setattr(verified_playlist, "_render_session", _synthetic_session)
    model = window.playlist_panel.table.model()
    assert model.moveRows(QModelIndex(), 2, 1, QModelIndex(), 0)
    worker = window._verified_edit_worker
    assert worker is not None and worker.wait(10000)
    proposal = worker.result
    assert proposal is not None, worker.error
    assert worker.audio_evidence["technically_confirmed"]
    assert worker.audio_evidence["rendered_transitions"] == 2
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=5000)
    assert not window._run_is_active()
    assert window.current_generation_result is proposal
    assert [t.title for t in proposal.tracks] == list("CAB")
    assert not missing_source_paths(proposal)
    assert window._ranking_stale is stale

    dialog = Mock(return_value=("", ""))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", dialog)
    window.export_playlist()
    QMessageBox.warning.assert_not_called()
    enabled = not stale
    assert (window.toolbar.export_btn.isEnabled(), window.playlist_panel.export_button.isEnabled(),
            not window._export_blocked, dialog.call_count) == (enabled, enabled, enabled, int(enabled))
