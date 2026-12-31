"""Speicherung der optionalen Bassmuster ohne Änderung des Bibliothekscaches."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import sqlite3
from types import SimpleNamespace

import pytest

from hpg_core import caching, offbeat_cache
from hpg_core.offbeat_cache import OffbeatCache


OFFBEAT = ("offbeat", ("010", "010", "010"))
MIXED = ("mixed", ("010", "111", "010"))
KEY = "a" * 64


def test_separate_db_opens_lazily_and_never_records_in_analysis_file(tmp_path, monkeypatch):
    main = tmp_path / "library.db"
    main.write_bytes(b"untouched")
    monkeypatch.setattr(caching, "CACHE_FILE", str(main))
    cache = OffbeatCache()
    assert cache.path.parent == main.parent
    assert not cache.path.exists()
    with cache:
        assert cache.path.is_file()
        assert cache.path != main
    with pytest.raises(ValueError), OffbeatCache(main):
        pass
    assert main.read_bytes() == b"untouched"


def test_other_db_untouched(tmp_path):
    db = tmp_path / "foreign.db"
    with closing(sqlite3.connect(db)) as cn:
        cn.execute("CREATE TABLE unrelated (data TEXT)")
    before = db.read_bytes()
    with pytest.raises(ValueError), OffbeatCache(db):
        pass
    assert db.read_bytes() == before


def test_newer_schema_untouched(tmp_path):
    db = tmp_path / "results.db"
    with OffbeatCache(db):
        pass
    with closing(sqlite3.connect(db)) as cn:
        cn.execute("PRAGMA user_version = 999")
    before = db.read_bytes()
    with pytest.raises(ValueError), OffbeatCache(db):
        pass
    assert db.read_bytes() == before


def test_key_depends_on_source_model_version_and_current_window_plan(tmp_path, monkeypatch):
    from hpg_core import offbeat_dsp, offbeat_model

    path = tmp_path / "song"
    path.write_bytes(b"synthetic")
    track = SimpleNamespace(filePath=str(path), _pcm_identity="b" * 64, bpm=138.0,
                            first_downbeat=0.23, beatgrid_max_phase_error_ms=3.0)
    plan = (30., 120., 210.)
    monkeypatch.setattr(offbeat_dsp, "window_starts", lambda t: plan)
    key = OffbeatCache.key(track)
    assert key and key == OffbeatCache.key(track)
    for attr, value in (("_pcm_identity", "d" * 64), ("bpm", 139.0),
                        ("first_downbeat", 0.2), ("beatgrid_max_phase_error_ms", 4.0)):
        with monkeypatch.context() as patch:
            patch.setattr(track, attr, value)
            assert key != OffbeatCache.key(track)
    with monkeypatch.context() as patch:
        patch.setattr(offbeat_cache, "_DETECTOR", 2)
        assert key != OffbeatCache.key(track)
    with monkeypatch.context() as patch:
        patch.setattr(offbeat_model, "MODEL_HASH", "c" * 64)
        assert key != OffbeatCache.key(track)
    plan = ()
    assert OffbeatCache.key(track) is None
    plan = (30., 120., 211.)
    assert key != OffbeatCache.key(track)
    plan = (30., 120., 210.)
    path.write_bytes(b"changed-source")
    assert OffbeatCache.key(track) != key
    track.filePath = str(tmp_path / "missing")
    assert OffbeatCache.key(track) is None


def test_incomplete_or_conflicting_measurements_are_not_cached(tmp_path):
    db = tmp_path / "offbeat.db"
    with OffbeatCache(db) as cache:
        cache.put(KEY, ("unknown", ()))
        cache.put(None, OFFBEAT)
        assert cache.get(None) is None and cache.get(KEY) is None
        for result in [("offbeat", ()), ("offbeat", MIXED[1]), ("mixed", OFFBEAT[1]),
                       ("unknown", ("010", "010", "012")), ("unknown", ("000", "000"))]:
            with pytest.raises(ValueError):
                cache.put(KEY, result)
        assert cache.get(KEY) is None


@pytest.fixture
def psy_track(tmp_path, monkeypatch):
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "library.db"))
    path = tmp_path / "synthetic"
    path.write_bytes(b"synthetic")
    windows = [dict(offset_seconds=s, duration_seconds=16, reason="measured",
                    phase_error_ms=1.0) for s in (10., 50., 90.)]
    return SimpleNamespace(
        filePath=str(path), genre="Psytrance", bpm=138., duration=120., first_downbeat=0.,
        beatgrid_status="verified", beatgrid_windows_checked=3,
        beatgrid_max_phase_error_ms=1., downbeat_confidence=.7,
        bar_position_usage_blocked=False, phrase_anchor=0.,
        measurement_diagnostics={"grid": {"window_diagnostics": windows}},
    )


def test_existing_hit_does_not_override_a_revoked_grid_or_anchor(tmp_path, psy_track):
    track = psy_track
    windows = track.measurement_diagnostics["grid"]["window_diagnostics"]
    with OffbeatCache(tmp_path / "offbeat.db") as cache:
        key = cache.key(track)
        cache.put(key, OFFBEAT)
        assert cache.get(cache.key(track)) == OFFBEAT
        track.bar_position_usage_blocked = True
        assert cache.key(track) is None
        track.bar_position_usage_blocked = False
        windows[1]["reason"] = "unverifiable"
        assert cache.key(track) is None
        windows[1]["reason"] = "measured"
        windows[1]["offset_seconds"] += 0.25
        assert cache.get(cache.key(track)) is None


def test_damaged_record_is_a_cache_miss_and_can_be_replaced(tmp_path):
    db = tmp_path / "offbeat.db"
    with OffbeatCache(db) as cache:
        cache.put(KEY, MIXED)
    with OffbeatCache(db) as cache:
        assert cache.get(KEY) == MIXED
    with closing(sqlite3.connect(db)) as cn, cn:
        cn.execute("UPDATE results SET bits='010010010'")
    with OffbeatCache(db) as cache:
        assert cache.get(KEY) is None
        cache.put(KEY, OFFBEAT)
        assert cache.get(KEY) == OFFBEAT


def test_concurrent_first_open_and_restart(tmp_path):
    db = tmp_path / "nested" / "offbeat.db"

    def store(index):
        key = hashlib.sha256(str(index).encode()).hexdigest()
        with OffbeatCache(db) as cache:
            cache.put(key, OFFBEAT)
        return key

    with ThreadPoolExecutor(max_workers=4) as pool:
        keys = list(pool.map(store, range(12)))
    with OffbeatCache(db) as cache:
        assert all(cache.get(key) == OFFBEAT for key in keys)


def _run(track, cancelled=lambda: False, status=lambda message: None, mode="strict"):
    from hpg_core import offbeat

    return offbeat.analyze([track], {"offbeat_mode": mode}, cancelled, status)


def test_worker_does_not_touch_inactive_cache_and_reuses_measurement_across_modes(psy_track, monkeypatch):
    from hpg_core import offbeat, offbeat_dsp

    calls = []

    def classify(track, cancelled):
        calls.append(track.filePath)
        return MIXED

    monkeypatch.setattr(offbeat_dsp, "classify", classify)
    _run(psy_track, mode="off")
    assert not OffbeatCache().path.exists()
    _run(psy_track, mode="show")
    assert offbeat.selection([psy_track], "strict") == []
    fresh = SimpleNamespace(**vars(psy_track))
    del fresh._offbeat_result
    assert "1 aus Cache" in _run(fresh, mode="mixed")
    assert offbeat.selection([fresh], "mixed") == [fresh]
    assert fresh._offbeat_result == MIXED and calls == [psy_track.filePath]
    fresh.filePath += ".missing"
    _run(fresh, mode="mixed")
    assert fresh._offbeat_result == ("unknown", ())
    assert offbeat.selection([fresh], "mixed") == []


@pytest.mark.parametrize("stage", ["measurement", "hit"])
def test_worker_discards_results_if_source_changes_before_publication(psy_track, monkeypatch, stage):
    from pathlib import Path
    from hpg_core import offbeat, offbeat_dsp

    def changed(*args):
        Path(psy_track.filePath).write_bytes(b"changed while reading")
        return OFFBEAT

    before = OffbeatCache.key(psy_track)
    with monkeypatch.context() as patch:
        if stage == "hit":
            patch.setattr(OffbeatCache, "get", changed)
        else:
            patch.setattr(offbeat_dsp, "classify", changed)
        _run(psy_track)
    assert offbeat.selection([psy_track], "strict") == []
    with OffbeatCache() as cache:
        assert cache.get(before) is None
        assert cache.get(cache.key(psy_track)) is None


@pytest.mark.parametrize("stage", ["open", "get", "put"])
def test_unavailable_cache_reports_failure_but_does_not_disable_dsp(psy_track, monkeypatch, stage):
    from hpg_core import offbeat_dsp

    def unavailable(*args):
        raise sqlite3.OperationalError("simulated lock")

    if stage == "open":
        OffbeatCache().path.write_bytes(b"not a database")
    else:
        monkeypatch.setattr(OffbeatCache, stage, unavailable)
    monkeypatch.setattr(offbeat_dsp, "classify", lambda *args: OFFBEAT)
    messages = []
    report = _run(psy_track, status=messages.append)
    assert "nicht verfügbar" in report
    assert messages and psy_track._offbeat_result == OFFBEAT
    if stage == "open":
        assert OffbeatCache().path.read_bytes() == b"not a database"


def test_worker_does_not_publish_or_store_after_cancellation(psy_track, monkeypatch):
    from hpg_core import offbeat_dsp

    stop = False

    def interrupt(track, cancelled):
        nonlocal stop
        stop = True
        return OFFBEAT

    monkeypatch.setattr(offbeat_dsp, "classify", interrupt)
    with pytest.raises(InterruptedError):
        _run(psy_track, cancelled=lambda: stop)
    assert psy_track._offbeat_result == ("unknown", ())
    with OffbeatCache() as cache:
        assert cache.get(cache.key(psy_track)) is None
