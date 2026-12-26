"""Analyseverluste dürfen nie als vollständiger Erfolg erscheinen."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import main
from hpg_core.models import Track
from hpg_core.playlist import generate_playlist_result
from tests.test_main_workers import _export_source, _playlist_result_publish_stub, _window


@pytest.mark.parametrize("code", ["analysis_result_missing", "invalid_analysis_mode"])
def test_excluded_analysis_is_partial(qtbot, monkeypatch, tmp_path, code):
    window = _window(qtbot, monkeypatch)
    result = generate_playlist_result(
        [Track(filePath=_export_source(tmp_path, "ok.wav"), fileName="ok.wav", bpm=128)],
        "Harmonic Flow", 2.0,
    )
    worker = SimpleNamespace(finalize_run=True, ai_failure="", isRunning=lambda: False)
    window.playlist_worker = worker
    window._analysis_issues = (main.AnalysisIssue(code, "missing.wav", ""),)
    window._set_run_state(main.RunState.PLAYLIST)
    monkeypatch.setattr(window, "_publiziere_generation_result", _playlist_result_publish_stub(window))
    window._on_playlist_generation_done(result, worker)
    assert window.run_state == main.RunState.PARTIAL
    assert "1 Titel ohne gültiges Analyseergebnis" in window.status_bar.status_label.text()


def test_empty_analysis_reports_missing_and_decode_separately(qtbot, monkeypatch):
    window = _window(qtbot, monkeypatch)
    window.worker = Mock()
    window._analysis_issues = (
        main.AnalysisIssue("analysis_result_missing", "missing.wav", ""),
        main.AnalysisIssue("rekordbox_decode_degraded", "decode.wav", ""),
    )
    window.analysis_finished([], {}, window.worker)
    assert window.run_state == main.RunState.ERROR
    status = window.status_bar.status_label.text()
    assert "1 Titel ohne gültiges Analyseergebnis" in status
    assert "1 Titel wegen Audio-Decodefehler" in status


def test_hearing_incomplete_snapshot_stops(qtbot, monkeypatch):
    window = _window(qtbot, monkeypatch)
    window.worker = Mock(scan_count=2, prepare_only=False)
    window._hearing_analysis_pending = (None, window.worker, window._run_id)
    window._hearing_analysis_snapshot = ("test", (b"one",), window._run_id)
    monkeypatch.setattr(window, "_capture_hearing_analysis", lambda *_: None)
    window.analysis_finished([Track(filePath="one.wav", fileName="one.wav")], {}, window.worker)
    assert window.run_state == main.RunState.ERROR


def _start_with_old_set(qtbot, monkeypatch, tmp_path, **kwargs):
    window = _window(qtbot, monkeypatch)
    old = Track(filePath="old.wav", fileName="old.wav", bpm=130)
    window.playlist = [old]
    pool = [old, Track(filePath="reserve.wav", fileName="reserve.wav", bpm=131)]
    window.analyzed_raw_tracks = pool
    window._analysis_issues = (main.AnalysisIssue("resource_limit_excluded", "old", ""),)
    window._playlist_selection_warning = "old warning"
    window.library_panel.current_folder = str(tmp_path)
    monkeypatch.setattr(main.AnalysisWorker, "start", lambda self: None)
    assert window.start_analysis(**kwargs)
    return window, pool


@pytest.mark.parametrize("state", [main.RunState.ERROR, main.RunState.CANCELLED])
def test_failed_generation_restores_old_set(qtbot, monkeypatch, tmp_path, state):
    window, pool = _start_with_old_set(qtbot, monkeypatch, tmp_path)
    monkeypatch.setattr(window, "on_ai_worker_finished", lambda **_: None)
    window.analysis_finished([Track(filePath="new.wav", fileName="new.wav")], {}, window.worker)
    window._playlist_selection_warning = "new warning"
    window._finish_run(state, "stopped")
    assert window.analyzed_raw_tracks is pool
    assert window._analysis_issues[0].path == "old"
    assert window._playlist_selection_warning == "old warning"


def test_hearing_does_not_replace_visible_pool(qtbot, monkeypatch, tmp_path):
    window, pool = _start_with_old_set(qtbot, monkeypatch, tmp_path, _hearing_config=object())
    window.worker.scan_count = 1
    track = Track(str(tmp_path / "new.wav"), "new.wav", duration=120., bpm=120.,
                  analysis_mode="librosa_full_or_tail")
    window.analysis_finished([track], {}, window.worker)
    assert window.run_state == main.RunState.SUCCESS
    assert window.analyzed_raw_tracks is pool
    assert window._analysis_issues[0].path == "old"


def test_library_missing_issue_overrides_equal_counts(qtbot, monkeypatch):
    window = _window(qtbot, monkeypatch)
    window.worker = Mock(scan_count=2, cache_hits=2, new_analyses=0, prepare_only=True)
    window._analysis_issues = (main.AnalysisIssue("analysis_result_missing", "b.wav", ""),)
    track = Track("a.wav", "a.wav")
    window.analysis_finished([track, track], {}, window.worker)
    assert window.run_state == main.RunState.PARTIAL
    assert "1 fehlend" in window.status_bar.status_label.text()


@pytest.mark.parametrize("persisted", [False, True])
def test_apply_blocks_old_export_before_cleanup(qtbot, monkeypatch, persisted):
    window = _window(qtbot, monkeypatch)
    window.playlist = [Track("a.wav", "a.wav")]
    window._set_export_enabled(True)
    state = dict(persisted=persisted, effective_reload=False, error="reload")
    window._hearing_completed(dict(ok=True, apply_state=state), "apply")
    assert window._ranking_stale is persisted
    assert window._export_blocked is persisted
    assert window.playlist_panel.export_button.isEnabled() is not persisted


@pytest.mark.parametrize("has_pool", [False, True])
def test_refresh_without_worker_leaves_export_locked(qtbot, monkeypatch, has_pool):
    window = _window(qtbot, monkeypatch)
    window.playlist = [Track("a.wav", "a.wav")]
    window.analyzed_raw_tracks = window.playlist if has_pool else []
    window._set_export_enabled(True)
    monkeypatch.setattr(window, "on_ai_worker_finished", lambda **_: None)
    window._refresh_hearing_ranking()
    assert window._ranking_stale
    assert window._export_blocked
    assert not window.playlist_panel.export_button.isEnabled()


def test_foreign_failed_run_does_not_switch_audio_mode(qtbot, monkeypatch, tmp_path):
    window, _ = _start_with_old_set(qtbot, monkeypatch, tmp_path)
    window._run_settings["verify_audio"] = True
    window._finish_run(main.RunState.ERROR, "failed")
    window.library_panel.verify_audio_box.setChecked(False)
    assert not window._requires_audio_verification()


def test_open_set_drops_previous_analysis_messages(qtbot, monkeypatch):
    from hpg_core import saved_set
    window = _window(qtbot, monkeypatch)
    window._analysis_issues = (main.AnalysisIssue("invalid_analysis_mode", "old", ""),)
    window._playlist_selection_report = object()
    window._playlist_selection_warning = "old"
    monkeypatch.setattr(saved_set, "load_result", lambda _: SimpleNamespace(tracks=[Track("a", "a")]))
    monkeypatch.setattr(saved_set, "missing_source_paths", lambda _: [])
    monkeypatch.setattr(window, "_publiziere_generation_result", Mock())
    window.open_saved_set("test.hpgset")
    assert window._replacement_from_cache
    assert not window._analysis_issues
    assert window._playlist_selection_report is None
    assert not window._playlist_selection_warning


def test_incomplete_hearing_never_becomes_first_playlist(qtbot, monkeypatch, tmp_path):
    window = _window(qtbot, monkeypatch)
    window.library_panel.current_folder = str(tmp_path)
    monkeypatch.setattr(main.AnalysisWorker, "start", lambda self: None)
    assert window.start_analysis(_hearing_config=object())
    window.worker.scan_count = 2
    track = Track(str(tmp_path / "new.wav"), "new.wav", duration=120., bpm=120.,
                  analysis_mode="librosa_full_or_tail")
    window.analysis_finished([track], {}, window.worker)
    assert window.run_state == main.RunState.ERROR
    assert not window.analyzed_raw_tracks
    assert window._hearing_analysis_snapshot is None


@pytest.mark.parametrize("method", ["_open_hearing_set", "_discover_hearing_sets"])
@pytest.mark.parametrize("failure", [OSError, ValueError])
def test_folder_picker_works_without_managed_root(qtbot, monkeypatch, method, failure):
    from hpg_core import hearing_managed

    window = _window(qtbot, monkeypatch)
    monkeypatch.setattr(hearing_managed, "managed_root", Mock(side_effect=failure("LOCALAPPDATA")))
    choose = Mock(return_value="")
    monkeypatch.setattr(main.QFileDialog, "getExistingDirectory", choose)
    getattr(window, method)()
    choose.assert_called_once()
    assert choose.call_args.args[-1] == ""
    assert window._hearing_worker is None
