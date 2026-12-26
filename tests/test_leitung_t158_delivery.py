"""Echte Qt-Zustellung vom Analyse-Thread bis zur Hörtest-Freigabe."""
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import main
from hpg_core.models import Track
from tests.test_main_workers import _window


@pytest.mark.parametrize("case", ["complete", "missing", "empty", "invalid"])
def test_analysis_delivery_to_hearing(qtbot, monkeypatch, tmp_path, case):
    window = _window(qtbot, monkeypatch)
    paths = [tmp_path / name for name in ("a.wav", "b.wav")]
    for path in paths:
        path.touch()
    settings = window.library_panel.get_current_settings()
    settings["folder"] = str(tmp_path)
    monkeypatch.setattr(window.library_panel, "get_current_settings", lambda: settings)
    monkeypatch.setattr(main.candidate_choices, "snapshot", lambda: {})
    monkeypatch.setattr(main, "resolve_run_scoring_context", lambda *_: {})
    prepare = Mock()
    monkeypatch.setattr(window, "_start_hearing_worker", prepare)
    gui = get_ident()
    calls = []

    def analyze_files(files, **kwargs):
        calls.append(("pool", get_ident(), sorted(files)))
        tracks = []
        for path in paths:
            if case == "empty" or (case == "missing" and path == paths[1]):
                continue
            mode = "bad" if case == "invalid" and path == paths[1] else "librosa_full_or_tail"
            track = Track(str(path), path.name, duration=120., bpm=120., analysis_mode=mode)
            track.analysis_origin = "cache"
            tracks.append(track)
        return tracks

    monkeypatch.setattr(main, "ParallelAnalyzer", lambda **kw: SimpleNamespace(analyze_files=analyze_files))
    monkeypatch.setattr(main, "apply_resource_limits", lambda tracks: tracks)

    def observe(name):
        original = getattr(window, name)

        def record(*args, **kwargs):
            calls.append((name, get_ident(), tuple(i.code for i in window._analysis_issues)))
            return original(*args, **kwargs)

        monkeypatch.setattr(window, name, record)

    for name in ("_on_analysis_issues", "analysis_finished", "_cleanup_analysis_worker"):
        observe(name)
    config = SimpleNamespace(source_roots=(tmp_path,))
    assert window.start_analysis(_hearing_config=config)
    qtbot.waitUntil(lambda: window.worker is None and window._hearing_analysis_pending is None,
                    timeout=5000)

    codes = {"complete": (), "missing": ("analysis_result_missing",),
             "empty": ("analysis_result_missing",) * 2, "invalid": ("invalid_analysis_mode",)}[case]
    assert calls[0][0] == "pool" and calls[0][1] != gui
    assert calls[0][2] == list(map(str, paths))
    assert calls[1:] == [
        ("_on_analysis_issues", gui, ()),
        ("analysis_finished", gui, codes),
        # Der abgeschlossene Hörtest darf den Playlistbestand nicht ersetzen.
        ("_cleanup_analysis_worker", gui, ()),
    ]
    assert not window.analyzed_raw_tracks
    assert window._hearing_analysis_snapshot is None
    status = window.status_bar.status_label.text()
    if case == "complete":
        assert window.run_state == main.RunState.SUCCESS
        prepare.assert_called_once()
        worker, action = prepare.call_args.args
        assert action == "prepare" and len(worker.managed_metadata) == 2
        assert "Hörtest-Analyse abgeschlossen" in status
    else:
        prepare.assert_not_called()
        assert window.run_state == main.RunState.ERROR
        assert "kein Hörtest vorbereitet" in window.analytics_panel.hearing_status.text()
        if case == "empty":
            assert "2 Titel ohne gültiges Analyseergebnis" in status
        else:
            assert "Hörtest-Analyse unvollständig" in status
