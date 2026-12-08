"""Eigener Beatraster-Decoder und Versionsunabhaengigkeit von Rekordbox."""
import numpy as np
import pytest

from hpg_core.ai_models import beat_grid_decoder as grid
from hpg_core.ai_models import cue_service as cs
from hpg_core.ai_models import native_beat_decoder as bd


def _activations(bpm, *, seconds=16.0, first=0.23, first_position=1, noise=0.0, seed=0):
    rng = np.random.default_rng(seed)
    values = np.full((int(seconds * 100), 2), 0.001, np.float32)
    values += (rng.random(values.shape) * noise).astype(np.float32)
    truth = []
    stamp, index = first, 0
    while stamp < seconds - 0.03:
        position = (first_position - 1 + index) % 4 + 1
        center = stamp * 100.0
        for frame in range(int(center) - 2, int(center) + 4):
            if 0 <= frame < len(values):
                height = 0.9 * float(np.exp(-0.5 * (frame - center) ** 2))
                column = 1 if position == 1 else 0
                values[frame, column] = max(values[frame, column], height)
        truth.append((stamp, position))
        index += 1
        stamp = first + index * 60.0 / bpm
    return values, truth


@pytest.mark.parametrize("bpm", [70.0, 97.0, 126.0, 138.0, 140.0, 145.0, 174.0])
def test_tempo_beats_and_bar_position_follow_the_activations(bpm):
    values, truth = _activations(bpm, first_position=3, noise=0.02)

    result = grid.decode(values)

    assert result["bpm"] == pytest.approx(bpm, abs=0.1)
    beats = [(row["pos"] / 44100.0, row["numBar"]) for row in result["grid"]]
    for stamp, position in truth:
        nearest = min(beats, key=lambda beat: abs(beat[0] - stamp))
        assert abs(nearest[0] - stamp) <= 0.006
        assert nearest[1] == position


@pytest.mark.parametrize("values", [
    np.zeros((1600, 2), np.float32),
    np.full((1600, 2), 0.01, np.float32),
    np.zeros((10, 2), np.float32),
])
def test_no_pulse_means_no_grid(values):
    assert grid.decode(values) == {"bpm": 0.0, "grid": []}


def test_random_activations_yield_no_grid():
    values = (np.random.default_rng(3).random((1600, 2)) * 0.45).astype(np.float32)

    assert grid.decode(values)["grid"] == []


def test_decoder_result_passes_the_pipeline_contract():
    values, _ = _activations(140.0)

    result = bd.decode_beat_activations(values, duration_s=16.0)

    assert result["status"] == "ok"
    assert result["bpm"] == pytest.approx(140.0, abs=0.1)
    bd.validate_decoder(result, {"start_s": 0.0, "duration_s": 16.0})
    assert result["algorithm_version"].startswith("hpg-beat-grid-")


def test_models_run_without_a_pinned_rekordbox_program(monkeypatch, tmp_path):
    from hpg_core.ai_models import beat_predictor as bp, rekordbox_runtime

    def infer(audio, sample_rate, *, model_directory, model_id):
        values, _ = _activations(140.0, seconds=len(audio) / sample_rate)
        return dict(activations=values, metadata=dict(model_hashes=bp.MODEL_HASHES[model_id]))

    monkeypatch.setattr(bp, "infer_beat_activations", infer)
    monkeypatch.setattr(rekordbox_runtime, "pinned_native_exe_available", lambda *_: False)
    for name in ("model7", "model8"):
        (tmp_path / name).mkdir()
    payload = cs.encode_beat_audio(np.zeros(44100 * 16, np.float32), 44100,
                                   window_start_s=0.0, track_duration_s=32.0)
    header, audio = cs.decode_beat_audio(payload)
    header["config"] = dict(cs.model_config(), beat_model7_path=str(tmp_path / "model7"),
                            beat_model8_path=str(tmp_path / "model8"))

    window = cs._load(cs.handle_models(cs._pack(header, audio.tobytes())))

    assert [item["status"] for item in window["results"]] == ["ok", "ok"]


def test_cache_identity_survives_a_rekordbox_update(tmp_path):
    def installed(version):
        root = tmp_path / f"rekordbox {version}" / "models"
        config = {"samplecnn_path": str(root / "samplecnn.onnx"),
                  "cue_model_path": str(root / "cue.onnx"),
                  "beat_model7_path": str(root / "model7"),
                  "beat_model8_path": str(root / "model8")}
        root.mkdir(parents=True)
        (root / "samplecnn.onnx").write_bytes(b"same model")
        (root / "cue.onnx").write_bytes(b"same cue model")
        return config

    assert cs.core_fingerprint(installed("7.3.0")) == cs.core_fingerprint(installed("7.4.1"))


def test_cache_identity_changes_when_the_model_files_change(tmp_path):
    model = tmp_path / "samplecnn.onnx"
    model.write_bytes(b"first")
    first = cs.core_fingerprint({"samplecnn_path": str(model)})
    model.write_bytes(b"second")

    assert cs.core_fingerprint({"samplecnn_path": str(model)}) != first
