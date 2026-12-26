"""Legacy-Hörtest vom Qt-Button bis zur echten Loopback-Antwort und zurück."""
from pathlib import Path
from unittest.mock import Mock

from PyQt6.QtCore import QProcess, Qt
from PyQt6.QtNetwork import QNetworkProxy, QNetworkRequest

import main
from tests.test_gui_einbau import _window


def test_gui_probes_own_loopback_server_then_stops_it(qtbot, tmp_path, monkeypatch):
    folder = tmp_path / "satz"
    (folder / "clips").mkdir(parents=True)
    (folder / "clips" / "a.wav").touch()
    ratings = folder / "bewertung.csv"
    fixture = b"pair_id,clip,bewertung\na,clips/a.wav,\n"
    ratings.write_bytes(fixture)
    cache = tmp_path / "nicht-vorhanden.db"
    browser = Mock(return_value=True)
    monkeypatch.setattr(main.QDesktopServices, "openUrl", browser)
    warning = Mock()
    monkeypatch.setattr(main.QMessageBox, "warning", warning)
    window = _window(qtbot, monkeypatch, tmp_path)
    window._hearing_network.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
    window._hearing_set_path = str(folder)
    window._hearing_cache_path = str(cache)
    panel = window.analytics_panel
    window.content_stack.setCurrentWidget(panel)
    window._update_hearing_buttons()
    button = panel.hearing_server_button
    assert button.isVisible() and button.isEnabled()
    assert window._hearing_process is None
    replies, stopped = [], []

    def record(reply):
        replies.append((reply.url(), reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)))

    window._hearing_network.finished.connect(record)
    # Bei Startfehlern keinen zweiten Prozess für diese Einzelprobe anfordern.
    retry = Mock()
    monkeypatch.setattr(window, "_schedule_hearing_server_retry", retry)
    try:
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        process = window._hearing_process
        assert isinstance(process, QProcess) and process.parent() is window
        process.finished.connect(lambda *_: stopped.append(process.state()))
        args = process.arguments()
        assert Path(args[0]).resolve() == Path(main.__file__).parent / "tools" / "hoertest_server.py"
        assert args[args.index("--dir") + 1] == str(folder)
        assert args[args.index("--cache") + 1] == str(cache)
        port = int(args[args.index("--port") + 1])
        assert 0 < port <= 65535
        qtbot.waitUntil(lambda: browser.called or retry.called or warning.called, timeout=35000)
        retry.assert_not_called()
        warning.assert_not_called()
        browser.assert_called_once()
        url, = browser.call_args.args
        assert url.toString() == f"http://127.0.0.1:{port}"
        assert (url, 200) in replies
        assert all(address.host() == "127.0.0.1" and address.port() == port for address, _ in replies)
        assert process.state() == QProcess.ProcessState.Running and process.processId() > 0
        assert window._hearing_server_started and button.text() == "Server beenden"
        assert url.toString() in panel.hearing_status.text()
        assert not panel.hearing_open_button.isEnabled()
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: window._hearing_process is None and bool(stopped), timeout=8000)
        assert stopped == [QProcess.ProcessState.NotRunning]
        assert not window._hearing_server_started and not window._hearing_server_stop_requested
        assert button.isEnabled() and button.text() == "Bewerten im Browser"
        assert panel.hearing_open_button.isEnabled()
        assert panel.hearing_status.text() == "Hörtest-Server beendet."
        assert ratings.read_bytes() == fixture and not cache.exists()
        browser.assert_called_once()
        retry.assert_not_called()
    finally:
        # Nur der von diesem Testfenster gestartete Prozess kommt infrage.
        own = window._hearing_process
        if own is not None and own.parent() is window and own.state() != QProcess.ProcessState.NotRunning:
            window._hearing_server_stop_requested = True
            own.kill()
            assert own.waitForFinished(5000) or own.state() == QProcess.ProcessState.NotRunning
