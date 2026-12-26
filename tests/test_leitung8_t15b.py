"""Verzeichnisfehler dürfen keine unvollständige Hörtest-Vorbereitung freigeben."""
import errno
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import main
from hpg_core.models import Track
from tests.test_main_workers import _window


@pytest.mark.parametrize("case", ["readable", "denied_with_sibling", "denied_only", "denied_and_missing"])
def test_hearing_scan_delivery(qtbot, tmp_path, monkeypatch, case):
    root = tmp_path / "selected"
    child = root / "subfolder"
    child.mkdir(parents=True)
    nested = child / "inside.wav"
    nested.touch()
    sibling = root / "visible.wav"
    if case != "denied_only":
        sibling.touch()

    window = _window(qtbot, monkeypatch)
    window.library_panel.current_folder = str(root)
    prepare = Mock()
    monkeypatch.setattr(window, "_start_hearing_worker", prepare)
    monkeypatch.setattr(main.candidate_choices, "snapshot", lambda: {})
    monkeypatch.setattr(main, "resolve_run_scoring_context", lambda *_: {})
    monkeypatch.setattr(main, "apply_resource_limits", lambda tracks: tracks)
    requested, delivery, denied = [], [], []
    original_scandir = os.scandir

    def scandir(path):
        if case != "readable" and isinstance(path, (str, os.PathLike)) and str(path) == str(child):
            denied.append(str(path))
            raise PermissionError(errno.EACCES, "Zugriff verweigert", str(path))
        return original_scandir(path)

    # Echtes os.walk mit simuliertem Lesefehler. Ein unabhängiger Lauf mit
    # onerror zeigt, dass der Fehler beim Abstieg tatsächlich gemeldet wird.
    monkeypatch.setattr(os, "scandir", scandir)
    errors = []
    list(os.walk(str(root), onerror=errors.append))
    assert [(e.errno, e.filename) for e in errors] == (
        [] if case == "readable" else [(errno.EACCES, str(child))])
    denied.clear()

    def analyze(files, **kwargs):
        requested.extend(files)
        if case == "denied_and_missing":
            return []
        return [Track(path, os.path.basename(path), bpm=128., duration=120.,
                      analysis_mode="librosa_full_or_tail") for path in files]

    monkeypatch.setattr(main, "ParallelAnalyzer", lambda **kw: SimpleNamespace(analyze_files=analyze))
    finished = window.analysis_finished

    def record(tracks, quality, source_worker=None):
        delivery.append((source_worker.hearing_folder_only, source_worker.scan_count,
                         [track.filePath for track in tracks],
                         [(issue.code, issue.path) for issue in window._analysis_issues]))
        return finished(tracks, quality, source_worker)

    monkeypatch.setattr(window, "analysis_finished", record)
    assert window.start_analysis(_hearing_config=SimpleNamespace(source_roots=(root,)))
    qtbot.waitUntil(lambda: window.worker is None and window._hearing_analysis_pending is None,
                    timeout=5000)
    assert denied == ([] if case == "readable" else [str(child)])
    expected = {"readable": [sibling, nested], "denied_with_sibling": [sibling],
                "denied_only": [], "denied_and_missing": [sibling]}[case]
    assert sorted(requested) == sorted(map(str, expected))
    issues = [] if case == "readable" else [("scan_directory_error", str(child))]
    if case == "denied_and_missing":
        issues.append(("analysis_result_missing", str(sibling)))
    assert delivery == [(True, len(expected), [] if case == "denied_and_missing" else requested, issues)]
    if case != "readable":
        assert window.run_state == main.RunState.ERROR
        prepare.assert_not_called()
        assert "kein Hörtest vorbereitet" in window.analytics_panel.hearing_status.text()
        if case == "denied_with_sibling":
            assert "Hörtest-Analyse unvollständig" in window.status_bar.status_label.text()
        return

    assert window.run_state == main.RunState.SUCCESS
    assert "Hörtest-Analyse abgeschlossen" in window.status_bar.status_label.text()
    prepare.assert_called_once()
    worker, action = prepare.call_args.args
    assert action == "prepare"
    paths = [json.loads(item)["track"]["filePath"] for item in worker.managed_metadata]
    assert sorted(paths) == sorted(map(str, expected))


@pytest.mark.parametrize("library", [True, False])
def test_normal_and_library_scan_report_denied_directory(tmp_path, monkeypatch, library):
    child = tmp_path / "blocked"
    child.mkdir()
    visible = tmp_path / "visible.wav"
    visible.touch()
    original_scandir = os.scandir
    denied = []

    def scandir(path):
        if str(path) == str(child):
            denied.append(str(path))
            raise PermissionError(errno.EACCES, "Zugriff verweigert", str(path))
        return original_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    worker = main.AnalysisWorker(str(tmp_path))
    worker.prepare_only = library
    if library:
        worker.hearing_folder_only = False
    track = Track(str(visible), visible.name, bpm=128., duration=120.,
                  analysis_mode="librosa_full_or_tail")
    track.analysis_origin = "cache"
    worker._create_analyzer = Mock(return_value=SimpleNamespace(analyze_files=lambda *a, **kw: [track]))
    worker._filter_tracks = lambda tracks: tracks
    events = []
    worker.analysis_issues.connect(events.append)
    worker.analysis_done.connect(lambda tracks, quality: events.append(tracks))
    worker.run()
    assert denied == [str(child)]
    assert worker.scan_count == 1
    issues, tracks = events
    assert [(issue.code, issue.path) for issue in issues] == [("scan_directory_error", str(child))]
    if library:
        worker._create_analyzer.assert_called_once()
        assert tracks == [track]
    else:
        worker._create_analyzer.assert_not_called()
        assert tracks == []
