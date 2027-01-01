"""Extra audio evidence must fail closed without changing the stored beatgrid."""
import json
from copy import deepcopy

import numpy as np
import pytest

from hpg_core import analysis, audio_origin as origin, caching, model_grid
from hpg_core.models import Track
from tests.test_neural_anchor_integration import windows


def signal(shift=0):
    bars = np.arange(160)
    blocks = (bars + (bars >= 80) * shift) // 8
    return np.r_[np.zeros(200), np.repeat(1. + blocks % 2, 2000)]


def test_phrase_requires_matching_independent_halves():
    result = origin._phrase(signal(), 1000, 120., .2)
    assert origin._valid_phrase(result, 160)
    assert result["bars"] == [i for i in range(8, 160, 8) if i != 80]
    assert origin._phrase(signal(1), 1000, 120., .2) is None
    assert origin._phrase(np.ones(320200), 1000, 120., .2) is None
    result["halves"][0]["margin"] = .079
    assert not origin._valid_phrase(result, 160)


@pytest.fixture
def sample(monkeypatch, tmp_path):
    path = tmp_path / "test.wav"
    path.write_bytes(b"source")
    track = Track(filePath=str(path), fileName=path.name, duration=320.2, bpm=120.,
                  first_downbeat=.2, beatgrid_status="verified", beatgrid_windows_checked=3,
                  beatgrid_max_phase_error_ms=1., downbeat_confidence=.8, beatgrid_source="audio",
                  bar_position_status="audio_estimate", analysis_mode="librosa_full_or_tail")
    track._pcm_identity = "c" * 64
    track.neural_analysis = dict(version=2, fingerprint="d" * 64, windows=[], beat_windows=windows())
    track.measurement_diagnostics = dict(
        anchor=dict(method="model_grid", reference=None, anchor_s=.2, neural=dict(transient=False)),
        grid=dict(status="verified", window_diagnostics=[dict(offset_seconds=x) for x in (0, 16, 32)]))
    controls = windows()
    for w in controls:
        w["start_s"] += 48.
        w["_audio"] = np.ones(44100 * 16, dtype=np.float32)
        for model in w["results"]:
            for b in model["decoder"]["beats"]:
                b["time_s"] += 48.
            model["decoder"]["first_downbeat"] += 48.
    monkeypatch.setattr(model_grid, "section_downbeat", lambda *a: (0, .9))
    monkeypatch.setattr(origin, "second_energy", lambda *a: [])
    monkeypatch.setattr(origin, "pick_kick_rich_starts", lambda *a, **kw: (48., 64., 80.))
    monkeypatch.setattr(analysis, "_collect_beat_windows", lambda *a, **kw: controls)
    monkeypatch.setattr(analysis, "estimate_first_downbeat", lambda *a, **kw: (.204, .7))
    monkeypatch.setattr(analysis, "validate_beatgrid_windows",
                        lambda *a, **kw: analysis.BeatgridValidation("verified", 3, 4.))
    return track, controls


def test_audio_evidence_local_to_the_render_and_cache(sample, monkeypatch):
    t, _ = sample
    assert origin.attach(t, signal(), 1000) == "audio_span"
    witness = json.loads(json.dumps(t._audio_origin))
    assert origin.verified_origin(t, witness)
    assert "_audio_origin" not in caching.track_to_dict(t)
    renderer = dict(nominal_source_range_s=[16.2, 32.2], nominal_cue_s=16.2,
                    applied_stretch_rate=1., source_before=witness["data"]["source"])
    status = origin.local_status(t, renderer, 16.2, 32.2)
    assert status["phrase_period_confirmed"] and status["phrase_origin_confirmed"]
    assert status["bar_origin_status"] == "audio_verified"
    assert not t.reference_bar_position_verified
    for change in (dict(applied_stretch_rate=1.01), dict(source_before=None),
                   dict(nominal_source_range_s=[16.21, 32.2])):
        assert not origin.local_status(t, {**renderer, **change}, 16.2, 32.2)
    renderer.update(nominal_source_range_s=[16.2, 34.2])
    assert "phrase_period_confirmed" not in origin.local_status(t, renderer, 16.2, 34.2)
    # Test sidecar restoration independently of the intentionally minimal core fixture.
    core = caching.track_to_dict(t)
    monkeypatch.setattr(caching, "validate_track_dict", lambda d: deepcopy(core))
    raw = dict(core, _pcm_identity=t._pcm_identity, _audio_origin=witness)
    assert caching.dict_to_track(raw)._audio_origin == witness
    assert not hasattr(caching.dict_to_track(raw, check_feature_producer=False), "_audio_origin")
    witness["data"]["windows"][0]["confidence"] = .1
    assert not hasattr(caching.dict_to_track(raw), "_audio_origin")
    witness["digest"] = origin._digest(t, witness["data"])
    assert not origin.verified_origin(t, witness)
    t._pcm_identity = "a" * 64
    assert not origin.local_status(t, renderer, 16.2, 34.2)
    t._pcm_identity = None
    assert origin.attach(t, signal(), 1000) == "not_applicable"
    assert not hasattr(t, "_audio_origin")


@pytest.mark.parametrize("fault", ["rotation", "overlap", "phase", "missing", "reference", "attack"])
def test_conflicts_cannot_confirm_a_bar(sample, monkeypatch, fault):
    t, controls = sample
    if fault == "rotation":
        controls[0]["results"][1]["decoder"]["beats"][0]["position"] = 2
    elif fault == "overlap":
        monkeypatch.setattr(origin, "pick_kick_rich_starts", lambda *a, **k: (32., 48., 64.))
    elif fault == "phase":
        monkeypatch.setattr(analysis, "estimate_first_downbeat", lambda *a, **k: (.20601, .91))
    elif fault == "missing":
        t._pcm_identity = None
    elif fault == "reference":
        t.beatgrid_source = "rekordbox"
    else:
        def validate(*a, **kw):
            error = 6.1 if kw.get("phase_method") == "native_attack_v1" else 1.
            return analysis.BeatgridValidation("verified", 3, error)
        monkeypatch.setattr(analysis, "validate_beatgrid_windows", validate)
    assert origin.attach(t, signal(), 1000) not in ("unavailable", "audio_bar", "audio_span")
    assert origin.verified_origin(t, getattr(t, "_audio_origin", None)) is None
    if fault not in {"missing", "reference"}:
        assert "8 Takten" in origin.summary(t)
    assert t.first_downbeat == .2
