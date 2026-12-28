import logging
import logging.handlers
import sys
from pathlib import Path

import pytest

import hpg_core.logging_config as logging_config
from hpg_core.logging_config import (
    setup_logging,
    set_module_level,
    get_debug_logger,
    _CompactFormatter,
    _FileFormatter,
    MODULE_LEVELS,
    _resolve_default_log_dir,
)

@pytest.fixture(autouse=True)
def cleanup_logging(tmp_path, monkeypatch):
    """Fixture to save and restore logging state around each test and use tmp_path."""
    # Monkeypatch LOG_DIR and LOG_FILE to use tmp_path so we don't pollute the actual logs directory
    monkeypatch.setattr("hpg_core.logging_config.LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr("hpg_core.logging_config.LOG_FILE", tmp_path / "logs" / "hpg.log")

    root = logging.getLogger()
    old_level = root.level
    old_handlers = list(root.handlers)

    # Save loggers' levels that might be modified
    saved_levels = {}
    for module in MODULE_LEVELS.keys():
        saved_levels[module] = logging.getLogger(module).level

    for lib in ["librosa", "numba", "audioread", "matplotlib", "PIL"]:
        saved_levels[lib] = logging.getLogger(lib).level

    yield

    # Restore root logger
    root.setLevel(old_level)
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        handler.close()
    for handler in old_handlers:
        root.addHandler(handler)

    # Restore module levels
    for module, level in saved_levels.items():
        logging.getLogger(module).setLevel(level)


def test_setup_logging_defaults():
    root = setup_logging()

    assert root.level == logging.DEBUG

    handlers = root.handlers
    assert len(handlers) == 2

    stream_handlers = [h for h in handlers if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.handlers.RotatingFileHandler)]
    file_handlers = [h for h in handlers if isinstance(h, logging.handlers.RotatingFileHandler)]

    assert len(stream_handlers) == 1
    assert stream_handlers[0].stream == sys.stderr
    assert stream_handlers[0].level == logging.INFO
    assert isinstance(stream_handlers[0].formatter, _CompactFormatter)

    assert len(file_handlers) == 1
    # Check that it ends with hpg.log (since we monkeypatched the path it won't equal LOG_FILE statically)
    assert file_handlers[0].baseFilename.endswith("hpg.log")
    assert file_handlers[0].level == logging.DEBUG
    assert isinstance(file_handlers[0].formatter, _FileFormatter)

    # Check that module levels are applied
    for module in MODULE_LEVELS.keys():
        assert logging.getLogger(module).level == logging.INFO

    # Check that external libs are quiet
    for lib in ["librosa", "numba", "audioread", "matplotlib", "PIL"]:
        assert logging.getLogger(lib).level == logging.WARNING


def test_default_log_dir_uses_project_logs_in_source_mode(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)

    assert _resolve_default_log_dir() == (
        Path(logging_config.__file__).resolve().parent.parent / "logs"
    )


def test_default_log_dir_uses_local_app_data_in_frozen_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    assert _resolve_default_log_dir() == tmp_path / "HPG" / "logs"


def test_setup_logging_creates_nested_frozen_log_directory(tmp_path, monkeypatch):
    nested_log_dir = tmp_path / "HPG" / "logs"
    monkeypatch.setattr(logging_config, "LOG_DIR", nested_log_dir)
    monkeypatch.setattr(logging_config, "LOG_FILE", nested_log_dir / "hpg.log")

    setup_logging(log_to_console=False)

    assert nested_log_dir.is_dir()
    assert (nested_log_dir / "hpg.log").is_file()


def test_setup_logging_level():
    root = setup_logging(level="DEBUG")
    handlers = root.handlers
    stream_handlers = [h for h in handlers if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.handlers.RotatingFileHandler)]
    assert len(stream_handlers) == 1
    assert stream_handlers[0].level == logging.DEBUG


def test_setup_logging_no_file():
    root = setup_logging(log_to_file=False)
    handlers = root.handlers
    file_handlers = [h for h in handlers if isinstance(h, logging.handlers.RotatingFileHandler)]
    assert len(file_handlers) == 0


def test_setup_logging_no_console():
    root = setup_logging(log_to_console=False)
    handlers = root.handlers
    stream_handlers = [h for h in handlers if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.handlers.RotatingFileHandler)]
    assert len(stream_handlers) == 0


def test_setup_logging_replaces_handlers():
    setup_logging()
    root = logging.getLogger()
    initial_handler_count = len(root.handlers)

    # Call again to ensure old handlers are removed
    setup_logging()
    root = logging.getLogger()
    assert len(root.handlers) == initial_handler_count


def test_compact_formatter():
    formatter = _CompactFormatter()

    # Test formatting of standard message
    record = logging.LogRecord(
        name="hpg_core.analysis",
        level=logging.INFO,
        pathname="analysis.py",
        lineno=10,
        msg="Test message",
        args=(),
        exc_info=None
    )
    formatted = formatter.format(record)
    assert formatted == "[INFO] analysis: Test message"

    # Test formatting for exporters
    record_exporter = logging.LogRecord(
        name="hpg_core.exporters.m3u8_exporter",
        level=logging.ERROR,
        pathname="m3u8_exporter.py",
        lineno=20,
        msg="Export failed",
        args=(),
        exc_info=None
    )
    formatted_exporter = formatter.format(record_exporter)
    assert formatted_exporter == "[ERROR] exporters.m3u8_exporter: Export failed"

    # Coverage for the elif without replacing hpg_core first
    # This specifically tests the `elif short_name.startswith("hpg_core.exporters.")` logic
    # though it normally wouldn't be hit because "hpg_core." matches first
    # We pass it explicitly
    record_exporter_direct = logging.LogRecord(
        name="hpg_core.exporters.test",
        level=logging.INFO,
        pathname="test.py",
        lineno=10,
        msg="Export msg",
        args=(),
        exc_info=None
    )
    # The current logic will hit the first if branch anyway, but we just verify it works
    formatted_exporter_direct = formatter.format(record_exporter_direct)
    assert formatted_exporter_direct == "[INFO] exporters.test: Export msg"

    # Test formatting with arbitrary logger name
    record_other = logging.LogRecord(
        name="other.module",
        level=logging.DEBUG,
        pathname="other.py",
        lineno=30,
        msg="Other message",
        args=(),
        exc_info=None
    )
    formatted_other = formatter.format(record_other)
    assert formatted_other == "[DEBUG] other.module: Other message"

    # Test fallback tags
    record_unknown = logging.LogRecord(
        name="test",
        level=45, # Custom level
        pathname="test.py",
        lineno=1,
        msg="Unknown level",
        args=(),
        exc_info=None
    )
    formatted_unknown = formatter.format(record_unknown)
    assert formatted_unknown == "[Level 45] test: Unknown level"

    # Test with exception info
    try:
        1 / 0
    except ZeroDivisionError:
        exc_info = sys.exc_info()

    record_exc = logging.LogRecord(
        name="hpg_core.test",
        level=logging.ERROR,
        pathname="test.py",
        lineno=1,
        msg="Exception occurred",
        args=(),
        exc_info=exc_info
    )
    formatted_exc = formatter.format(record_exc)
    assert "[ERROR] test: Exception occurred" in formatted_exc
    assert "ZeroDivisionError" in formatted_exc


def test_file_formatter():
    formatter = _FileFormatter()
    record = logging.LogRecord(
        name="hpg_core.analysis",
        level=logging.INFO,
        pathname="analysis.py",
        lineno=10,
        msg="Test message",
        args=(),
        exc_info=None
    )
    formatted = formatter.format(record)
    assert "INFO" in formatted
    assert "[hpg_core.analysis]" in formatted
    assert "Test message" in formatted
    # Check that it starts with a timestamp (like "2023-10-27 10:00:00")
    assert len(formatted.split()) >= 3


def test_set_module_level():
    module_name = "hpg_core.test_module"
    logger = logging.getLogger(module_name)

    # Set to DEBUG
    set_module_level(module_name, "DEBUG")
    assert logger.level == logging.DEBUG

    # Set to WARNING
    set_module_level(module_name, "WARNING")
    assert logger.level == logging.WARNING


def test_get_debug_logger():
    name = "test_logger_name"
    logger = get_debug_logger(name)

    assert isinstance(logger, logging.Logger)
    assert logger.name == name



def test_worker_log_bridge_routes_warnings_with_basename_only_and_isolates_tracks(tmp_path):
    """Teil B: WARNING/ERROR landen mit Dateiname (nicht Pfad) in hpg.log, INFO/DEBUG nicht, kein Mischen."""
    setup_logging(level="INFO", log_to_file=True, log_to_console=False)
    log_file = tmp_path / "logs" / "hpg.log"

    bridge = logging_config.WorkerLogBridge()
    bridge.start()
    try:
        worker_handler = logging_config._WorkerQueueHandler(bridge.queue)
        worker_logger = logging.getLogger("hpg_core.test_worker_emit")
        worker_logger.propagate = False
        worker_logger.setLevel(logging.DEBUG)
        worker_logger.addHandler(worker_handler)
        try:
            with logging_config.track_log_context(r"D:\Geheim\Ordner\lied_eins.mp3"):
                worker_logger.debug("debug schritt")
                worker_logger.info("info schritt")
                worker_logger.warning("Takt unsicher")
            with logging_config.track_log_context(r"D:\Geheim\Ordner\lied_zwei.mp3"):
                worker_logger.error("NICHT gecacht")
            worker_logger.warning("Allgemeine Warnung")
        finally:
            worker_logger.removeHandler(worker_handler)
            worker_logger.propagate = True
    finally:
        bridge.stop()

    content = log_file.read_text(encoding="utf-8")
    assert "debug schritt" not in content
    assert "info schritt" not in content
    assert r"D:\Geheim\Ordner" not in content
    assert "[lied_eins.mp3] Takt unsicher" in content
    assert "[lied_zwei.mp3] NICHT gecacht" in content
    assert "[hpg_core.test_worker_emit]" in content
    assert "Allgemeine Warnung" in content
    for line in content.splitlines():
        if "Takt unsicher" in line:
            assert "lied_eins.mp3" in line and "lied_zwei.mp3" not in line
        if "NICHT gecacht" in line:
            assert "lied_zwei.mp3" in line and "lied_eins.mp3" not in line


def test_real_worker_process_warning_reaches_parent_hpg_log(tmp_path, monkeypatch):
    """Teil B (echter Prozess): Warnung aus echtem ParallelAnalyzer-Worker landet in hpg.log."""
    from hpg_core.parallel_analyzer import ParallelAnalyzer

    monkeypatch.setenv("HPG_CACHE_FILE", str(tmp_path / "cache.db"))
    monkeypatch.setenv("HPG_MIX_ANALYSER_DB", str(tmp_path / "no_mix.db"))
    monkeypatch.setenv("HPG_DISABLE_REKORDBOX", "1")
    setup_logging(level="INFO", log_to_file=True, log_to_console=False)
    log_file = tmp_path / "logs" / "hpg.log"

    # Defekte (nicht lesbare) MP3 provoziert reale WARNING/ERROR-Meldungen im Worker-Prozess
    bad_dir = tmp_path / "geheimer_unterordner"
    bad_dir.mkdir()
    bad_file = bad_dir / "kaputtes_lied_probe.mp3"
    bad_file.write_bytes(b"NOT_A_VALID_MP3_PAYLOAD_0123456789")

    tracks = ParallelAnalyzer(max_workers=1).analyze_files([str(bad_file)], use_rekordbox=False)
    assert tracks == []

    content = log_file.read_text(encoding="utf-8")
    lines = [ln for ln in content.splitlines() if "kaputtes_lied_probe.mp3" in ln and ("WARNING" in ln or "ERROR" in ln)]
    assert lines, f"Keine Worker-Warnung in hpg.log gefunden:\n{content}"
    worker_lines = [ln for ln in lines if "[kaputtes_lied_probe.mp3]" in ln]
    assert worker_lines, f"Liedname fehlt als Kontext-Tag in hpg.log:\n{content}"
    assert str(bad_dir) not in worker_lines[0]



def test_worker_log_bridge_survives_unreadable_entry_and_delivers_following_record(tmp_path):
    """Nachbesserung Punkt 2: Einzelner unlesbarer Queue-Eintrag darf die Bruecke nicht beenden."""
    import pickle
    import queue as py_queue
    import time

    setup_logging(level="INFO", log_to_file=True, log_to_console=False)
    log_file = tmp_path / "logs" / "hpg.log"

    good_record = logging.LogRecord(
        name="hpg_core.test_corrupt_recovery",
        level=logging.WARNING,
        pathname="test.py",
        lineno=1,
        msg="[nachfolger.mp3] Warnung nach defektem Eintrag",
        args=(),
        exc_info=None,
    )

    class _FlakyQueue:
        def __init__(self):
            self._items = [pickle.UnpicklingError("kaputter eintrag"), good_record]
            self.closed = False

        def get(self, timeout=None):
            if self._items:
                item = self._items.pop(0)
                if isinstance(item, BaseException):
                    raise item
                return item
            time.sleep(min(timeout or 0.01, 0.02))
            raise py_queue.Empty()

        def get_nowait(self):
            if self._items:
                item = self._items.pop(0)
                if isinstance(item, BaseException):
                    raise item
                return item
            raise py_queue.Empty()

        def close(self):
            self.closed = True

        def cancel_join_thread(self):
            pass

    bridge = logging_config.WorkerLogBridge()
    bridge.queue.close()
    bridge.queue.cancel_join_thread()
    bridge.queue = _FlakyQueue()
    bridge.start()
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if "[nachfolger.mp3] Warnung nach defektem Eintrag" in log_file.read_text(encoding="utf-8"):
                break
            time.sleep(0.02)
    finally:
        bridge.stop()

    content = log_file.read_text(encoding="utf-8")
    assert "[nachfolger.mp3] Warnung nach defektem Eintrag" in content
    assert bridge.queue.closed


def test_track_log_context_propagates_basename_to_background_thread(tmp_path):
    """Nachbesserung Punkt 3: Warnungen aus Nebenthreads desselben Workers tragen den Liednamen."""
    import threading

    setup_logging(level="INFO", log_to_file=True, log_to_console=False)
    log_file = tmp_path / "logs" / "hpg.log"

    bridge = logging_config.WorkerLogBridge()
    bridge.start()
    try:
        worker_handler = logging_config._WorkerQueueHandler(bridge.queue)
        worker_logger = logging.getLogger("hpg_core.test_subthread_emit")
        worker_logger.propagate = False
        worker_logger.setLevel(logging.DEBUG)
        worker_logger.addHandler(worker_handler)
        try:
            def _emit(text):
                worker_logger.warning(text)

            with logging_config.track_log_context(r"D:\Geheim\Ordner\nebenthread_song.flac"):
                t1 = threading.Thread(target=_emit, args=("Decoder-Warnung im Nebenthread",))
                t1.start()
                t1.join(timeout=2.0)

            # Nach Verlassen des Kontexts darf der alte Liedname nicht mehr kleben
            t2 = threading.Thread(target=_emit, args=("Neutrale Warnung danach",))
            t2.start()
            t2.join(timeout=2.0)
        finally:
            worker_logger.removeHandler(worker_handler)
            worker_logger.propagate = True
    finally:
        bridge.stop()

    content = log_file.read_text(encoding="utf-8")
    assert r"D:\Geheim\Ordner" not in content
    assert "[nebenthread_song.flac] Decoder-Warnung im Nebenthread" in content
    for line in content.splitlines():
        if "Neutrale Warnung danach" in line:
            assert "nebenthread_song.flac" not in line



def test_worker_log_bridge_stop_returns_within_bound_when_handler_blocks(tmp_path):
    """Nachbesserung 2 Punkt 1: stop() ruft nie selbst Handler auf und kehrt bei blockiertem Handler fristgerecht zurueck."""
    import threading
    import time

    setup_logging(level="INFO", log_to_file=True, log_to_console=False)
    entered = threading.Event()
    release = threading.Event()
    caller_tid = threading.get_ident()
    handler_tids = []

    class _BlockingHandler(logging.Handler):
        def emit(self, record):
            handler_tids.append(threading.get_ident())
            if not entered.is_set():
                entered.set()
                release.wait(timeout=5.0)

    root = logging.getLogger()
    blocker = _BlockingHandler(level=logging.WARNING)
    root.addHandler(blocker)
    bridge = logging_config.WorkerLogBridge()
    bridge.start()
    try:
        for idx in range(2):
            rec = logging.LogRecord(
                name="hpg_core.test_block",
                level=logging.WARNING,
                pathname="test.py",
                lineno=1,
                msg=f"[block_{idx}.mp3] Warnung {idx}",
                args=(),
                exc_info=None,
            )
            bridge.queue.put(rec)
        assert entered.wait(timeout=2.0), "Leserthread hat blockierenden Handler nicht erreicht"
        started = time.monotonic()
        bridge.stop()
        elapsed = time.monotonic() - started
        assert elapsed < 2.8, f"stop() blockierte zu lange: {elapsed:.2f}s"
        assert caller_tid not in handler_tids, "stop() darf Handler nicht im Aufrufer-Thread rufen"
    finally:
        release.set()
        root.removeHandler(blocker)


def test_worker_log_bridge_survives_value_error_on_unpack(tmp_path):
    """Nachbesserung 2 Befund 8: ValueError beim Entpacken beendet den laufenden Leserthread nicht."""
    import queue as py_queue
    import time

    setup_logging(level="INFO", log_to_file=True, log_to_console=False)
    log_file = tmp_path / "logs" / "hpg.log"

    good_record = logging.LogRecord(
        name="hpg_core.test_value_error_recovery",
        level=logging.WARNING,
        pathname="test.py",
        lineno=1,
        msg="[nach_value_error.mp3] Nach ValueError weiter aktiv",
        args=(),
        exc_info=None,
    )

    class _ValueErrorQueue:
        def __init__(self):
            self._items = [ValueError("bad unpack"), good_record]

        def get(self, timeout=None):
            if self._items:
                item = self._items.pop(0)
                if isinstance(item, BaseException):
                    raise item
                return item
            time.sleep(min(timeout or 0.01, 0.02))
            raise py_queue.Empty()

        def get_nowait(self):
            if self._items:
                item = self._items.pop(0)
                if isinstance(item, BaseException):
                    raise item
                return item
            raise py_queue.Empty()

        def close(self):
            pass

        def cancel_join_thread(self):
            pass

    bridge = logging_config.WorkerLogBridge()
    bridge.queue.close()
    bridge.queue.cancel_join_thread()
    bridge.queue = _ValueErrorQueue()
    bridge.start()
    try:
        # Muss noch VOR stop() vom laufenden Leser zugestellt werden!
        deadline = time.monotonic() + 1.5
        delivered = False
        while time.monotonic() < deadline:
            if "[nach_value_error.mp3] Nach ValueError weiter aktiv" in log_file.read_text(encoding="utf-8"):
                delivered = True
                break
            time.sleep(0.02)
        assert delivered, "Leserthread wurde durch ValueError beendet statt weiterzulaufen"
        assert bridge._thread is not None and bridge._thread.is_alive()
    finally:
        bridge.stop()
