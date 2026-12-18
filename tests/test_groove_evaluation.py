"""Gegenproben für die lokale Bewertung des gerenderten Übergangs."""
from types import SimpleNamespace

import numpy as np
import pytest

from hpg_core.groove_evaluation import choose_swap, evaluate_mix


SR = 8000


def _audio():
    # 120 BPM, vier Takte Blende zwischen je zwei Takten Vor- und Nachlauf.
    t = np.arange(16 * SR) / SR
    pulse = 0.1 + 0.7 * np.exp(-18 * (t % 0.5))
    signal = pulse * (np.sin(2 * np.pi * 60 * t) + 0.12 * np.sin(2 * np.pi * 1800 * t))
    return np.column_stack((signal, -signal)).astype(np.float32)


def _evaluate(audio):
    return evaluate_mix(audio, SR, 120, 4, 8, 0.5)


@pytest.mark.parametrize("moment,key", [(4, "entry"), (8, "handover"), (12, "exit")])
def test_each_boundary_detects_level_step_and_ignores_master_gain(moment, key):
    audio = _audio()
    clean = _evaluate(audio)
    audio[moment * SR:] *= .25
    changed = _evaluate(audio)
    assert changed[key] < clean[key] - .5
    assert _evaluate(audio * .3)[key] == pytest.approx(changed[key], abs=1e-4)
    for other in {"entry", "handover", "exit"} - {key}:
        assert changed[other] == pytest.approx(clean[other], abs=.03)


def test_groove_detects_shift_despite_equal_energy():
    audio = _audio()
    reference = _evaluate(audio)
    audio[8 * SR:] = np.roll(audio[8 * SR:], SR // 4, axis=0)
    shifted = _evaluate(audio)
    assert shifted["rhythm"] < reference["rhythm"] - 0.4
    assert shifted["quality"] < reference["quality"]
    assert _evaluate(audio * 0.2)["quality"] == pytest.approx(shifted["quality"], abs=1e-4)


def test_post_fade_drop_and_internal_gap_are_distinct():
    audio = _audio()
    reference = _evaluate(audio)
    audio[12 * SR:] *= 0.1
    drop = _evaluate(audio)
    assert drop["post_drop_db"] > 18
    assert drop["quality"] < reference["quality"] - 0.2
    audio = _audio()
    audio[6 * SR:7 * SR] = 0
    gap = _evaluate(audio)
    assert gap["energy"] < reference["energy"]
    assert gap["post_drop_db"] < 0.1


def test_timbre_and_weak_pulses():
    audio = _audio()
    reference = _evaluate(audio)
    audio[8 * SR:] += (0.25 * np.sin(2 * np.pi * 3000 * np.arange(8 * SR) / SR))[:, None]
    assert _evaluate(audio)["timbre"] < reference["timbre"]
    flat = np.sin(2 * np.pi * 60 * np.arange(16 * SR) / SR)[:, None]
    assert _evaluate(flat)["pulse"] < reference["pulse"]


@pytest.mark.parametrize("offset", [0, 8, 34, 38])
def test_continuity_measures_local_pulse_even_outside_swap(offset):
    # 16 Takte Blende, abseits der vier Takte rund um den Wechsel verschwindet
    # eine Sekunde Basspuls. Die Breitbandenergie bleibt dabei konstant.
    audio = np.tile(_audio(), (3, 1))[:40 * SR]
    reference = evaluate_mix(audio, SR, 120, 4, 32, 0.5)
    part = audio[offset * SR:(offset + 1) * SR]
    t = np.arange(SR) / SR
    # Gleiche Leistung in jeder Sechzehntel, der Impuls liegt jetzt
    # ausschließlich in den Höhen. Ein 64-Hz-Dauerton bleibt im Bass.
    target = np.mean(part.reshape(8, -1) ** 2, axis=1)
    high = np.repeat(np.sqrt(2 * target - 0.06**2), SR // 8)
    part[:] = (0.06 * np.sin(2 * np.pi * 64 * t)
               + high * np.sin(2 * np.pi * 1800 * t))[:, None]
    damaged = evaluate_mix(audio, SR, 120, 4, 32, 0.5)
    assert damaged["rhythm"] == pytest.approx(reference["rhythm"], abs=1e-4)
    assert damaged["energy"] == pytest.approx(reference["energy"], abs=1e-4)
    assert 0 <= damaged["continuity"] < reference["continuity"] - 0.4
    assert damaged["quality"] < reference["quality"] - 0.1


def test_repeated_steady_pattern_has_no_duration_penalty():
    short = _evaluate(_audio())
    long = evaluate_mix(np.tile(_audio(), (3, 1)), SR, 120, 4, 32, 0.5)
    assert 0 < long["continuity"] <= 1
    assert long["continuity"] == pytest.approx(short["continuity"], abs=1e-4)
    assert long["quality"] == pytest.approx(short["quality"], abs=1e-4)


@pytest.mark.parametrize("kind", ["quiet", "short", "nan", "late"])
def test_invalid_audio_never_scores_as_clean(kind):
    audio = _audio()
    if kind == "quiet":
        audio *= 1e-9
    if kind == "short":
        audio = audio[:12 * SR]
    if kind == "nan":
        audio[7 * SR, 0] = np.nan
    with pytest.raises(ValueError):
        evaluate_mix(audio, SR, 120, 4, 8, 0.99 if kind == "late" else 0.5)


def test_swap_maps_b_grid_into_output_seconds_and_uses_a_too():
    a = SimpleNamespace(bpm=120, sections=[{"start_time": 40.0}])
    b = SimpleNamespace(bpm=125, verified_pssi_phrase_grid=True,
                        phrase_grid=[12 + 10 * 2 * 120 / 125, 12 + 6 * 2 * 120 / 125])
    pc = SimpleNamespace(t_in=12, t_out=20, bpm_relation="direct", blend_bars=16,
                         overlap_sec=32)
    assert choose_swap(a, b, pc) == 10 / 16
    a.sections = [{"start_time": 32.0}]
    assert choose_swap(a, b, pc) == 6 / 16
    a.sections = []
    b.phrase_grid = [12 + 10 * 2 * 120 / 125]
    assert choose_swap(a, b, pc) == 10 / 16
    b.verified_pssi_phrase_grid = False
    assert choose_swap(a, b, pc) != 10 / 16


def test_swap_never_exceeds_actual_overlap():
    a = SimpleNamespace(bpm=120, sections=[{"start_time": 44}])
    pc = SimpleNamespace(t_in=0, t_out=20, bpm_relation="direct", blend_bars=16,
                         overlap_sec=16)
    fraction = choose_swap(a, a, pc)
    assert 0 < fraction < 1 and fraction != 0.5
    assert (fraction * pc.overlap_sec / 2).is_integer()
