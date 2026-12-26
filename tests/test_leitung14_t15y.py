"""Qt-Abbruch während Maximin und nach Überschreiten der Publikationsgrenze."""
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QMessageBox

from hpg_core import hearing_workflow as workflow
from hpg_core.hearing_jobs import HearingPrepareWorker
from tests.test_main_workers import _window
from tools import rate_transitions as rate


@pytest.mark.parametrize("publishing,clicks", [(False, 1), (False, 2), (True, 2)])
def test_cancel_clicks_until_worker_finishes(qtbot, monkeypatch, tmp_path, publishing, clicks):
    win = _window(qtbot, monkeypatch)
    panel = win.analytics_panel
    win.content_stack.setCurrentWidget(panel)
    win.show()
    warning = Mock()
    monkeypatch.setattr(QMessageBox, "warning", warning)
    root = tmp_path / "input"
    root.mkdir()
    identity = tmp_path / "identity.txt"
    identity.write_text("synthetic")
    target = tmp_path / "result"
    config = workflow.PrepareConfig("einzel", target, identity, count=1, source_roots=(root,))
    worker = HearingPrepareWorker(config, win)
    token = worker.cancel
    reached, resume = Event(), Event()
    published, results = [], []

    def pause():
        reached.set()
        if not resume.wait(10):
            raise TimeoutError("Qt-Klicks ausstehend")

    def producer(args):
        rounds = 0

        def checkpoint():
            nonlocal rounds
            rounds += 1
            if not publishing and rounds == 2:
                pause()
            args.hpg_cancel.checkpoint()

        rate.maximin_auswahl([[0.0], [1.0], [0.5]], 3, checkpoint=checkpoint)
        (args.out / "marker.txt").write_text("complete")
        return 0

    rename = rate._publiziere_staging

    def publish(stage, destination):
        if publishing:
            pause()
        rename(stage, destination)
        published.append(destination)

    monkeypatch.setattr(rate, "_befehl_prepare_intern", producer)
    monkeypatch.setattr(rate, "_publiziere_staging", publish)
    monkeypatch.setattr(workflow, "write_source_manifest", lambda stage, *_: stage / "marker.txt")
    session = SimpleNamespace(manifest={}, producer_manifest=None, pair_count=1, clip_count=1)
    monkeypatch.setattr(workflow, "load_source_session", lambda *_args, **_kwargs: session)
    worker.completed.connect(results.append)
    assert win._start_hearing_worker(worker, "prepare")
    messages = []
    button = panel.hearing_cancel_button
    try:
        qtbot.waitUntil(reached.is_set, timeout=5000)
        assert button.isVisible() and button.isEnabled()
        assert token.state == (token.PUBLISHING if publishing else token.RUNNING)
        for _ in range(clicks):
            qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
            messages.append(panel.hearing_status.text())
            assert token.state == (token.PUBLISHING if publishing else token.CANCELLED)
            assert not results and not target.exists()
    finally:
        resume.set()
        qtbot.waitUntil(lambda: win._hearing_worker is None, timeout=10000)

    result, = results
    warning.assert_not_called()
    assert not button.isEnabled() and not list(tmp_path.glob(".result.staging-*"))
    final = panel.hearing_status.text()
    if publishing:
        assert all("Publikation bereits begonnen" in message for message in messages)
        assert token.state == token.COMPLETE and published == [target]
        assert (target / "marker.txt").read_text() == "complete"
        assert result["ok"] and "vorbereitet" in final and str(target) in final
        return

    assert not result["ok"] and result["cancelled"]
    assert not published and not target.exists() and not win._hearing_set_path
    assert "abgebrochen" in final.lower() and "Publikation" not in final
    assert all("Abbruch angefordert" in message and "Publikation" not in message
               for message in messages)
