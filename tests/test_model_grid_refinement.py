"""Regression: kleine Tempofehler dürfen sich nicht über lange Lücken summieren."""
from types import SimpleNamespace

import numpy as np
import pytest

from hpg_core import analysis, model_grid
from hpg_core.downbeat import BeatgridValidation
from hpg_core.grid_evidence import pick_kick_rich_starts


def test_controls_are_disjoint_even_when_quantiles_block_a_solution():
    energy = np.ones(122)
    starts = (5., 53., 100.)
    controls = pick_kick_rich_starts(energy, exclude=starts)
    combined = sorted(starts + controls)
    assert len(combined) == 6
    assert min(np.diff(combined)) >= 16


@pytest.mark.parametrize("errors, accepted", [
    ((1., 5., 9.), True),
    ((1., 16., 1.), False),
    ((38., 39., 40.0004), False),
    ((1., None, 9.), False),
])
def test_only_small_linear_drift_can_be_refined(monkeypatch, errors, accepted):
    from hpg_core import downbeat

    rows = tuple(SimpleNamespace(offset_seconds=i * 100., duration_seconds=16.,
                                 signed_phase_error_ms=error)
                 for i, error in enumerate(errors))
    monkeypatch.setattr(downbeat, "validate_beatgrid_windows", lambda *a, **k:
                        BeatgridValidation("mismatch", 3, 40., window_diagnostics=rows))
    fitted = model_grid._fit_attack_times([None] * 3, 22050, .5, 0.)
    if accepted:
        assert fitted == pytest.approx((.50002, .00068))
    else:
        assert fitted is None


@pytest.mark.parametrize("fault", [None, "shift", "silence", "short", "rate", "different_bar"])
def test_refinement_requires_all_six_complete_measurements(monkeypatch, fault):
    from tests.test_grid_evidence import SR, _track

    signal = _track(seconds=160, silent=None)
    starts = pick_kick_rich_starts(np.ones(160))
    controls = pick_kick_rich_starts(np.ones(160), exclude=starts)
    monkeypatch.setattr("hpg_core.ai_models.native_evidence_energy.source_energy",
                        lambda *a: np.ones(160))
    monkeypatch.setattr(analysis, "_collect_beat_windows", lambda *a, **k: [])

    def fit(*args, attack_windows=None):
        if attack_windows is None:
            return model_grid.ModelGrid(120.02, .2, .8, 90)
        assert tuple(start for start, _ in attack_windows) == starts
        return model_grid.ModelGrid(120., .7 if fault == "different_bar" else .2, .8, 90)

    def read(path, *, sr, offset, duration):
        audio = signal[int(offset * sr):int((offset + duration) * sr)]
        if offset == controls[-1]:
            if fault == "shift":
                audio = np.roll(audio, int(.012 * sr))
            if fault == "silence":
                audio = np.zeros_like(audio)
            if fault == "short":
                audio = audio[:-1]
            if fault == "rate":
                sr += 1
        return audio, sr

    monkeypatch.setattr(model_grid, "fit_model_grid", fit)
    monkeypatch.setattr(analysis, "_load_analysis_audio", read)
    grid = analysis._build_model_grid("test.wav", 160., signal, SR)
    if fault:
        assert grid is None
    else:
        assert grid["anchor_result"][3].windows_checked == 6
        assert grid["anchor_result"][3].max_phase_error_ms <= 6.


@pytest.mark.parametrize("reason", ["fold_alignment", "incommensurate"])
def test_missing_anchor_is_not_a_measured_phase_error(monkeypatch, reason):
    def reject(*args, diagnostics, **kwargs):
        diagnostics.update(reason=reason)
        return 0., 0.

    monkeypatch.setattr(analysis, "_estimate_audio_downbeat", reject)
    monkeypatch.setattr(analysis, "_validate_track_beatgrid", lambda *a, **k:
                        BeatgridValidation("mismatch", 3, 55., "phasemismatch"))
    result = analysis._resolve_track_anchor("unused", 48., 120., np.ones(4800), 100, [], [])
    assert result[3].status == "unverifiable"
    assert result[3].reason == "missingreference"
    assert result[4]["reason"] == reason


def _missing(reason="insufficient_evidence"):
    decision = dict(method="dsp", reference=None, anchor_s=0., confidence=0.,
                    neural=dict(reason=reason, transient=False))
    return (0., 0., "audio", BeatgridValidation("unverifiable", 0, -1., "missingreference"),
            dict(reason="fold_alignment"), {}, decision, None)


@pytest.mark.parametrize("reason", ["bar_conflict", "insufficient_windows", "final_grid_rejected"])
def test_recovery_cannot_overrule_the_models(monkeypatch, reason):
    original = _missing(reason)
    monkeypatch.setattr(analysis, "_recover_audio_phase", lambda *a: pytest.fail("conflict"))
    assert analysis._settle_audio_downbeat(original, 120., None, 22050) is original


@pytest.mark.parametrize("fault", [None, "attack", "no_bar", "short", "variable"])
def test_missing_phase_needs_bass_attack_and_bar(monkeypatch, fault):
    from tests.test_grid_evidence import SR, _track

    signal = _track(seconds=160, silent=None)
    if fault == "short":
        signal = signal[:int(95 * SR)]
    if fault == "variable":
        signal[-32 * SR:] = np.roll(signal[-32 * SR:], int(.011 * SR))
    if fault == "attack":
        monkeypatch.setattr("hpg_core.ai_models.native_audio_phase.measure",
                            lambda *args: (None, 0.))
    monkeypatch.setattr(model_grid, "section_downbeat",
                        lambda *args: None if fault == "no_bar" else (2, .7))
    original = _missing()
    result = analysis._settle_audio_downbeat(original, 120., signal, SR)
    if fault:
        assert result is original
    else:
        assert result[0] == pytest.approx(1.2, abs=.006)
        assert result[1] == .7
        assert result[3].windows_checked == 6
        assert result[4]['retry_reason'] == 'fold_alignment'
        assert result[6]['anchor_s'] == result[0]
