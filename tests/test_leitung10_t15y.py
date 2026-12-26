"""Letzte Note im nativen Hörtest beim Schließen während der Quellenprüfung."""
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QTimer

from hpg_core import hearing_managed, hearing_playback, hearing_ratings
from hpg_core.hearing_panel import HearingRatingDialog
from tests.test_main_workers import _window
from tests.test_paket1_hoertest import Pruefung, RenderThread, _wav


@pytest.mark.parametrize("failure,detail", [
    ("source", "Quelle ersetzt"),
    ("write", "Datenträger voll"),
    (None, "Bewertung gespeichert."),
])
def test_last_rating_status_after_close(qtbot, monkeypatch, tmp_path, failure, detail):
    win = _window(qtbot, monkeypatch)
    win._hearing_set_path = str(tmp_path)
    win.content_stack.setCurrentWidget(win.analytics_panel)
    win._update_hearing_buttons()
    win.show()
    panel = win.analytics_panel
    clip = {
        "pair_id": "p1", "clip_id": "p1", "ratings": {"bewertung": "3"},
        "path": None, "spec": {"nr": 1}, "gewaehlt": "",
        "sources": [{"path": "synthetic.wav", "size_bytes": 1, "sha256": "0" * 64}],
    }
    session = {"mode": "einzel", "groups": [{"id": "p1", "ratings": {}, "clips": [clip]}]}
    check = Pruefung()
    if failure == "source":
        check.fehler = detail
    save = Mock(side_effect=OSError(detail) if failure == "write" else None)
    monkeypatch.setattr(hearing_managed, "resolve_association", lambda *_: None)
    monkeypatch.setattr(hearing_ratings, "load_session", lambda *_: session)
    monkeypatch.setattr(hearing_ratings, "save_rating", save)
    monkeypatch.setattr(hearing_playback, "_check_sources", check)
    monkeypatch.setattr(hearing_playback, "HearingAudioWorker", RenderThread)
    monkeypatch.setattr(RenderThread, "instanzen", [])
    original_exec = HearingRatingDialog.exec
    closed, errors = [], []

    def interact(dialog):
        try:
            assert dialog.isVisible()
            dialog.play_button.click()
            render, = RenderThread.instanzen
            render.audio_ready.emit(_wav())
            render.freigabe.set()
            qtbot.waitUntil(lambda: dialog._audio_worker is None)
            button = dialog.rating_boxes["bewertung"].buttons[5]
            assert button.isEnabled()
            button.click()
            assert check.laeuft.wait(3)
            dialog.close()
            assert dialog.isVisible() and not closed and not save.called
        except Exception as exc:
            errors.append(exc)
            dialog.reject()
        finally:
            for render in RenderThread.instanzen:
                render.freigabe.set()
            check.freigabe.set()

    def run_modal(dialog):
        monkeypatch.setattr(dialog.player, "play", lambda: None)
        monkeypatch.setattr(dialog.player, "setSourceDevice", lambda *_: None)
        dialog.finished.connect(lambda code: closed.append(
            (code, dialog.status_label.text(), dialog._source_check_worker, dialog._audio_worker)))
        QTimer.singleShot(0, lambda: interact(dialog))
        return original_exec(dialog)

    monkeypatch.setattr(HearingRatingDialog, "exec", run_modal)
    assert panel.hearing_rating_button.isEnabled()
    panel.hearing_rating_button.click()
    qtbot.waitUntil(lambda: bool(closed) and not win._hearing_native_active, timeout=10000)
    if errors:
        raise errors[0]
    (code, dialog_text, source_worker, audio_worker), = closed
    assert (code, source_worker, audio_worker) == (0, None, None)
    assert detail in dialog_text
    assert clip["ratings"]["bewertung"] == ("3" if failure else "5")
    if failure == "source":
        save.assert_not_called()
    else:
        save.assert_called_once_with(str(tmp_path), "/note", {"pair_id": "p1", "note": 5})
    assert panel.hearing_status.isVisible()
    status = panel.hearing_status.text()
    if failure:
        assert dialog_text in status
    else:
        assert status == "Native Bewertung beendet. Gespeicherte Noten bleiben erhalten; kein Audit-Nachweis."
