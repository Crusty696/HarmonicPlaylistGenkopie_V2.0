"""Zwei echte GUI-Serverstarts mit demselben synthetischen Einzelhörtest."""
import csv
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import Mock

from PyQt6.QtCore import QProcess, Qt, QUrl
from PyQt6.QtNetwork import QNetworkProxy, QNetworkRequest

import main
from tests.test_gui_einbau import _window
from tests.test_hearing_ratings import make_session


def _request(qtbot, network, base, route, *, session=None, note=None, expected=200):
    request = QNetworkRequest(QUrl(base + route))
    request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                         QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
    request.setTransferTimeout(20000)
    if note is None:
        reply = network.get(request)
    else:
        request.setRawHeader(b"Content-Type", b"application/json")
        request.setRawHeader(b"X-HPG-Session", session)
        payload = json.dumps({"pair_id": "p_k1", "note": note}).encode()
        reply = network.post(request, payload)
    try:
        qtbot.waitUntil(reply.isFinished, timeout=25000)
        assert reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) == expected
        return bytes(reply.readAll())
    finally:
        if not reply.isFinished():
            reply.abort()
        reply.deleteLater()


def test_qt_server_rejects_old_page_after_restart(qtbot, tmp_path, monkeypatch):
    folder = tmp_path / "satz"
    make_session(folder, "einzel")
    ratings = folder / "bewertung.csv"
    db = tmp_path / "leer.db"
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("VACUUM")
        assert not connection.execute("SELECT name FROM sqlite_master").fetchall()
    initial_db = db.read_bytes()
    browser, warning, retry = Mock(return_value=True), Mock(), Mock()
    monkeypatch.setattr(main.QDesktopServices, "openUrl", browser)
    monkeypatch.setattr(main.QMessageBox, "warning", warning)
    window = _window(qtbot, monkeypatch, tmp_path)
    monkeypatch.setattr(window, "_schedule_hearing_server_retry", retry)
    network = window._hearing_network
    network.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
    window._hearing_set_path = str(folder)
    window._hearing_cache_path = str(db)
    panel = window.analytics_panel
    window.content_stack.setCurrentWidget(panel)
    window._update_hearing_buttons()
    button = panel.hearing_server_button

    @contextmanager
    def server():
        assert window._hearing_process is None
        assert button.isVisible() and button.isEnabled()
        browser.reset_mock()
        try:
            qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
            process = window._hearing_process
            assert isinstance(process, QProcess) and process.parent() is window
            args = process.arguments()
            assert Path(args[0]).resolve() == Path(main.__file__).parent / "tools" / "hoertest_server.py"
            assert args[args.index("--dir") + 1] == str(folder)
            assert args[args.index("--cache") + 1] == str(db)
            port = int(args[args.index("--port") + 1])
            qtbot.waitUntil(lambda: browser.called or retry.called or warning.called, timeout=35000)
            warning.assert_not_called()
            retry.assert_not_called()
            browser.assert_called_once()
            base = browser.call_args.args[0].toString()
            assert base == f"http://127.0.0.1:{port}"

            def request(route, **options):
                assert window._hearing_process is process
                assert process.state() == QProcess.ProcessState.Running
                return _request(qtbot, network, base, route, **options)

            page = request("/")
            token = re.search(rb"const sitzung = '([a-f0-9]+)'", page)
            assert token and b"X-HPG-Session" in page
            yield request, token[1]
            assert button.text() == "Server beenden"
            with qtbot.waitSignal(process.finished, timeout=8000):
                qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
            assert window._hearing_process is None and not window._hearing_server_started
            assert button.isEnabled() and button.text() == "Bewerten im Browser"
            retry.assert_not_called()
            browser.assert_called_once()
        finally:
            own = window._hearing_process
            if own is not None and own.parent() is window and own.state() != QProcess.ProcessState.NotRunning:
                window._hearing_server_stop_requested = True
                own.kill()
                assert own.waitForFinished(5000) or own.state() == QProcess.ProcessState.NotRunning

    def csv_notes():
        with ratings.open(encoding="utf-8-sig", newline="") as stream:
            return [(row["pair_id"], row["bewertung"]) for row in csv.DictReader(stream)]

    def data_notes(request, token):
        rows = json.loads(request("/daten?session=" + token.decode("ascii")))
        return [(row["pair_id"], row["bewertung"]) for row in rows]

    with server() as (request, old):
        assert data_notes(request, old) == csv_notes() == [("p_k1", ""), ("p_k2", "")]
        assert json.loads(request("/note", session=old, note=5)) == {"ok": True}
        assert csv_notes() == [("p_k1", "5"), ("p_k2", "")]
        saved = ratings.read_bytes()

    with server() as (request, current):
        assert current != old
        assert data_notes(request, current) == [("p_k1", "5"), ("p_k2", "")]
        request("/daten?session=" + old.decode("ascii"), expected=409)
        request("/note", session=old, note=2, expected=409)
        assert ratings.read_bytes() == saved
        assert json.loads(request("/note", session=current, note=2)) == {"ok": True}
        assert data_notes(request, current) == csv_notes() == [("p_k1", "2"), ("p_k2", "")]
    assert db.read_bytes() == initial_db
