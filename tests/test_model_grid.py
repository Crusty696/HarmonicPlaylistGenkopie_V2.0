"""Eigenes Trackraster aus Modellfenstern fuer Tracks ohne Rekordbox-Raster."""
import numpy as np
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
    grid = fit_model_grid(_windows(bpm), *_song(0.4, bpm=bpm))

    assert grid.bpm == pytest.approx(bpm, abs=0.001)
    assert grid.anchor_s == pytest.approx(0.4, abs=0.001)
    assert 0.0 <= grid.anchor_s < 4 * 60.0 / bpm
    assert 0.3 <= grid.confidence <= 0.99


@pytest.mark.parametrize("windows", [
    [],
    _windows()[:2],
    [_window(87.0, 140.0)] + [_window(t, 140.0, status="unavailable") for t in (252.0, 443.0)],
    [_window(87.0, 140.0), _window(252.0, 150.0), _window(443.0, 140.0)],
    _windows(jitter=0.030),
], ids=["leer", "zwei-fenster", "zwei-ohne-modell", "tempo-widerspruch", "unruhig"])
def test_contradicting_or_missing_evidence_gives_no_grid(windows):
    assert fit_model_grid(windows, *_song(0.4, seconds=120.0)) is None


def test_one_silent_window_does_not_discard_the_other_two():
    grid = fit_model_grid([_window(87.0, 140.0), _window(252.0, 140.0),
                           _window(443.0, 140.0, status="unavailable")], *_song(0.4))

    assert grid.anchor_s == pytest.approx(0.4, abs=0.001)


def _song(first_section, *, beats_per_section=32, bpm=140.0, seconds=300.0, sr=22050, fill=False):
    """Kick auf jedem Schlag, ab ``first_section`` wechselt je Abschnitt der Klang."""
    period, rng = 60.0 / bpm, np.random.default_rng(1)
    t = np.arange(int(seconds * sr)) / sr
    beat = (t - first_section) / period
    kick = np.sin(2 * np.pi * 55 * t) * np.exp(-12 * (beat % 1))
    section = np.floor(beat / beats_per_section).astype(int)
    audio = 0.4 * kick + 0.12 * (section % 2 == 0) * np.sin(2 * np.pi * 900 * t)
    if fill:  # lauter Schlag direkt vor jedem Wechsel
        audio += 0.3 * (np.floor(beat) % beats_per_section == beats_per_section - 1) * rng.normal(size=len(t))
    return audio.astype(np.float32) + 1e-4 * rng.normal(size=len(t)).astype(np.float32), sr


@pytest.mark.parametrize("beat", [0, 1, 2, 3])
@pytest.mark.parametrize("shift", [(0, 1, 2), (2, 2, 2)], ids=["uneinig", "einig-daneben"])
def test_section_changes_decide_the_downbeat_not_the_models(beat, shift):
    """Punkt 1: Uneinige Modelle sperrten Titel, einige lagen zwei Schlaege daneben."""
    period = 60.0 / 140.0
    windows = [_window(start, 140.0, shift_one=i) for i, start in zip(shift, (40.0, 130.0, 220.0))]
    audio, sr = _song(0.4 + beat * period)

    grid = fit_model_grid(windows, audio, sr)

    assert grid.bpm == pytest.approx(140.0, abs=0.001)
    assert grid.anchor_s == pytest.approx(0.4 + beat * period, abs=0.001)


@pytest.mark.parametrize("beat", [0, 1, 2, 3])
def test_a_loud_fill_before_every_change_gives_no_wrong_downbeat(beat):
    windows = [_window(start, 140.0, shift_one=i) for i, start in enumerate((40.0, 130.0, 220.0))]
    audio, sr = _song(0.4 + beat * 60.0 / 140.0, fill=True)

    assert fit_model_grid(windows, audio, sr) is None


def test_one_single_drop_does_not_prove_the_downbeat():
    windows = [_window(start, 140.0, shift_one=i) for i, start in enumerate((130.0, 180.0, 230.0))]
    audio, sr = _song(0.4, beats_per_section=10_000)
    drop = int((0.4 + 121 * 60.0 / 140.0) * sr)
    audio[:drop] *= 0.02

    assert fit_model_grid(windows, audio, sr) is None


def test_song_without_section_changes_stays_without_grid():
    windows = [_window(start, 140.0, shift_one=i) for i, start in enumerate((40.0, 130.0, 220.0))]
    audio, sr = _song(0.4, beats_per_section=7)

    assert fit_model_grid(windows, audio, sr) is None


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


def _estimated(method="dsp", status="verified"):
    from hpg_core.analysis import _unknown_bar_position_comparison
    from hpg_core.downbeat import BeatgridValidation

    decision = _decision(
        method=method, bar_position_comparison=_unknown_bar_position_comparison(),
        neural=dict(reason="adopted" if method == "neural_audio" else "no_candidates",
                    transient=False, windows=[], candidate_anchor_s=0.4))
    return (0.4, 0.9, "audio", BeatgridValidation(status, 3, 2.0),
            dict(reason="voteweak", stage="result"), {}, decision, (0.4, 0.8))


@pytest.mark.parametrize("method", ["dsp", "neural_audio"])
@pytest.mark.parametrize("beat", [0, 1, 2, 3])
def test_other_audio_grids_get_their_downbeat_from_the_section_changes_too(method, beat):
    from hpg_core.analysis import _settle_audio_downbeat

    period = 60.0 / 140.0
    anchor, confidence, _, _, diagnostic, _, decision, phrase = _settle_audio_downbeat(
        _estimated(method), 140.0, *_song(0.4 + beat * period))

    assert anchor == decision["anchor_s"] == pytest.approx(0.4 + beat * period, abs=0.001)
    assert confidence == decision["confidence"] >= 0.3
    assert phrase is None
    assert diagnostic["reason"] == "ok"  # der alte Grund gilt nach klarer Aussage nicht mehr
    _validate_anchor(decision, schema_version=8)


def test_unclear_sections_keep_the_estimated_downbeat():
    from hpg_core.analysis import _settle_audio_downbeat

    estimated = _estimated("neural_audio")
    assert _settle_audio_downbeat(estimated, 140.0, *_song(0.4, beats_per_section=7)) is estimated


def test_unclear_sections_fall_back_to_agreeing_models():
    windows = [_window(start, 140.0) for start in (40.0, 130.0, 220.0)]
    grid = fit_model_grid(windows, *_song(0.4, beats_per_section=7))

    assert grid is not None and grid.confidence >= .75
    assert grid.anchor_s == pytest.approx(0.4, abs=.002)


def test_rejected_and_model_grids_are_left_alone():
    from hpg_core.analysis import _settle_audio_downbeat

    for result in (_estimated(status="mismatch"), _estimated("model_grid")):
        assert _settle_audio_downbeat(result, 140.0, None, 22050) is result
