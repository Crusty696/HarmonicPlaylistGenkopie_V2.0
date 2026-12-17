"""Eine Cachezeile mit falschem Feldtyp darf ihre eigene Reparatur nicht blockieren."""
import json
import sqlite3

import pytest

from hpg_core import cache_validation, caching
from hpg_core.models import Track


def _record():
    return caching.track_to_dict(Track(filePath="a.wav", fileName="a.wav", duration=300.0, bpm=128.0, analysis_mode="librosa_full_or_tail"))


@pytest.mark.parametrize("name", ["native_beat_analysis", "measurement_diagnostics"])
def test_wrong_container_type_is_a_validation_error(name):
    record = _record()
    record[name] = []
    with pytest.raises(cache_validation.CacheValidationError):
        cache_validation.validate_track_dict(record)


def _native_candidate(record):
    """Zustand aus dem Befund: native Kandidatenzeile mit Liste statt Diagnose."""
    record["measurement_diagnostics"] = {"anchor": {"method": "native_rekordbox"}}
    record["bar_position_status"] = "native_candidate"
    record["native_beat_analysis"] = []
    return record


@pytest.fixture
def diagnostics_accepted(monkeypatch):
    monkeypatch.setattr(
        "hpg_core.measurement_contract.validate_measurement_diagnostics", lambda value: None)


def test_native_candidate_with_a_list_is_a_validation_error(diagnostics_accepted):
    with pytest.raises(cache_validation.CacheValidationError):
        cache_validation.validate_track_dict(_native_candidate(_record()))


def test_broken_row_is_replaced_by_the_new_analysis(tmp_path, monkeypatch, diagnostics_accepted):
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "cache.db"))
    monkeypatch.setattr(caching, "LOCK_FILE", str(tmp_path / "cache.lock"), raising=False)
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"x" * 64)
    track = Track(filePath=str(audio), fileName="a.wav", duration=300.0, bpm=128.0, analysis_mode="librosa_full_or_tail")
    key = caching.generate_cache_key(str(audio))
    assert caching.cache_track(key, track)

    database = tmp_path / "cache.db"
    with sqlite3.connect(database) as connection:
        data = json.loads(connection.execute("SELECT data FROM cache WHERE key=?", (key,)).fetchone()[0])
        _native_candidate(data)
        connection.execute("UPDATE cache SET data=? WHERE key=?", (json.dumps(data), key))
    connection.close()

    assert caching.cache_track(key, track)
    assert caching.get_cached_track(key, str(audio)) is not None
