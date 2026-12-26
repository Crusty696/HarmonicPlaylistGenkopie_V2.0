"""Lokaler MFCC-Kontrast mit echter Librosa-Rekurrenz und ohne Bass/Perkussion."""
from types import SimpleNamespace

import numpy as np
import pytest

from hpg_core import structure_analyzer as sa


@pytest.fixture
def measure(monkeypatch):
    monkeypatch.setattr(sa, "_compute_bass_percussion_novelty", lambda *a, **kw: None)

    def curve(features):
        cache = SimpleNamespace(get_mfcc=lambda **kw: features)
        novelty, times = sa._compute_novelty_curve(
            np.empty(0), 22050, hop_length=1024, feature_cache=cache)
        assert np.isfinite(novelty).all() and np.all(novelty >= 0)
        return novelty, times

    return curve


def test_constant_mfcc_has_no_boundary(measure):
    novelty, times = measure(np.ones((13, 300)))
    assert not np.any(novelty)
    assert sa._pick_boundaries(novelty, times, times[-1]) == [0.0]


@pytest.mark.parametrize(("frames", "step"), [(300, 1), (3200, 2)])
def test_mfcc_step_stands_out_from_linear_drift(measure, frames, step):
    features = np.zeros((13, frames))
    features[1] = np.arange(frames) / 1000
    drift, times = measure(features)
    features[2, frames // 2:] = 10.
    jump, jump_times = measure(features)
    np.testing.assert_array_equal(jump_times, times)
    np.testing.assert_allclose(times, np.arange(0, frames, step) * 1024 / 22050)

    center = frames // (2 * step)
    # Der lokale Selbstvergleich kann bei gleichmäßiger Drift einen Sockel haben.
    # Entscheidend ist der zusätzliche Ausschlag am tatsächlichen Sprung.
    assert jump[center] > drift.max() + 0.01
    assert abs(int(jump.argmax()) - center) <= 3
    assert jump[center] > np.max(jump[center // 2:center - 30]) + 0.01
