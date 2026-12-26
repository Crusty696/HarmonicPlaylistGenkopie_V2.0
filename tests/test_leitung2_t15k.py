"""Hörtest-Prozessgrenzen und lauflokale Bibliotheksoptionen."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest
from PyQt6.QtCore import QProcess

import main
from tests.test_main_workers import _window


@pytest.fixture
def server(qtbot, monkeypatch, tmp_path):
    win = _window(qtbot, monkeypatch)
    win._hearing_set_path = str(tmp_path)
    socket = MagicMock()
    socket.socket.return_value.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 12345)
    monkeypatch.setattr(main, "socket", socket)
    processes = Mock(side_effect=lambda parent: Mock(state=Mock(return_value=QProcess.ProcessState.Running)))
    processes.ProcessState = QProcess.ProcessState
    monkeypatch.setattr(main, "QProcess", processes)
    timers = {}
    monkeypatch.setattr(main, "QTimer", Mock(side_effect=main.QTimer, singleShot=timers.__setitem__))
    win._start_hearing_server()
    yield win, win._hearing_process, timers, processes
    win._hearing_process = None


@pytest.mark.parametrize("timeout", [False, True])
def test_stop_timer_owns_only_original_process(server, timeout):
    win, first, timers, _ = server
    if timeout:
        win._probe_hearing_server(first, "", -1)
    else:
        win._start_hearing_server()
    first.terminate.assert_called_once()
    first.state.return_value = QProcess.ProcessState.NotRunning
    win._hearing_server_finished(first)
    win._start_hearing_server()
    second = win._hearing_process
    assert second is not first
    timers[1500]()
    second.kill.assert_not_called()
    first.kill.assert_not_called()


@pytest.mark.parametrize("running", [True, False])
def test_error_after_stop_never_retries(server, running):
    win, first, timers, _ = server
    win._start_hearing_server()
    if not running:
        first.state.return_value = QProcess.ProcessState.NotRunning
    win._hearing_server_failed(first)
    if running:
        assert win._hearing_process is first
        timers[1500]()
        first.kill.assert_called_once()
        first.state.return_value = QProcess.ProcessState.NotRunning
    win._hearing_server_finished(first, 1)
    first.deleteLater.assert_called_once()
    assert win._hearing_process is None
    assert 150 not in timers


@pytest.mark.parametrize("failure", ["error", "exit"])
@pytest.mark.parametrize("action", ["retry", "start", "ended", "folder", "cache", "restart"])
def test_retry_belongs_to_one_server_start(server, failure, action):
    win, first, timers, processes = server
    first.state.return_value = QProcess.ProcessState.NotRunning
    if failure == "error":
        win._hearing_server_failed(first)
    else:
        win._hearing_server_finished(first, 1)
    retry = timers[150]
    if action in ("start", "ended"):
        win._start_hearing_server()
        if action == "ended":
            win._hearing_server_finished(win._hearing_process)
    elif action == "folder":
        win._hearing_set_path += "/other"
    elif action == "cache":
        win._hearing_cache_path = "other"
    elif action == "restart":
        win.restart_app()
    current = win._hearing_process
    count = processes.call_count
    retry()
    if action == "retry":
        assert processes.call_count == count + 1
        assert win._hearing_port_attempts == 2
    else:
        assert processes.call_count == count
        assert win._hearing_process is current


def _maintenance(win, args):
    # Nur den Wartungszweig ausführen, ohne App-Start oder Cache-Initialisierung.
    tree = ast.parse(Path(main.__file__).read_text(encoding="utf-8-sig"))
    branch = next(n for n in ast.walk(tree) if isinstance(n, ast.If)
                  and "--prepare-library" in ast.unparse(n.test))
    scope = dict(vars(main), window=win, sys=SimpleNamespace(argv=["main.py", *args]),
                 QTimer=SimpleNamespace(singleShot=lambda ms, callback: callback()))
    exec(compile(ast.Module(body=[branch], type_ignores=[]), main.__file__, "exec"), scope)


@pytest.fixture
def analysis(qtbot, monkeypatch):
    win = _window(qtbot, monkeypatch)
    box = win.library_panel.analysis_workers_box
    box.setRange(0, 8)
    box.setValue(3)
    monkeypatch.setattr(main.AnalysisWorker, "start", lambda self: None)
    monkeypatch.setattr(main.candidate_choices, "snapshot", lambda: {})
    factory = Mock()
    monkeypatch.setattr(main, "ParallelAnalyzer", factory)
    monkeypatch.setattr(main.os, "cpu_count", lambda: 8)
    return win, factory, box, win._settings.value(main.GUI_SETTINGS_KEY)


@pytest.mark.parametrize("mode,policy", [("--prepare-library", "reuse"), ("--verify-library-cache", "only")])
@pytest.mark.parametrize("args,expected", [
    ([], call()), (["--workers=0"], call()), (["--workers=1"], call(max_workers=1)),
    (["--workers=99"], call(max_workers=8)), (["--workers=-1"], call()),
])
def test_cli_workers_are_local(analysis, tmp_path, mode, policy, args, expected):
    win, factory, box, stored = analysis
    _maintenance(win, [mode, str(tmp_path), *args])
    assert win.worker.cache_policy == policy
    win.worker._create_analyzer()
    assert factory.call_args == expected
    assert win._settings.value(main.GUI_SETTINGS_KEY) == stored
    assert box.value() == 3


def test_invalid_folder_preserves_gui(analysis, tmp_path):
    win, _, box, stored = analysis
    with pytest.raises(SystemExit):
        _maintenance(win, ["--prepare-library", str(tmp_path / "absent"), "--workers=1"])
    assert win._settings.value(main.GUI_SETTINGS_KEY) == stored
    assert box.value() == 3


def test_gui_still_uses_selected_workers(analysis, tmp_path):
    win, factory, _, _ = analysis
    win.library_panel.current_folder = str(tmp_path)
    win.start_analysis()
    win.worker._create_analyzer()
    factory.assert_called_once_with(max_workers=3)


@pytest.mark.parametrize("failure", ["error", "exit"])
@pytest.mark.parametrize("action", ["stop", "restart", "port", "pending", "retry"])
def test_started_server_retry_controls(server, monkeypatch, failure, action):
    win, first, timers, processes = server
    panel = win.analytics_panel
    monkeypatch.setattr(win, "_probe_hearing_server", Mock())
    monkeypatch.setattr(main.QMessageBox, "warning", Mock())
    first.started.connect.call_args.args[0]()
    assert panel.hearing_server_button.text() == "Server beenden"
    assert not panel.hearing_open_button.isEnabled()
    first.state.return_value = QProcess.ProcessState.NotRunning
    if failure == "error":
        first.errorOccurred.connect.call_args.args[0](QProcess.ProcessError.Crashed)
    else:
        first.finished.connect.call_args.args[0](1, QProcess.ExitStatus.CrashExit)
    retry = timers[150]
    if action == "stop":
        assert panel.hearing_server_button.isEnabled()
        panel.hearing_server_button.click()
    elif action == "restart":
        win.restart_app()
    elif action == "port":
        main.socket.socket.side_effect = OSError("busy")
    elif action == "pending":
        win._hearing_analysis_pending = (None, None, 1)
    retry()
    if action == "retry":
        assert processes.call_count == 2
        assert win._hearing_process is not None
        assert not panel.hearing_open_button.isEnabled()
        return
    assert processes.call_count == 1
    assert win._hearing_process is None
    assert panel.hearing_server_button.text() == "Bewerten im Browser"
    assert panel.hearing_open_button.isEnabled() == (action != "pending")


def test_running_process_kept_on_read_error(server):
    win, first, timers, _ = server
    first.errorOccurred.connect.call_args.args[0](QProcess.ProcessError.ReadError)
    assert win._hearing_process is first
    first.deleteLater.assert_not_called()
    assert 150 not in timers
    win._start_hearing_server()
    first.terminate.assert_called_once()


@pytest.mark.parametrize("swap", [False, True])
def test_failed_before_started_then_port_error_unlocks_selection(server, monkeypatch, swap):
    win, first, timers, processes = server
    first.state.return_value = QProcess.ProcessState.Starting
    win._update_hearing_buttons()
    assert not win.analytics_panel.hearing_open_button.isEnabled()
    first.state.return_value = QProcess.ProcessState.NotRunning
    first.errorOccurred.connect.call_args.args[0](QProcess.ProcessError.FailedToStart)
    if swap:
        views = win._prepare_uebergangs_views([], {}, [], 2.0, None)
        win._commit_uebergangs_views(views, [], {}, None)
    warning = Mock()
    monkeypatch.setattr(main.QMessageBox, "warning", warning)
    main.socket.socket.side_effect = OSError("port unavailable")
    timers[150]()
    warning.assert_called_once()
    assert processes.call_count == 1
    assert win._hearing_process is None and win._hearing_server_retry is None
    panel = win.analytics_panel
    assert panel.hearing_open_button.isEnabled()
    assert panel.hearing_rating_button.isEnabled()
    assert panel.hearing_server_button.text() == "Bewerten im Browser"


def test_server_stop_survives_missing_set_directory(server, monkeypatch, tmp_path):
    win, first, _, processes = server
    monkeypatch.setattr(win, "_probe_hearing_server", Mock())
    first.started.connect.call_args.args[0]()
    original = main.os.path.isdir
    monkeypatch.setattr(main.os.path, "isdir", lambda path: False if path == str(tmp_path) else original(path))
    win._update_hearing_buttons()
    button = win.analytics_panel.hearing_server_button
    assert button.text() == "Server beenden"
    assert button.isEnabled()
    button.click()
    first.terminate.assert_called_once()
    first.state.return_value = QProcess.ProcessState.NotRunning
    first.finished.connect.call_args.args[0](0, QProcess.ExitStatus.NormalExit)
    assert button.text() == "Bewerten im Browser"
    assert not button.isEnabled()
    assert processes.call_count == 1
