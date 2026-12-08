"""Eigenes Trackraster aus Modellfenstern fuer Tracks ohne Rekordbox-Raster."""
import pytest

from hpg_core.cache_validation import CacheValidationError, validate_grid_choice
from hpg_core.measurement_contract import _validate_anchor
from hpg_core.model_grid import fit_model_grid


def _window(start, bpm, *, anchor=0.4, shift_one=0, status="ok", jitter=0.0):
    period = 60.0 / bpm
    number = int((start - anchor) / period) + 1
    beats = []
    while anchor + number * period < start + 16.0:
        wobble = jitter if number % 2 else -jitter
        beats.append({"time_s": anchor + number * period + wobble,
                      "position": (number - shift_one) % 4 + 1, "observed": True})
        number += 1
    decoder = {"status": "ok", "ambiguous": False, "bpm": bpm, "beats": beats}
    results = [{"model_id": name, "status": status, "decoder": decoder if status == "ok" else None}
               for name in ("model7", "model8")]
    return {"start_s": start, "duration_s": 16.0, "status": "evaluated", "results": results}


def _windows(bpm=140.0, **kwargs):
    return [_window(start, bpm, **kwargs) for start in (87.0, 252.0, 443.0)]


@pytest.mark.parametrize("bpm", [126.0, 138.0, 140.0, 174.0])
def test_one_tempo_and_downbeat_for_the_whole_track(bpm):
    grid = fit_model_grid(_windows(bpm))

    assert grid.bpm == pytest.approx(bpm, abs=0.001)
    assert grid.anchor_s == pytest.approx(0.4, abs=0.001)
    assert 0.0 <= grid.anchor_s < 4 * 60.0 / bpm
    assert grid.confidence == pytest.approx(0.99)


@pytest.mark.parametrize("windows", [
    [],
    _windows()[:2],
    [_window(87.0, 140.0), _window(252.0, 140.0), _window(443.0, 140.0, status="unavailable")],
    [_window(87.0, 140.0), _window(252.0, 150.0), _window(443.0, 140.0)],
    [_window(87.0, 140.0), _window(252.0, 140.0, shift_one=1), _window(443.0, 140.0, shift_one=2)],
    _windows(jitter=0.030),
], ids=["leer", "zwei-fenster", "modell-fehlt", "tempo-widerspruch", "takt-widerspruch", "unruhig"])
def test_contradicting_or_missing_evidence_gives_no_grid(windows):
    assert fit_model_grid(windows) is None


def _decision(**changes):
    value = dict(
        source="audio", method="model_grid", anchor_s=0.4, confidence=0.9, reference=None,
        bar_position_comparison={"status": "unknown", "reason": "reference_not_verified",
                                 "rotation_beats": None, "windows": [],
                                 "audio_confirmation": {"status": "unknown", "reason": "not_attempted",
                                                        "expected_anchor_s": None,
                                                        "final_grid_status": "unknown", "windows": []}},
        neural=dict(reason="model_grid_adopted", transient=False, windows=[], candidate_anchor_s=0.4),
    )
    value.update(changes)
    return value


def test_stored_decision_names_the_model_grid():
    from hpg_core.analysis import _unknown_bar_position_comparison

    _validate_anchor(_decision(bar_position_comparison=_unknown_bar_position_comparison()),
                     schema_version=8)
    with pytest.raises(ValueError):
        _validate_anchor(_decision(bar_position_comparison=_unknown_bar_position_comparison(),
                                   confidence=0.1), schema_version=8)


def _stored(method, anchor_method="model_grid", status="verified", source="audio"):
    return {"beatgrid_source": source, "beatgrid_status": status, "grid_phase_method": method,
            "grid_time_offset_ms": 0.0,
            "measurement_diagnostics": {"anchor": {"method": anchor_method}}}


def test_cache_keeps_the_attack_measurement_of_a_model_grid():
    validate_grid_choice(_stored("native_attack_v1"))
    for broken in (_stored("native_attack_v1", anchor_method="dsp"),
                   _stored("native_attack_v1", status="mismatch")):
        with pytest.raises(CacheValidationError):
            validate_grid_choice(broken)


def test_renderer_measures_a_model_grid_with_the_method_that_passed_it():
    from hpg_core.models import Track
    from hpg_core.transition_spec import TransitionClipSpec
    from types import SimpleNamespace

    def track(name):
        return Track(filePath=f"C:/{name}.wav", fileName=f"{name}.wav", bpm=140.0,
                     duration=400.0, first_downbeat=0.4, downbeat_confidence=0.9,
                     beatgrid_source="audio", beatgrid_status="verified",
                     grid_phase_method="native_attack_v1")

    plan = SimpleNamespace(mix_out_a=300.0, mix_in_b=30.0, overlap=27.0, transition_type="pro_eq_swap",
                           target_sr=44100, tempo_ratio=1.0, bass_swap_fraction=None)
    spec = TransitionClipSpec.from_plan(plan, track("a"), track("b"))

    assert (spec.phase_method_a, spec.phase_method_b) == ("native_attack_v1", "native_attack_v1")
