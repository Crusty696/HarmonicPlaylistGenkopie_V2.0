"""Ordnerbindung über den echten Hörtestdialog, Analyseauftrag und Genre-Reader."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import main
from hpg_core import caching, hearing_panel
from hpg_core.config import LIBRARY_EXTRA_LIST_NAME
from hpg_core.models import Track
from tests.test_main_workers import _window
from tests.test_track_filter_row import _row, _write_cache


def _prepare(qtbot, tmp_path, monkeypatch, *, disappear):
    old, selected = tmp_path / "A", tmp_path / "B"
    old.mkdir()
    selected.mkdir()
    a, b, extra = old / "a.wav", selected / "b.wav", tmp_path / "external.wav"
    for path in (a, b, extra):
        path.touch()
    (selected / LIBRARY_EXTRA_LIST_NAME).write_text(str(extra), encoding="utf-8")
    database = tmp_path / "synthetic.db"
    monkeypatch.setattr(caching, "CACHE_FILE", str(database))
    _write_cache(database, [_row(caching.generate_cache_key(str(p)), p) for p in (a, b, extra)])
    window = _window(qtbot, monkeypatch)
    panel = window.library_panel
    panel.set_folder_path(str(old))
    qtbot.waitUntil(lambda: panel._genre_want is None)
    assert panel.current_folder == str(old)
    requested, previews, submitted = [], [], []
    prepare = Mock()
    monkeypatch.setattr(window, "_start_hearing_worker", prepare)
    monkeypatch.setattr(main.candidate_choices, "snapshot", lambda: {})
    monkeypatch.setattr(main, "resolve_run_scoring_context", lambda *_: {})
    monkeypatch.setattr(main, "apply_resource_limits", lambda tracks: tracks)
    monkeypatch.setattr(main.QMessageBox, "warning", Mock())

    def preview(folder, **options):
        tracks = caching.cached_folder_tracks(folder, **options)
        previews.append((folder, [t.filePath for t in tracks]))
        return tracks

    def analyze(files, **kwargs):
        requested.extend(files)
        result = []
        for path in files:
            track = Track(path, Path(path).name, bpm=128., duration=120.,
                          analysis_mode="librosa_full_or_tail")
            track.analysis_origin = "cache"
            result.append(track)
        return result

    def accept(dialog):
        assert dialog.folder_edit.text() == str(old)
        dialog.folder_edit.setText(str(selected))
        dialog._accept_config()
        assert dialog.result() == main.QDialog.DialogCode.Accepted
        submitted.extend(dialog.config.source_roots)
        if disappear:
            isdir = os.path.isdir
            monkeypatch.setattr(os.path, "isdir", lambda p: False if str(p) == str(selected) else isdir(p))
        return dialog.result()

    monkeypatch.setattr(hearing_panel.HearingPrepareDialog, "exec", accept)
    monkeypatch.setattr(main, "cached_folder_tracks", preview)
    monkeypatch.setattr(main, "ParallelAnalyzer", lambda **kw: SimpleNamespace(analyze_files=analyze))
    window._prepare_hearing_set()
    qtbot.waitUntil(lambda: window.worker is None and window._hearing_analysis_pending is None
                    and panel._genre_want is None, timeout=5000)
    if panel._genre_read:
        panel._genre_read[0].join(timeout=2)
        assert not panel._genre_read[0].is_alive()
    assert submitted == [selected]
    return requested, previews, prepare


def test_disappeared_hearing_folder_does_not_analyze_previous_folder(qtbot, tmp_path, monkeypatch):
    requested, _, prepare = _prepare(qtbot, tmp_path, monkeypatch, disappear=True)
    prepare.assert_not_called()
    assert requested == []


def test_hearing_preview_does_not_process_external_extra(qtbot, tmp_path, monkeypatch):
    requested, previews, prepare = _prepare(qtbot, tmp_path, monkeypatch, disappear=False)
    selected = str(tmp_path / "B" / "b.wav")
    assert requested == [selected]
    prepare.assert_called_once()
    worker, action = prepare.call_args.args
    assert action == "prepare"
    assert [json.loads(item)["track"]["filePath"] for item in worker.managed_metadata] == [selected]
    assert previews == [(str(tmp_path / "B"), [selected])]
