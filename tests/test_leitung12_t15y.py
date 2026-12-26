"""Abbruch des nativen Fits an der Grenze zwischen Empfang und Ergebnisdialog."""
import multiprocessing
import shutil
import tempfile
from threading import Event
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QDialog, QMessageBox

from hpg_core import hearing_calibration as calibration, hearing_jobs, hearing_panel
from tests.test_main_workers import _window


def _proposal(folder, operation_id, digest):
    fingerprint = {"size": 12, "sha256": "a" * 64}
    binding = dict(
        mode="einzel", purpose="regular", seed=20260820, genres=[],
        set_path=str(folder), cache_path=None, cache=None, sources={},
        files={"merkmale.csv": fingerprint, "bewertung.csv": fingerprint},
        build={"scheme": "sha256-path-bytes-v1", "files": 1, "sha256": "b" * 64},
    )
    data = dict(
        format=calibration.PROPOSAL_FORMAT, version=calibration.PROPOSAL_VERSION,
        operation_id=operation_id, binding=binding, audit_passed=False, audit=None,
        fit_status="passed", gate_updates={}, diagnose={}, candidate_report=None,
        single_proposal={"_diagnose": {"anzahl_bewertungen": 2}},
        live_applied=False, output="Synthetisches Ergebnis",
    )
    data["proposal_sha256"] = digest(data)
    return data


@pytest.mark.parametrize("stage", [
    "poll_empty", "poll", "recv", "validation", "cleanup", "cleanup_warning",
    "process_error", "early_cancel_process_error", "no_cancel", "no_cancel_warning",
    "no_cancel_process_error",
])
def test_cancel_at_result_delivery(qtbot, monkeypatch, tmp_path, stage):
    cancel = not stage.startswith("no_cancel")
    win = _window(qtbot, monkeypatch)
    panel = win.analytics_panel
    win.content_stack.setCurrentWidget(panel)
    win.show()
    (tmp_path / "bewertung.csv").write_text(
        "pair_id,clip,bewertung\na,clips/a.wav,5\nb,clips/b.wav,2\n", encoding="utf-8")
    win._hearing_set_path = str(tmp_path)
    win._update_hearing_buttons()
    options = Mock(cache=None, seed=20260820, genres=())
    options.exec.return_value = QDialog.DialogCode.Accepted
    monkeypatch.setattr(hearing_panel, "HearingFitDialog", Mock(return_value=options))
    apply = Mock(side_effect=AssertionError("Keine automatische Übernahme"))
    monkeypatch.setattr(hearing_jobs, "HearingApplyWorker", apply)
    warning = Mock()
    monkeypatch.setattr(QMessageBox, "warning", warning)

    reached, resume = Event(), Event()
    context, receiver, sender = Mock(), Mock(), Mock()
    context.Pipe.return_value = receiver, sender
    child = context.Process.return_value
    child.is_alive.return_value = False
    monkeypatch.setattr(multiprocessing, "get_context", lambda method: context)
    digest = calibration._digest

    def pause(point):
        if stage == point and not reached.is_set():
            reached.set()
            if not resume.wait(10):
                raise TimeoutError(point)

    def poll(timeout):
        pause("early_cancel_process_error")
        if stage == "poll_empty":
            pause("poll_empty")
            return False
        pause("poll")
        return True

    def receive():
        pause("recv")
        op_id = context.Process.call_args.kwargs["args"][4]
        return True, _proposal(tmp_path, op_id, digest)

    def checked_digest(value):
        # Innerhalb der echten validate_proposal, nicht beim Erzeugen der Daten.
        pause("validation")
        return digest(value)

    # Simulierte Restverzeichnisse bleiben ausschließlich im pytest-Ordner.
    work = tmp_path / "operation"
    work.mkdir()
    real_mkdtemp, real_rmtree = tempfile.mkdtemp, shutil.rmtree

    def make_temp(*args, **kwargs):
        if kwargs.get("prefix") == "hpg-calibration-":
            return str(work)
        return real_mkdtemp(*args, **kwargs)

    def cleanup(path, *args, **kwargs):
        if path == work:
            if stage in ("cleanup", "cleanup_warning"):
                pause(stage)
            if stage in ("cleanup_warning", "no_cancel_warning"):
                raise OSError("synthetic cleanup error")
        return real_rmtree(path, *args, **kwargs)

    def close_child():
        if stage.endswith("process_error"):
            pause("process_error")
            raise OSError("synthetic process error")

    monkeypatch.setattr(tempfile, "mkdtemp", make_temp)
    monkeypatch.setattr(shutil, "rmtree", cleanup)
    child.close.side_effect = close_child
    receiver.poll.side_effect = poll
    receiver.recv.side_effect = receive
    if stage == "poll_empty":
        child.is_alive.side_effect = [True, False, False, False]
    monkeypatch.setattr(calibration, "_digest", checked_digest)
    dialogs, results = [], []
    original_exec = hearing_panel.HearingCalibrationResultDialog.exec

    def observe_dialog(dialog):
        def dismiss():
            dialogs.append((dialog.isVisible(), dialog.apply_button.isEnabled(),
                            dialog.proposal["operation_id"], panel.hearing_status.text()))
            dialog.reject()
        QTimer.singleShot(0, dismiss)
        return original_exec(dialog)

    monkeypatch.setattr(hearing_panel.HearingCalibrationResultDialog, "exec", observe_dialog)
    completed = win._hearing_completed

    def observe_result(result, action, source):
        results.append(result)
        completed(result, action, source)

    monkeypatch.setattr(win, "_hearing_completed", observe_result)
    assert panel.hearing_fit_button.isEnabled()
    panel.hearing_fit_button.click()
    worker = win._hearing_worker
    try:
        assert isinstance(worker, hearing_jobs.HearingCalibrationWorker)
        if cancel:
            qtbot.waitUntil(reached.is_set, timeout=5000)
            assert panel.hearing_cancel_button.isEnabled()
            panel.hearing_cancel_button.click()
            assert worker._cancel.is_set()
            assert "Abbruch angefordert" in panel.hearing_status.text()
    finally:
        resume.set()
        qtbot.waitUntil(lambda: win._hearing_worker is None and not win._hearing_native_active,
                        timeout=10000)

    child.start.assert_called_once()
    child.close.assert_called_once()
    apply.assert_not_called()
    assert win._hearing_pending_proposal is None
    assert not panel.hearing_cancel_button.isEnabled()
    assert panel.hearing_fit_button.isEnabled()
    result, = results
    if stage.endswith("process_error"):
        assert not result["ok"] and not result.get("cancelled")
        assert "synthetic process error" in result["output"]
        assert str(work) in result["cleanup_warning"] and work.is_dir()
        assert result["output"] in panel.hearing_status.text()
        assert result["cleanup_warning"] in panel.hearing_status.text()
        warning.assert_called_once()
        assert "proposal" not in result and not dialogs
        return
    warning.assert_not_called()
    if stage.endswith("warning"):
        assert "synthetic cleanup error" in result["cleanup_warning"] and work.is_dir()
        if cancel:
            assert result["cleanup_warning"] in panel.hearing_status.text()
    else:
        assert not work.exists() and "cleanup_warning" not in result
    if cancel:
        assert result.get("cancelled")
        assert not result["ok"] and "proposal" not in result and not dialogs
        assert "abgebrochen" in panel.hearing_status.text().lower()
        return
    assert result["ok"] and not result["proposal"]["live_applied"]
    assert dialogs == [(True, False, result["proposal"]["operation_id"],
                        "Fit beendet. Vorschlag ist noch nicht produktiv übernommen.")]
