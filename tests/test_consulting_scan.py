"""Regulärer Qt-Auftrag mit einem lesbaren oder gesperrten Unterordner."""
import errno
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import main
from tests.fixtures.track_factories import make_track
from tests.test_main_workers import _export_source, _window
from tests.test_transition_repair import make_set


@pytest.mark.parametrize("case", ["denied_with_sibling", "denied_only", "denied_series", "readable"])
def test_regular_scan_requires_readable_subtrees(qtbot, tmp_path, monkeypatch, case):
    root = tmp_path / "new"
    blocked = root / "B"
    blocked.mkdir(parents=True)
    nested = Path(_export_source(blocked, "nested.wav"))
    visible = root / "A.wav"
    if case != "denied_only":
        _export_source(root, visible.name)

    def track(path):
        item = make_track(filePath=str(path), fileName=path.name, title=path.stem,
                          bpm=128., analysis_mode="librosa_full_or_tail")
        item.analysis_origin = "cache"
        return item

    window = _window(qtbot, monkeypatch)
    panel = window.library_panel
    panel.verify_audio_box.setChecked(False)
    panel.playlist_length_box.setValue(0)
    panel.current_folder = str(root)
    old = make_set(*(track(Path(_export_source(tmp_path, name))) for name in ("old1.wav", "old2.wav")))
    window._publiziere_generation_result(old)
    series = case == "denied_series"
    panel.three_sets_box.setChecked(series)
    save_set = Mock()
    monkeypatch.setattr(window, "_save_collection_set", save_set)
    pool = list(old.tracks)
    window.analyzed_raw_tracks = pool
    publish = Mock(wraps=window._publiziere_generation_result)
    monkeypatch.setattr(window, "_publiziere_generation_result", publish)
    monkeypatch.setattr(window, "_transition_history_file", lambda: tmp_path / "history.json")
    monkeypatch.setattr(main.candidate_choices, "snapshot", lambda: {})
    monkeypatch.setattr(main, "apply_resource_limits", lambda tracks: tracks)
    monkeypatch.setattr(main.QMessageBox, "warning", Mock())
    monkeypatch.setattr(main.QMessageBox, "information", Mock())
    original_scandir = os.scandir
    denied, issues = [], []

    def scandir(path):
        if case != "readable" and str(path) == str(blocked):
            denied.append(str(path))
            raise PermissionError(errno.EACCES, "Zugriff verweigert", str(path))
        return original_scandir(path)

    def analyze(files, **kwargs):
        return [track(Path(path)) for path in files]

    def capture(batch, source_worker=None):
        issues.extend(batch)
        receive(batch, source_worker)

    receive = window._on_analysis_issues
    monkeypatch.setattr(window, "_on_analysis_issues", capture)
    monkeypatch.setattr(os, "scandir", scandir)
    pool_factory = Mock(return_value=SimpleNamespace(analyze_files=analyze))
    monkeypatch.setattr(main, "ParallelAnalyzer", pool_factory)
    assert window.start_analysis()
    if series:
        assert window._run_settings["collection_set_length"] == 15
        assert window._run_settings["verify_audio"] is True
    qtbot.waitUntil(lambda: window.worker is None and window.playlist_worker is None
                    and window.run_state in {main.RunState.ERROR, main.RunState.SUCCESS,
                                             main.RunState.PARTIAL}, timeout=10000)
    status = window.status_bar.status_label.text()
    save_set.assert_not_called()
    if case == "readable":
        pool_factory.assert_called_once()
        assert not denied and not issues
        assert window.run_state == main.RunState.SUCCESS, status
        publish.assert_called_once()
        assert {Path(t.filePath) for t in window.playlist} == {visible, nested}
        return

    assert denied == [str(blocked)]
    pool_factory.assert_not_called()
    observed = (window.run_state, status, publish.call_count, window.current_generation_result is old,
                [(issue.code, issue.path) for issue in issues])
    assert window.run_state == main.RunState.ERROR, observed
    assert str(blocked) in status and "Zugriff verweigert" in status, observed
    assert [(issue.code, issue.path) for issue in issues] == [("scan_directory_error", str(blocked))]
    assert "Zugriff verweigert" in issues[0].message
    publish.assert_not_called()
    assert window.current_generation_result is old and window.analyzed_raw_tracks is pool
    assert tuple(window.playlist) == tuple(window.playlist_panel.playlist) == old.tracks
