"""Ein defektes Pipe-Ende darf die Kalibrierungsbereinigung nicht verhindern."""
import multiprocessing
import shutil
import tempfile
from unittest.mock import Mock, call

import pytest

from hpg_core import hearing_calibration
from hpg_core.hearing_jobs import HearingCalibrationWorker


@pytest.mark.parametrize("failure", ["receiver", "sender", "cancel", "process_error"])
def test_pipe_close_error_still_reaps_child_and_reports_failure(tmp_path, monkeypatch, failure):
    worker = HearingCalibrationWorker(tmp_path, None)
    results = []
    worker.completed.connect(results.append)
    context, receiver, sender = Mock(), Mock(), Mock()
    context.Pipe.return_value = receiver, sender
    child = context.Process.return_value
    child.is_alive.side_effect = [True, False, False]
    root = tmp_path / "calibration"
    monkeypatch.setattr(tempfile, "mkdtemp", lambda **kwargs: str(root))
    monkeypatch.setattr(multiprocessing, "get_context", lambda method: context)
    validate = Mock()
    monkeypatch.setattr(hearing_calibration, "validate_proposal", validate)
    receiver.poll.return_value = True
    receiver.recv.return_value = (True, {"output": "Fit erfolgreich"})
    if failure == "cancel":
        receiver.poll.side_effect = lambda timeout: worker.request_cancel()
    if failure == "sender":
        sender.close.side_effect = OSError("sender close failed")
    else:
        receiver.close.side_effect = OSError("receiver close failed")
    if failure == "process_error":
        child.close.side_effect = OSError("process close failed")
    cleanup = Mock()
    monkeypatch.setattr(shutil, "rmtree", cleanup)
    order = Mock()
    order.attach_mock(child, "child")
    order.attach_mock(cleanup, "cleanup")

    # Synchron ausführen, damit eine unbehandelte Ausnahme direkt den Test trifft.
    worker.run()

    receiver.close.assert_called_once()
    assert sender.close.call_count == 2
    assert order.mock_calls == [
        call.child.start(), call.child.join(timeout=0.1), call.child.is_alive(),
        call.child.terminate(), call.child.join(timeout=2), call.child.is_alive(),
        call.child.is_alive(), call.child.close(),
    ] + ([] if failure == "process_error" else [call.cleanup(root)])
    result, = results
    assert not result["ok"] and not result.get("cancelled")
    assert "proposal" not in result
    if failure == "process_error":
        assert "process close failed" in result["output"]
        assert str(root) in result["cleanup_warning"]
    else:
        assert "close failed" in result["output"]
    if failure in ("receiver", "process_error"):
        validate.assert_called_once()
    else:
        validate.assert_not_called()
