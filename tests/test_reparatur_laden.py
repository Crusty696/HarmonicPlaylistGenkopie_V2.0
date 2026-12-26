"""Schnelles Laden gespeicherter Titel: Prozess-Pool, ANLZ-Auszug, Analysepfade."""
import contextlib
import struct
import threading
from concurrent.futures import Future


import pytest

from hpg_core import parallel_analyzer as pa
from hpg_core import rekordbox_readonly as ro
from hpg_core.models import Track


@pytest.fixture
def pools(monkeypatch):
    created = []

    def create(workers, owner=None):
        class Pool:
            closed = False

            def submit(self, func, path, *args, **kwargs):
                future = Future()
                track = Track(filePath=path, fileName=path, bpm=140.0, duration=300.0)
                track.analysis_origin = Pool.origin
                track.analysis_mode = "rekordbox_fast_tail"
                future.set_result(track)
                return future
        Pool.origin = pools_origin[0]
        created.append(Pool())
        return created[-1]

    def close(executor):
        executor.closed = True

    pools_origin = ["cache"]
    monkeypatch.setattr(pa.cue_service, "CueServiceOwner", lambda **kw: contextlib.nullcontext())
    monkeypatch.setattr(pa, "_create_executor", create)
    monkeypatch.setattr(pa, "_shutdown_executor", close)
    monkeypatch.setattr(pa, "_terminate_executor_processes", close)
    return created, pools_origin


def test_saved_titles_share_one_pool(pools):
    created, _ = pools
    names = [f"track-{i}.wav" for i in range(12)]
    result = pa.ParallelAnalyzer(max_workers=2).analyze_files(names)
    assert [track.filePath for track in result] == names
    assert len(created) == 1 and created[0].closed


def test_new_analyses_still_renew_the_pool(pools):
    created, origin = pools
    origin[0] = "fresh"
    result = pa.ParallelAnalyzer(max_workers=2).analyze_files([f"track-{i}.wav" for i in range(12)])
    assert len(result) == 12
    assert len(created) == 3 and all(pool.closed for pool in created)


def test_cancel_closes_the_shared_pool(pools):
    created, _ = pools
    done = []
    with pytest.raises(InterruptedError):
        pa.ParallelAnalyzer(max_workers=2).analyze_files(
            [f"track-{i}.wav" for i in range(12)],
            progress_callback=lambda *args: done.append(args),
            cancel_callback=lambda: len(done) >= 5)
    assert len(created) == 1 and created[0].closed


def _tag(name, body):
    return name + struct.pack(">II", 12, 12 + len(body)) + body


def _file(*tags):
    body = b"".join(tags)
    return b"PMAI" + struct.pack(">II", 28, 28 + len(body)) + b"\0" * 16 + body


def test_only_beatgrid_and_phrases_are_kept():
    grid, phrases = _tag(b"PQTZ", b"grid"), _tag(b"PSSI", b"phrases!")
    assert ro._used_anlz_part(_file(grid, _tag(b"PWV5", b"x" * 500), phrases)) == _file(grid, phrases)


@pytest.mark.parametrize("raw", [
    b"", b"PMAI", b"XXXX" + _file()[4:],
    _file(_tag(b"PWV5", b"abcd"))[:-2],
    _file(b"PWV5" + struct.pack(">II", 12, 900)),
    _file(b"PWV5" + struct.pack(">II", 12, 0)),
])
def test_damaged_file_goes_to_the_parser_unchanged(raw):
    assert ro._used_anlz_part(raw) == raw


def test_analysis_paths_are_read_once_per_database_state(tmp_path, monkeypatch):
    database = tmp_path / "master.db"
    database.write_bytes(b"1")
    guards, queries = [], []

    @contextlib.contextmanager
    def guard(path):
        guards.append(path)
        yield

    def run(query):
        queries.append(1)
        return {"7": f"/stand{len(queries)}/ANLZ0000.DAT"}

    monkeypatch.setattr(ro, "_guard", guard)
    reader = ro.ReadOnlyRekordboxDatabase.__new__(ro.ReadOnlyRekordboxDatabase)
    reader._path, reader._lock, reader._closed = database, threading.RLock(), False
    reader._analysis_paths, reader._run = None, run
    assert [reader._analysis_data_path(7), reader._analysis_data_path("7")] == ["/stand1/ANLZ0000.DAT"] * 2
    assert reader._analysis_data_path("8") is None
    assert len(queries) == 1 and len(guards) == 3
    database.write_bytes(b"geaendert")
    assert reader._analysis_data_path("7") == "/stand2/ANLZ0000.DAT"
