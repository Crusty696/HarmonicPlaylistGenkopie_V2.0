"""Regressionstests: fehlgeschlagene Track-Analysen loggen WARNING mit Dateiname."""
import logging
from concurrent.futures.process import BrokenProcessPool

from hpg_core import parallel_analyzer as pa
from hpg_core.models import Track


class _FakeFuture:
    def __init__(self, outcome):
        self._outcome = outcome

    def result(self, timeout=None):
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return self._outcome

    def cancel(self):
        return True


class _FakeExecutor:
    def __init__(self, outcomes):
        self._outcomes = list(outcomes)
        self._processes = {}

    def submit(self, fn, file_path, *args, **kwargs):
        return _FakeFuture(self._outcomes.pop(0))

    def shutdown(self, wait=False, cancel_futures=True):
        pass


class _DummyCueOwner:
    def __init__(self, max_workers=1):
        self.max_workers = max_workers

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def register_generation(self):
        return None

    def cancel_generation(self, generation):
        return None


def _stub_parallel_infra(monkeypatch, executors):
    queue = list(executors)
    monkeypatch.setattr(pa.cue_service, "CueServiceOwner", _DummyCueOwner)
    monkeypatch.setattr(pa, "_create_executor", lambda max_workers, cue_owner=None: queue.pop(0))
    monkeypatch.setattr(pa, "_shutdown_executor", lambda executor: None)
    monkeypatch.setattr(pa, "_terminate_executor_processes", lambda executor: None)
    monkeypatch.setattr(
        pa,
        "wait",
        lambda futures, timeout=None, return_when=None: (set(futures), set()),
    )


def test_failed_and_degraded_tracks_log_warning_with_filename(monkeypatch, caplog):
    ok_track = Track(
        filePath="/music/ok_track.aiff",
        fileName="ok_track.aiff",
        analysis_mode="librosa_full_or_tail",
    )
    degraded_track = Track(
        filePath="/music/degraded_track.mp3",
        fileName="degraded_track.mp3",
        analysis_mode="rekordbox_degraded",
    )
    _stub_parallel_infra(
        monkeypatch,
        [_FakeExecutor([ok_track, None, degraded_track])],
    )

    progress_messages = []
    analyzer = pa.ParallelAnalyzer(max_workers=2)
    with caplog.at_level(logging.WARNING, logger="hpg_core.parallel_analyzer"):
        results = analyzer.analyze_files(
            [
                "/music/ok_track.aiff",
                "/music/solar_plexus.mp3",
                "/music/degraded_track.mp3",
            ],
            progress_callback=lambda cur, tot, msg: progress_messages.append(msg),
        )

    assert [t.fileName for t in results] == ["ok_track.aiff"]
    assert "[FAILED] solar_plexus.mp3" in progress_messages
    assert "[FAILED] degraded_track.mp3" in progress_messages

    warning_messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "hpg_core.parallel_analyzer"
        and record.levelno == logging.WARNING
    ]
    assert any("solar_plexus.mp3" in msg for msg in warning_messages)
    assert any("degraded_track.mp3" in msg for msg in warning_messages)
    assert not any("ok_track.aiff" in msg for msg in warning_messages)


def test_failed_track_in_safe_mode_recovery_logs_warning_with_filename(monkeypatch, caplog):
    _stub_parallel_infra(
        monkeypatch,
        [
            _FakeExecutor([BrokenProcessPool("synthetic crash")]),
            _FakeExecutor([None]),
        ],
    )

    progress_messages = []
    analyzer = pa.ParallelAnalyzer(max_workers=1)
    with caplog.at_level(logging.WARNING, logger="hpg_core.parallel_analyzer"):
        results = analyzer.analyze_files(
            ["/music/broken_recovery.mp3"],
            progress_callback=lambda cur, tot, msg: progress_messages.append(msg),
        )

    assert results == []
    assert "[FAILED] broken_recovery.mp3" in progress_messages

    warning_messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == "hpg_core.parallel_analyzer"
        and record.levelno == logging.WARNING
    ]
    assert any("broken_recovery.mp3" in msg for msg in warning_messages)
