"""Durchgängige Prüfung vom synthetischen Kick/Bass bis zur Titelentscheidung."""
from __future__ import annotations

import numpy as np
import pytest
import soundfile as sf

from hpg_core import offbeat_dsp as dsp
from hpg_core.models import Track


def _track(path):
    track = Track(filePath=str(path), fileName=path.name)
    track.bpm = 144
    track.duration = 50
    track.first_downbeat = .1
    track.downbeat_confidence = .3
    track.beatgrid_source = "audio"
    track.bar_position_status = "audio_estimate"
    track.beatgrid_status = "verified"
    track.beatgrid_max_phase_error_ms = 6
    track.beatgrid_windows_checked = 3
    track.measurement_diagnostics = {"grid": {"window_diagnostics": [
        {"duration_seconds": 16, "phase_error_ms": 6, "reason": "measured", "offset_seconds": start}
        for start in (0, 50 / 3, 100 / 3)
    ]}}
    return track


def _audio(mask):
    rate = 12000
    beat = 60 / 144
    phase = .1
    t = (np.arange(16 * rate) / rate - phase) % beat
    y = .65 * np.sin(2 * np.pi * (54 * t + 1.5 * (1 - np.exp(-t / .01)))) * np.exp(-t / .061)
    y += .4 * np.sin(2 * np.pi * 1100 * t) * np.exp(-t / .004)
    for bit, slot in [(4, 1), (2, 2), (1, 3)]:
        if bit & mask:
            v = np.maximum(t - slot * beat / 4, 0)
            y += .42 * (np.sin(2 * np.pi * 55 * v) + .25 * np.sin(2 * np.pi * 110 * v)) * (
                1 - np.exp(-v / .003)) * np.exp(-v / .21) * np.clip((.09 - v) / .015, 0, 1)
    return y.astype("f")


def _write(path, masks):
    # Ein Fenster mit Pause umfasst exakt 40 Schläge bei 144 BPM.
    samples = np.concatenate([np.pad(_audio(mask), (0, 8000)) for mask in masks])
    sf.write(path, samples, 12000, subtype="FLOAT")


@pytest.mark.parametrize("masks,expected", [
    ((2, 2, 2), "offbeat"),
    ((2, 7, 2), "mixed"),
    ((3, 2, 5), "mixed"),
    ((7, 7, 7), "other"),
    ((0, 2, 2), "unknown"),
    ((7, 0, 2), "unknown"),
    ((0, 0, 0), "unknown"),
])
def test_verified_patterns_end_to_end(tmp_path, masks, expected):
    path = tmp_path / "test.wav"
    _write(path, masks)
    track = _track(path)
    before = path.stat()
    assert dsp.classify(track) == (expected, tuple(format(m, "03b") for m in masks))
    assert path.stat().st_mtime_ns == before.st_mtime_ns
    assert track.first_downbeat == .1


@pytest.mark.parametrize("field,value", [
    ("beatgrid_status", "mismatch"), ("beatgrid_status", "unverifiable"),
    ("beatgrid_windows_checked", 2), ("downbeat_confidence", .29999),
    ("beatgrid_max_phase_error_ms", 6.0001), ("beatgrid_max_phase_error_ms", float("nan")),
    ("duration", 40), ("first_downbeat", -1), ("bpm", 100), ("bpm", 160),
    ("bpm", True), ("bpm", float("inf")), ("measurement_diagnostics", None),
])
def test_ineligible_cannot_reach_audio(tmp_path, field, value):
    track = _track(tmp_path / "absent.wav")
    setattr(track, field, value)
    assert not dsp.window_starts(track)
    assert dsp.classify(track) == ("unknown", ())


@pytest.mark.parametrize("field,value", [
    ("duration_seconds", 15.99), ("reason", "not_measured"),
    ("phase_error_ms", 6.01), ("phase_error_ms", False),
    ("offset_seconds", 0), ("offset_seconds", 15.999),
])
def test_excludes_short_overlapping_or_unconfirmed_windows(tmp_path, field, value):
    track = _track(tmp_path / "test.wav")
    track.measurement_diagnostics["grid"]["window_diagnostics"][1][field] = value
    assert not dsp.window_starts(track)


def test_three_spaced_windows_across_track(tmp_path):
    track = _track(tmp_path / "test.wav")
    track.duration = 144
    windows = track.measurement_diagnostics["grid"]["window_diagnostics"]
    template = windows[0]
    windows[:] = [{**template, "offset_seconds": s} for s in (118, 117, 58, 76, 0, 15, 20)]
    assert dsp.window_starts(track) == (0, 58, 117)


def test_phase_rejection_includes_last_four_beats(monkeypatch):
    lengths = []

    def measure(audio, rate, beat, expected, *, minimum_beats):
        lengths.append((len(audio), minimum_beats))
        return (expected + (.0061 if minimum_beats == 4 and audio[-1] == 1 else 0)) % beat, 1.

    monkeypatch.setattr(dsp.native_audio_phase, "measure", measure)
    samples = np.zeros(16 * 12000)
    samples[-1] = 1.
    assert not dsp._confirmed(samples, 12000, 60 / 144, 0, lambda: False)
    assert lengths[0] == (len(samples), 8)
    assert lengths[-1] == (20000, 4)


def test_cancelled_missing_silent_and_partial_fail_closed(tmp_path):
    path = tmp_path / "test.wav"
    track = _track(path)
    assert dsp.classify(track) == ("unknown", ())
    _write(path, [2, 2])
    assert dsp.classify(track) == ("unknown", ())
    _write(path, [2, 2, 2])
    assert dsp.classify(track, cancelled=lambda: True) == ("unknown", ())
    sf.write(path, np.zeros(12000 * 50), 12000)
    assert dsp.classify(track) == ("unknown", ())


@pytest.mark.parametrize("patterns", [
    (), ("010",), ("010", "010"), ("010", "010", "000"), ("010", "100", "010"),
    ("110", "010", "011"), ("111", "011", "001"), ("010", "xxx", "010"),
])
def test_insufficient_patterns_are_unknown(patterns):
    assert dsp.classify_patterns(patterns) == "unknown"
