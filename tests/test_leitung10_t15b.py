"""Bibliothekswartung meldet Scanfehler zusätzlich zu fehlenden Poolantworten."""
import errno
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hpg_core.app_workers import AnalysisWorker
from hpg_core.config import LIBRARY_EXTRA_LIST_NAME


@pytest.mark.parametrize("policy", ["reuse", "only"])
@pytest.mark.parametrize("case", ["empty", "visible", "missing"])
def test_maintenance_reports_unreadable_subtree(tmp_path, monkeypatch, policy, case):
    root = tmp_path / "root"
    blocked = root / "blocked"
    blocked.mkdir(parents=True)
    (blocked / "hidden.wav").touch()
    visible = root / "visible.wav"
    extra = tmp_path / "extra.wav"
    if case != "empty":
        visible.touch()
        extra.touch()
        (root / LIBRARY_EXTRA_LIST_NAME).write_text(f"{extra}\n{extra}\n", encoding="utf-8")
    scandir = os.scandir
    denied, events = [], []

    def scan(path):
        if str(path) == str(blocked):
            denied.append(str(path))
            raise PermissionError(errno.EACCES, "Zugriff verweigert", str(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", scan)
    worker = AnalysisWorker(str(root), cache_policy=policy)
    worker.prepare_only = True
    tracks = [SimpleNamespace(filePath=str(path), analysis_origin="cache",
                              analysis_mode="librosa_full_or_tail")
              for path in ([visible, extra] if case == "visible" else [extra])]
    pool = Mock(return_value=tracks)
    worker._create_analyzer = Mock(return_value=SimpleNamespace(analyze_files=pool))
    worker._filter_tracks = lambda values: values
    worker.analysis_issues.connect(lambda issues: events.append(
        [(issue.code, issue.path) for issue in issues]))
    worker.analysis_done.connect(lambda values, quality: events.append(values))
    worker.run()

    assert denied == [str(blocked)]
    expected = [("scan_directory_error", str(blocked))]
    if case == "empty":
        worker._create_analyzer.assert_not_called()
        assert worker.scan_count == 0
        assert events == [expected, []]
    else:
        pool.assert_called_once()
        assert pool.call_args.args[0] == [str(visible), str(extra)]
        assert pool.call_args.kwargs["cache_policy"] == policy
        assert worker.scan_count == 2
        if case == "missing":
            expected.append(("analysis_result_missing", str(visible)))
        assert events == [expected, tracks]
