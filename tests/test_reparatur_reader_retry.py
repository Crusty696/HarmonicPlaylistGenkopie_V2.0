"""Wiederanlauf des Rekordbox-Singletons ausschließlich mit simulierten Readern."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from hpg_core import rekordbox_importer as rb


@pytest.fixture
def source(monkeypatch, tmp_path):
    state = SimpleNamespace(now=100., opens=0, scans=0, closes=0, locked=False,
                            anlz_locked=False, empty=False, title="alt",
                            path=str(tmp_path / "metadata-only.wav"))

    class Database:
        def __init__(self):
            state.opens += 1

        def get_content(self):
            state.scans += 1
            if not state.empty:
                yield SimpleNamespace(FolderPath=state.path, FileNameL="metadata-only.wav",
                                      ID=1, BPM=12800, Title=state.title, Rating=0)
            if state.locked:
                raise rb.ReadOnlyRekordboxError("simulierte Sperre")

        def read_anlz_files(self, content_id):
            if state.anlz_locked:
                raise rb.ReadOnlyRekordboxError("simulierter Leseabbruch")
            return {}

        def close(self):
            state.closes += 1

    monkeypatch.setattr(rb, "_rekordbox_importer", None)
    monkeypatch.setattr(rb, "Rekordbox6Database", Database, raising=False)
    monkeypatch.setattr(rb, "REKORDBOX_AVAILABLE", True)
    monkeypatch.setattr(rb, "monotonic", lambda: state.now, raising=False)
    monkeypatch.delenv("HPG_DISABLE_REKORDBOX", raising=False)
    return state


def test_reopen_after_read_error_loads_current_metadata(source):
    first = rb.get_rekordbox_importer()
    assert first.get_track_data(source.path).title == "alt"
    source.anlz_locked = True
    with pytest.raises(rb.ReadOnlyRekordboxError):
        first.get_beatgrid(source.path)
    assert first.db is None and not first.track_cache and source.closes == 1
    source.anlz_locked = False
    source.title = "neu"
    second = rb.get_rekordbox_importer()
    assert second is not first
    assert second.get_track_data(source.path).title == "neu"
    assert rb.get_rekordbox_importer() is second
    assert source.scans == 2


def test_locked_start_retries_without_scan_per_track(source):
    source.locked = True
    first = rb.get_rekordbox_importer()
    assert not first.track_cache and first.db is None
    for _ in range(2500):
        assert rb.get_rekordbox_importer() is first
    assert source.scans == 1
    source.now += 5
    for _ in range(2500):
        assert not rb.get_rekordbox_importer().is_available()
    assert source.scans == source.closes == 2
    source.locked = False
    source.title = "entsperrt"
    source.now += 10
    assert rb.get_rekordbox_importer().get_track_data(source.path).title == "entsperrt"
    assert source.scans == 3


def test_continuing_anlz_error_throttles_successful_full_scans(source):
    source.anlz_locked = True
    for _ in range(100):
        reader = rb.get_rekordbox_importer()
        if reader.is_available():
            with pytest.raises(rb.ReadOnlyRekordboxError):
                reader.get_beatgrid(source.path)
    assert source.scans <= 2
    source.anlz_locked = False
    source.now += 60
    assert rb.get_rekordbox_importer().is_available()


@pytest.mark.parametrize("disabled", ["environment", "dependency", "empty"])
def test_inactive_or_empty_does_not_rescan(source, monkeypatch, disabled):
    if disabled == "environment":
        monkeypatch.setenv("HPG_DISABLE_REKORDBOX", "1")
    elif disabled == "dependency":
        monkeypatch.setattr(rb, "REKORDBOX_AVAILABLE", False)
    else:
        source.empty = True
    first = rb.get_rekordbox_importer()
    for _ in range(10):
        source.now += 120
        assert rb.get_rekordbox_importer() is first
    assert source.opens == source.scans == int(source.empty)


def test_concurrent_reopen_has_one_scan(source, monkeypatch):
    reader = rb.get_rekordbox_importer()
    reader.close()
    entered, release = Event(), Event()
    database = rb.Rekordbox6Database

    def slow_open():
        entered.set()
        release.wait(3)
        return database()

    monkeypatch.setattr(rb, "Rekordbox6Database", slow_open)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(rb.get_rekordbox_importer) for _ in range(4)]
        try:
            assert entered.wait(1)
        finally:
            release.set()
        readers = [task.result(timeout=3) for task in futures]
    assert len({id(item) for item in readers}) == 1
    assert readers[0].is_available() and source.scans == 2


def test_retry_delay_starts_after_failed_open_and_is_bounded(source, monkeypatch):
    database = rb.Rekordbox6Database
    attempts = []

    def blocked():
        attempts.append(source.now)
        source.now += 12  # selbst ein langsamer Öffnungsversuch verbraucht keine Wartezeit
        raise OSError("simulierte Sperre")

    monkeypatch.setattr(rb, "Rekordbox6Database", blocked)
    for count, delay in enumerate((5, 10, 20, 40, 60, 60), start=1):
        closed = rb.get_rekordbox_importer()
        assert closed.db is None and len(attempts) == count
        source.now += delay - 1
        assert rb.get_rekordbox_importer() is closed
        source.now += 1
    monkeypatch.setattr(rb, "Rekordbox6Database", database)
    assert rb.get_rekordbox_importer().is_available()
    assert source.scans == 1


def test_explicit_disable_blocks_due_retry(source, monkeypatch):
    source.locked = True
    first = rb.get_rekordbox_importer()
    source.locked = False
    source.now += 120
    monkeypatch.setenv("HPG_DISABLE_REKORDBOX", "1")
    assert rb.get_rekordbox_importer() is first
    assert source.scans == 1
    monkeypatch.delenv("HPG_DISABLE_REKORDBOX")
    assert rb.get_rekordbox_importer().is_available()
    assert source.scans == 2
