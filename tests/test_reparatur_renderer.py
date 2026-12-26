"""Schutzregeln des Renderers, geprüft am echten Renderweg mit künstlichen Kicks."""
from dataclasses import replace

import numpy as np
import pytest
import soundfile as sf

from hpg_core import hearing_playback, transition_renderer as renderer

SR = 8000


@pytest.fixture
def spec(tmp_path):
    mono = np.zeros(SR * 20, dtype=np.float32)
    t = np.arange(int(.12 * SR), dtype=np.float32) / SR
    burst = np.sin(2 * np.pi * 60. * t) * np.exp(-28. * t)
    for start in range(0, len(mono), SR // 2):
        mono[start:start + len(burst)] += burst
    paths = [str(tmp_path / name) for name in ("a.wav", "b.wav")]
    for path in paths:
        sf.write(path, np.column_stack((mono, mono)), SR, subtype="PCM_16")
    return renderer.TransitionClipSpec(
        *paths, 8., 8., 6., target_sr=SR, pre_roll_sec=1., post_roll_sec=1., bpm_a=120., bpm_b=120.,
        first_downbeat_a=0., first_downbeat_b=0., downbeat_reliable_a=True, downbeat_reliable_b=True,
        bar_phase_reliable_a=True, bar_phase_reliable_b=True,
        beatgrid_status_a="verified", beatgrid_status_b="verified", strict_beat_sync=True)


def _keys(monkeypatch, *keys, status="measured"):
    turn = iter(keys * 50)
    monkeypatch.setattr(renderer, "_measure_local_key", lambda *_: dict(
        key=next(turn), confidence=.95, signal_status=status))


def test_key_conflict_rejects_a_blend_but_not_a_hard_cut(spec, monkeypatch, tmp_path):
    out = str(tmp_path / "clip.wav")
    _keys(monkeypatch, "1A", "7A")
    with pytest.raises(renderer.TransitionHarmonyError, match="Lokaler Konflikt"):
        renderer.render_transition_clip(replace(spec, transition_type="pro_eq_swap"), out)
    for cut in ("cold_cut", "halftime_switch"):
        renderer.render_transition_clip(replace(spec, transition_type=cut), out)
    _keys(monkeypatch, "1A", "1A")
    renderer.render_transition_clip(replace(spec, transition_type="pro_eq_swap"), out)


@pytest.mark.parametrize("kind", ["cold_cut", "halftime_switch", "pro_eq_swap"])
def test_a_hard_cut_gets_a_complete_proof_without_harmony(spec, monkeypatch, tmp_path, kind):
    # Sonst liess sich in Sets mit hartem Schnitt kein Titel mehr austauschen.
    _keys(monkeypatch, "1A", "1A")
    diagnostics = {}
    renderer.render_transition_clip(
        replace(spec, transition_type=kind), str(tmp_path / "clip.wav"), diagnostics=diagnostics)
    assert diagnostics["local_proof"]["technical_audio_gate_passed"] is True
    assert bool(diagnostics.get("local_blend_harmony")) is (kind == "pro_eq_swap")


def test_unmeasurable_harmony_rejects_a_blend(spec, monkeypatch, tmp_path):
    _keys(monkeypatch, None, status="unmeasurable")
    with pytest.raises(renderer.TransitionHarmonyError, match="nicht messbar"):
        renderer.render_transition_clip(spec, str(tmp_path / "clip.wav"))


@pytest.mark.parametrize("deck", [dict(mix_out_sec=14.01), dict(mix_in_sec=16.)])
def test_audio_that_ends_inside_the_blend_rejects_only_this_candidate(spec, tmp_path, deck):
    with pytest.raises(renderer.TransitionCoverageError):
        renderer.render_transition_clip(replace(spec, **deck), str(tmp_path / "clip.wav"))
    assert not (tmp_path / "clip.wav").exists()
    assert hearing_playback.preflight_renderability(replace(spec, **deck), [], lambda: None, timeout=60) is False


def test_changed_source_is_an_error_and_no_rejected_candidate(spec, monkeypatch, tmp_path):
    states = iter(range(100))
    monkeypatch.setattr(renderer, "_source_state", lambda path: next(states))
    with pytest.raises(renderer.TransitionSourceError, match="geaendert") as caught:
        renderer.render_transition_clip(spec, str(tmp_path / "clip.wav"))
    assert not isinstance(caught.value, renderer.TransitionRejectedError)


def test_entry_point_stays_fixed_or_the_candidate_is_rejected(spec, tmp_path):
    out = str(tmp_path / "clip.wav")
    renderer.render_transition_clip(spec, out)
    with pytest.raises(renderer.BeatSyncError):
        renderer.render_transition_clip(replace(spec, mix_in_sec=8.03), out)
