"""Fortschritt der Hörtestanalyse mit echten Qt-Abschlüssen und isolierter Vorbereitung."""
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import main
from hpg_core import hearing_jobs, hearing_managed, hearing_workflow
from hpg_core.models import Track
from tests.test_leitung3_t15k import maintenance_branch
from tests.test_main_workers import _window


def _upper(win):
    progress = win.library_panel.progress_widget
    return progress.progress_bar.value(), progress.percent_label.text()


@pytest.fixture
def hearing(qtbot, monkeypatch, tmp_path):
    win = _window(qtbot, monkeypatch)
    root = tmp_path / "selected"
    root.mkdir()
    for name in ("a.wav", "b.wav"):
        (root / name).touch()
    config = SimpleNamespace(source_roots=(root,), output_dir=tmp_path / "set", cache=tmp_path / "unused")
    win.library_panel.current_folder = str(root)
    monkeypatch.setattr(main.candidate_choices, "snapshot", lambda: {})
    monkeypatch.setattr(main, "resolve_run_scoring_context", lambda *_: {})
    monkeypatch.setattr(main, "apply_resource_limits", lambda tracks: tracks)
    monkeypatch.setattr(main, "get_error_reporter", Mock())
    monkeypatch.setattr(main.QMessageBox, "warning", Mock())
    release = Event()
    release.set()

    def analyze(files, *, progress_callback, cancel_callback, **kwargs):
        progress_callback(1, 2, "Erster Titel")
        if not release.wait(5) or cancel_callback():
            raise InterruptedError
        tracks = []
        for path in files:
            track = Track(path, "test.wav", duration=120., bpm=128., analysis_mode="librosa_full_or_tail")
            track.analysis_origin = "cache"
            tracks.append(track)
        progress_callback(2, 2, "Beide Titel")
        return tracks

    monkeypatch.setattr(main, "ParallelAnalyzer", lambda **kw: SimpleNamespace(analyze_files=analyze))
    # Tatsächlichen HearingPrepareWorker laufen lassen, ohne Dateien zu veröffentlichen.
    ownership = SimpleNamespace(analysis_origin="cache", analysis_origins=(("a", "cache"), ("b", "cache")))
    monkeypatch.setattr(hearing_managed, "write_snapshot", Mock(return_value=ownership))
    monkeypatch.setattr(hearing_managed, "bind_set", Mock(return_value=None))
    monkeypatch.setattr(hearing_managed, "discard_unpublished_snapshot", Mock())
    monkeypatch.setattr(hearing_workflow, "create_set", Mock(return_value=SimpleNamespace(
        pair_count=1, clip_count=2, warnings=())))
    handoff = []
    start = win._start_hearing_worker

    def observe(worker, action):
        handoff.append((action, len(worker.managed_metadata), win.worker is None, _upper(win)))
        return start(worker, action)

    monkeypatch.setattr(win, "_start_hearing_worker", observe)
    yield win, config, release, handoff
    release.set()
    for worker in (win.worker, win._hearing_worker):
        if worker is not None and worker.isRunning():
            assert worker.wait(3000)


def _settled(win):
    return win.worker is None and win._hearing_analysis_pending is None and win._hearing_worker is None


def test_successful_hearing_analysis_reaches_full_progress(hearing, qtbot):
    win, config, _, handoff = hearing
    assert win.start_analysis(_hearing_config=config)
    qtbot.waitUntil(lambda: _settled(win), timeout=5000)
    assert win.run_state == main.RunState.SUCCESS
    assert "Hörtest-Analyse abgeschlossen" in win.status_bar.status_label.text()
    assert win.status_bar.progress_bar.isHidden()
    assert win.analytics_panel.hearing_prepare_button.isEnabled()
    assert "2 Cache" in win.analytics_panel.hearing_status.text()
    hearing_workflow.create_set.assert_called_once()
    hearing_managed.bind_set.assert_called_once()
    assert len(handoff) == 1 and handoff[0][:3] == ("prepare", 2, True)
    assert (handoff[0][3], _upper(win)) == ((100, "100,00 %"), (100, "100,00 %"))


def test_cancel_during_hearing_analysis_resets_progress(hearing, qtbot):
    win, config, release, handoff = hearing
    release.clear()
    assert win.start_analysis(_hearing_config=config)
    try:
        qtbot.waitUntil(lambda: _upper(win)[0] == 40)
        win._cancel_hearing_work()
        assert win.run_state == main.RunState.CANCELLING
    finally:
        release.set()
    qtbot.waitUntil(lambda: _settled(win), timeout=5000)
    assert win.run_state == main.RunState.CANCELLED
    assert _upper(win) == (0, "0,00 %")
    assert not handoff and not win._run_is_active()
    hearing_workflow.create_set.assert_not_called()


def test_rejected_analysis_start_does_not_report_completion(hearing, monkeypatch):
    win, config, _, handoff = hearing
    monkeypatch.setattr(main.candidate_choices, "snapshot", Mock(side_effect=TimeoutError("locked")))
    assert win.start_analysis(_hearing_config=config) is False
    assert "Analyse nicht gestartet" in win.status_bar.status_label.text()
    assert _settled(win) and not handoff and not win._run_is_active()
    assert _upper(win)[0] == 0


def test_prepare_worker_start_error_releases_controls(hearing, qtbot, monkeypatch):
    win, config, _, handoff = hearing
    monkeypatch.setattr(hearing_jobs.HearingPrepareWorker, "start", Mock(side_effect=RuntimeError("blocked")))
    assert win.start_analysis(_hearing_config=config)
    qtbot.waitUntil(lambda: _settled(win), timeout=5000)
    assert len(handoff) == 1 and handoff[0][:3] == ("prepare", 2, True)
    assert "Vorgang nicht gestartet: blocked" in win.analytics_panel.hearing_status.text()
    assert win.analytics_panel.hearing_prepare_button.isEnabled()
    assert not win._run_is_active()
    hearing_workflow.create_set.assert_not_called()


@pytest.mark.parametrize("for_hearing", [True, False])
def test_analysis_worker_start_error_does_not_leave_pending_job(hearing, monkeypatch, for_hearing):
    win, config, _, handoff = hearing
    old = [Track("old.wav", "old.wav"), Track("reserve.wav", "reserve.wav")]
    win.playlist = old[:1]
    win.analyzed_raw_tracks = old
    settings = win._run_settings = {"folder": "old"}
    issues = win._analysis_issues = (main.AnalysisIssue("analysis_result_missing", "old", ""),)
    win._playlist_selection_warning = "previous"
    monkeypatch.setattr(main.AnalysisWorker, "start", Mock(side_effect=RuntimeError("blocked")))
    assert win.start_analysis(_hearing_config=config if for_hearing else None) is False
    assert not handoff and _settled(win) and not win._run_is_active()
    assert win.run_state == main.RunState.ERROR
    assert win._previous_analysis is None and win.analyzed_raw_tracks is old
    assert win._run_settings is settings and win._analysis_issues is issues
    assert win._playlist_selection_warning == "previous"
    assert _upper(win)[0] == 0 and win.status_bar.progress_bar.isHidden()
    assert "blocked" in win.status_bar.status_label.text()
    assert win.analytics_panel.hearing_prepare_button.isEnabled()


def test_exception_after_real_start_keeps_running_worker(hearing, qtbot, monkeypatch):
    win, config, release, handoff = hearing
    release.clear()
    start = main.AnalysisWorker.start

    def started_then_raised(worker):
        start(worker)
        raise RuntimeError("after start")

    monkeypatch.setattr(main.AnalysisWorker, "start", started_then_raised)
    try:
        assert win.start_analysis(_hearing_config=config)
        qtbot.waitUntil(lambda: _upper(win)[0] == 40)
        assert win.worker.isRunning() and win._hearing_analysis_pending[1] is win.worker
        assert win.run_state == main.RunState.AUDIO and win._run_is_active()
        assert not win.start_analysis() and not handoff
    finally:
        release.set()
    qtbot.waitUntil(lambda: _settled(win), timeout=5000)
    assert win.run_state == main.RunState.SUCCESS and len(handoff) == 1


@pytest.mark.parametrize("mode", ["--prepare-library", "--verify-library-cache"])
def test_unattended_worker_start_failure_exits_once(hearing, monkeypatch, maintenance_branch, mode):
    win, config, _, _ = hearing
    timers = []
    timer = SimpleNamespace(singleShot=lambda delay, callback: timers.append((delay, callback)))
    monkeypatch.setattr(main, "QTimer", timer)
    monkeypatch.setattr(main.AnalysisWorker, "start", Mock(side_effect=RuntimeError("blocked")))
    app = Mock()
    argv = ["main.py", mode, str(config.source_roots[0]), "--exit-when-done"]
    exec(maintenance_branch, dict(vars(main), sys=SimpleNamespace(argv=argv), window=win, app=app))
    timers.pop(0)[1]()
    assert win._exit_code == 1 and not win._exit_when_done
    # Die Kandidatenprüfung hat eigene Tests.
    assert [t for t in timers if t[1] != win._sync_candidate_check] == [(0, win._close_and_exit)]
    assert _settled(win) and not win._run_is_active()
    assert win.run_state == main.RunState.ERROR


def test_finished_worker_with_queued_result_keeps_ownership(hearing, qtbot, monkeypatch):
    win, config, _, handoff = hearing
    start = main.AnalysisWorker.start

    def finished_then_raised(worker):
        start(worker)
        if not worker.wait(3000):
            raise TimeoutError("worker did not finish")
        raise RuntimeError("after finish")

    monkeypatch.setattr(main.AnalysisWorker, "start", finished_then_raised)
    assert win.start_analysis(_hearing_config=config)
    assert win.worker.isFinished() and not win.worker.isRunning()
    assert win._hearing_analysis_pending[1] is win.worker and not handoff
    qtbot.waitUntil(lambda: _settled(win), timeout=5000)
    assert len(handoff) == 1 and win.run_state == main.RunState.SUCCESS
    assert _upper(win) == (100, "100,00 %")


def test_incomplete_hearing_analysis_never_reports_full_progress(hearing, qtbot, monkeypatch):
    win, config, _, handoff = hearing
    factory = main.ParallelAnalyzer

    def incomplete(files, **kwargs):
        return factory().analyze_files(files, **kwargs)[:1]

    monkeypatch.setattr(main, "ParallelAnalyzer", lambda **kw: SimpleNamespace(analyze_files=incomplete))
    updates = []
    win.library_panel.progress_widget.progress_bar.valueChanged.connect(updates.append)
    assert win.start_analysis(_hearing_config=config)
    qtbot.waitUntil(lambda: _settled(win), timeout=5000)
    assert win.run_state == main.RunState.ERROR and not handoff
    assert "unvollständig" in win.status_bar.status_label.text()
    assert 100 not in updates and _upper(win)[0] < 100
