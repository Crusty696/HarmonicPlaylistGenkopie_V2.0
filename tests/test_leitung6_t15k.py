"""Serverknopf vor dem ersten started, ohne Netzwerk oder Prozessstart."""
from unittest.mock import MagicMock, Mock

import pytest
from PyQt6.QtCore import QProcess

import main
from tests.test_main_workers import _window


@pytest.fixture
def starting(qtbot, monkeypatch, tmp_path):
    win = _window(qtbot, monkeypatch)
    win._hearing_set_path = str(tmp_path)
    socket = MagicMock()
    socket.socket.return_value.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 12345)
    monkeypatch.setattr(main, "socket", socket)
    processes = Mock(side_effect=lambda parent: Mock(state=Mock(return_value=QProcess.ProcessState.Starting)))
    processes.ProcessState = QProcess.ProcessState
    monkeypatch.setattr(main, "QProcess", processes)
    timers = {}
    monkeypatch.setattr(main, "QTimer", Mock(side_effect=main.QTimer, singleShot=timers.__setitem__))
    win._update_hearing_buttons()
    win.analytics_panel.hearing_server_button.click()
    yield win, timers, processes
    win._hearing_process = None


def _fail_before_started(win):
    first = win._hearing_process
    first.state.return_value = QProcess.ProcessState.NotRunning
    first.errorOccurred.connect.call_args.args[0](QProcess.ProcessError.FailedToStart)
    assert win._hearing_process is None
    assert win.analytics_panel.hearing_server_button.text() == "Bewerten im Browser"


def _swap(win):
    views = win._prepare_uebergangs_views([], {}, [], 2.0, None)
    win._commit_uebergangs_views(views, [], {}, None)


@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("swap", [False, True])
def test_starting_button_stops_owned_process(starting, retry, swap):
    win, timers, processes = starting
    if retry:
        _fail_before_started(win)
        timers[150]()
    if swap:
        _swap(win)
    current = win._hearing_process
    assert current.state() == QProcess.ProcessState.Starting
    button = win.analytics_panel.hearing_server_button
    assert button.isEnabled()
    assert button.text() == "Server beenden"
    button.click()
    current.terminate.assert_called_once()
    current.state.return_value = QProcess.ProcessState.NotRunning
    current.finished.connect.call_args.args[0](1, QProcess.ExitStatus.CrashExit)
    timers[1500]()
    current.kill.assert_not_called()
    assert processes.call_count == 1 + int(retry)
    assert button.text() == "Bewerten im Browser"
    assert win.analytics_panel.hearing_open_button.isEnabled()


@pytest.mark.parametrize("swap", [False, True])
@pytest.mark.parametrize("during_warning", [False, True])
def test_manual_retry_port_failure_releases_controls(starting, monkeypatch, swap, during_warning):
    win, timers, processes = starting
    _fail_before_started(win)
    retry = timers[150]
    if swap:
        _swap(win)
    main.socket.socket.side_effect = OSError("port unavailable")
    warning = Mock(side_effect=lambda *_: retry() if during_warning else None)
    monkeypatch.setattr(main.QMessageBox, "warning", warning)
    panel = win.analytics_panel
    panel.hearing_server_button.click()
    warning.assert_called_once()
    if not during_warning:
        retry()
    assert main.socket.socket.call_count == 2
    assert processes.call_count == 1
    assert win._hearing_server_retry is None and win._hearing_process is None
    assert panel.hearing_open_button.isEnabled()
    assert panel.hearing_rating_button.isEnabled()
    assert panel.hearing_server_button.isEnabled()
    assert panel.hearing_server_button.text() == "Bewerten im Browser"
