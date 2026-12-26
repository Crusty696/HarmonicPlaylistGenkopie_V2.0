"""Panelwechsel und überholte Serverereignisse mit echten Qt-Signalen."""
from unittest.mock import MagicMock, Mock

import pytest
from PyQt6.QtCore import QObject, QProcess, pyqtSignal

import main
from tests.test_main_workers import _window


class _Process(QObject):
    ProcessState = QProcess.ProcessState
    started = pyqtSignal()
    errorOccurred = pyqtSignal(object)
    finished = pyqtSignal(int, object)
    readyReadStandardError = pyqtSignal()

    def __init__(self, parent):
        super().__init__(parent)
        self.state = Mock(return_value=self.ProcessState.NotRunning)
        self.setProgram = Mock()
        self.setArguments = Mock()
        self.terminate = Mock()
        self.kill = Mock()
        self.waitForFinished = Mock(return_value=True)

    def start(self):
        self.state.return_value = self.ProcessState.Starting

    def running(self):
        self.state.return_value = self.ProcessState.Running
        self.started.emit()

    def fail_start(self):
        self.state.return_value = self.ProcessState.NotRunning
        self.errorOccurred.emit(QProcess.ProcessError.FailedToStart)

    def crash(self):
        self.state.return_value = self.ProcessState.NotRunning
        self.finished.emit(1, QProcess.ExitStatus.CrashExit)


@pytest.fixture
def browser(qtbot, monkeypatch, tmp_path):
    win = _window(qtbot, monkeypatch)
    win._hearing_set_path = str(tmp_path)
    processes, timers = [], []

    class Process(_Process):
        def __init__(self, parent):
            super().__init__(parent)
            processes.append(self)

    socket = MagicMock()
    socket.socket.return_value.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 12121)
    monkeypatch.setattr(main, "socket", socket)
    monkeypatch.setattr(main, "QProcess", Process)
    monkeypatch.setattr(main, "QTimer", Mock(side_effect=main.QTimer,
                        singleShot=lambda ms, callback: timers.append((ms, callback))))
    monkeypatch.setattr(win, "_hearing_network", Mock())
    monkeypatch.setattr(main, "QDesktopServices", Mock())
    win._update_hearing_buttons()
    win.analytics_panel.hearing_server_button.click()
    return win, processes, timers


def _swap(win):
    previous = win.analytics_panel
    views = win._prepare_uebergangs_views([], {}, [], 2.0, None)
    win._commit_uebergangs_views(views, [], {}, None)
    assert win.analytics_panel is not previous
    return win.analytics_panel


def _controls(panel, active):
    button = panel.hearing_server_button
    assert button.isEnabled()
    assert button.text() == ("Server beenden" if active else "Bewerten im Browser")
    assert panel.hearing_open_button.isEnabled() is not active
    assert panel.hearing_rating_button.isEnabled() is not active


def _ready(win, process):
    reply = win._hearing_network.get.return_value
    reply.attribute.return_value = 200
    reply.rawHeader.side_effect = {
        b"Server": b"HPG-Hoertest",
        b"Content-Type": b"text/html",
        b"X-HPG-Launch-Token": process._hpg_launch_token.encode(),
    }.__getitem__
    return reply.finished.connect.call_args.args[0]


def test_manual_restart_survives_old_retry_and_late_ready(browser):
    win, processes, timers = browser
    first, = processes
    first.fail_start()
    delay, retry = timers.pop()
    assert delay == 150
    _swap(win).hearing_server_button.click()
    _, second = processes
    panel = _swap(win)
    _controls(panel, True)
    retry()
    assert win._hearing_process is second and len(processes) == 2
    second.running()
    ready = _ready(win, second)
    _swap(win).hearing_server_button.click()
    second.terminate.assert_called_once()
    delay, kill = timers.pop()
    assert delay == 1500
    second.crash()
    _controls(win.analytics_panel, False)
    win.analytics_panel.hearing_server_button.click()
    _, _, third = processes
    panel = _swap(win)
    ready()
    kill()
    main.QDesktopServices.openUrl.assert_not_called()
    third.kill.assert_not_called()
    assert win._hearing_process is third and not timers
    _controls(panel, True)
    assert win.close()
    third.terminate.assert_called_once()
    third.waitForFinished.assert_called_once_with(1000)
    second.terminate.assert_called_once()


def test_manual_retry_failure_preserves_new_timer(browser):
    win, processes, timers = browser
    processes[0].fail_start()
    _swap(win).hearing_server_button.click()
    processes[1].fail_start()
    assert [ms for ms, _ in timers] == [150, 150]
    old, current = [callback for _, callback in timers]
    panel = _swap(win)
    old()
    assert len(processes) == 2 and win._hearing_process is None
    assert panel.hearing_server_button.text() == "Bewerten im Browser"
    current()
    assert len(processes) == 3 and win._hearing_process is processes[2]
    _controls(panel, True)
    processes[2].running()
    _ready(win, processes[2])()
    main.QDesktopServices.openUrl.assert_called_once()
    _controls(panel, True)


@pytest.mark.parametrize("stop_before_retry", [True, False])
def test_confirmed_server_crash_keeps_stop_across_swap(browser, stop_before_retry):
    win, processes, timers = browser
    first, = processes
    first.running()
    first.crash()
    delay, retry = timers.pop()
    assert delay == 150
    panel = _swap(win)
    _controls(panel, True)
    if stop_before_retry:
        panel.hearing_server_button.click()
        retry()
        assert len(processes) == 1
    else:
        retry()
        _, second = processes
        panel = _swap(win)
        _controls(panel, True)
        panel.hearing_server_button.click()
        second.terminate.assert_called_once()
        second.fail_start()
        delay, kill = timers.pop()
        assert delay == 1500
        kill()
        second.kill.assert_not_called()
    assert not timers and win._hearing_process is None and win._hearing_server_retry is None
    _controls(panel, False)
