"""Randfälle des 100-Hz-Modellrasters am Fensteranfang."""
import numpy as np
import pytest

from hpg_core.ai_models.native_beat_decoder import decode_beat_activations, validate_decoder


@pytest.mark.parametrize("start", [0, 1])
@pytest.mark.parametrize("spacing", [36, 50])
def test_four_observed_peaks_include_first_model_frame(start, spacing):
    activations = np.zeros((1600, 2), dtype=np.float32)
    frames = start + np.arange(4) * spacing
    activations[frames, [1, 0, 0, 0]] = 1.0

    result = decode_beat_activations(activations, duration_s=16.0)

    assert result["status"] == "ok"
    assert result["verified"] is False
    assert result["bpm"] == pytest.approx(6000 / spacing)
    observed = [beat for beat in result["beats"] if beat["observed"]]
    assert [beat["time_s"] for beat in observed] == pytest.approx(frames / 100)
    assert [beat["position"] for beat in observed] == [1, 2, 3, 4]
    validate_decoder(result, {"start_s": 0.0, "duration_s": 16.0})


def test_first_model_frame_does_not_count_twice():
    activations = np.zeros((1600, 2), dtype=np.float32)
    activations[[0, 50, 100], [1, 0, 0]] = 1.0

    result = decode_beat_activations(activations, duration_s=16.0)

    assert result["status"] == "unavailable"
    assert result["beats"] == []
