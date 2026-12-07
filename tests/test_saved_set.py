import json

import pytest

from hpg_core.cache_validation import CacheValidationError
from hpg_core.caching import dict_to_track
from hpg_core.models import Track
from hpg_core.playlist import generate_playlist_result
from hpg_core.saved_set import load_result, save_result


def test_legacy_set_defaults_grid_fields_without_relaxing_cache(tmp_path):
    track = Track(filePath="C:/track.wav", fileName="track.wav", duration=300.0, bpm=126.0,
                  analysis_mode="librosa_full_or_tail")
    original = generate_playlist_result([track], "Harmonic Flow")
    path = tmp_path / "saved.hpgset"
    save_result(path, original)
    data = json.loads(path.read_text(encoding="utf8"))
    row = data["tracks"][0]
    assert row.pop("grid_phase_method") == "bass_fold"
    assert row.pop("grid_time_offset_ms") == 0.0
    path.write_text(json.dumps(data), encoding="utf8")

    loaded = load_result(path)
    assert loaded == original
    assert json.loads(path.read_text(encoding="utf8")) == data
    with pytest.raises(CacheValidationError, match="Pflichtfeld grid_phase_method fehlt"):
        dict_to_track(row)

    row["grid_phase_method"] = "bass_fold"
    path.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(CacheValidationError, match="Pflichtfeld grid_time_offset_ms fehlt"):
        load_result(path)
