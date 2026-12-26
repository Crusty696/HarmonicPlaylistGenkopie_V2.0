"""Rekordbox-Abdeckung belegt keine erneute Audioanalyse."""
from types import SimpleNamespace
from unittest.mock import Mock

import main
from hpg_core import rekordbox_importer
from tests.test_main_workers import _coverage, _window


def test_mixed_cache_run_reports_only_observed_coverage(qtbot, monkeypatch, tmp_path, caplog):
    window = _window(qtbot, monkeypatch)
    worker = main.AnalysisWorker(str(tmp_path))
    worker.rekordbox_coverage.connect(window._on_rekordbox_coverage)
    tracks = [SimpleNamespace(filePath=str(tmp_path / f"{origin}.wav"), analysis_origin=origin)
              for origin in ("cache", "fresh")]
    report = _coverage(total=2, with_analysis=1, without_analysis=1,
                       examples_without_analysis=["cache.wav"])
    summarize = Mock(return_value=report)
    monkeypatch.setattr(rekordbox_importer, "get_rekordbox_importer",
                        lambda: SimpleNamespace(summarize_coverage=summarize))
    worker._report_rekordbox_coverage(tracks)
    summarize.assert_called_once_with([t.filePath for t in tracks])
    hint = window.status_bar.hint_label
    assert "1/2" in hint.text() and "cache.wav" in hint.toolTip()
    assert "komplett neu" not in hint.toolTip()
    assert "Vollanalyse" not in caplog.text
