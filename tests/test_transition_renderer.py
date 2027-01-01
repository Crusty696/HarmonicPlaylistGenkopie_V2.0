"""
tests/test_transition_renderer.py

Unit-Tests fuer hpg_core/transition_renderer.py.
Verwenden synthetische Numpy-Arrays — kein echtes Audiomaterial noetig.
"""

import io
import os
import sys
import types
from concurrent.futures import ProcessPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf
from scipy.signal import sosfiltfilt

from hpg_core.transition_renderer import (
    BeatSyncError,
    EqCrossfadeConfig,
    FILTER_RAMP_SECONDS,
    KICK_SYNC_MAX_ERROR_SECONDS,
    SUPPORTED_TRANSITION_TYPES,
    TransitionClipSpec,
    TransitionSourceError,
    _align_beat_phase,
    _apply_compressor,
    _apply_eq_crossfade,
    _apply_lufs_delta,
    _apply_soft_limiter,
    _ensure_len,
    _load_segment,
    _make_sos,
    _relative_kick_lag,
    _kick_lags_across_overlap,
    _rms_normalize,
    _render_clip_subprocess_wrapper,
    _synchronize_and_verify_kicks,
    make_temp_output_path,
    render_transition_clip,
    validate_transition_clip_spec,
)


# ---------------------------------------------------------------------------
# Hilfsfunktionen fuer Tests
# ---------------------------------------------------------------------------

def _write_test_wav(path: str, duration_sec: float = 10.0, sr: int = 44100,
                   freq: float = 440.0, channels: int = 2) -> str:
    """Erstellt eine synthetische WAV-Datei fuer Tests."""
    n = int(sr * duration_sec)
    t = np.linspace(0, duration_sec, n, endpoint=False, dtype=np.float32)
    wave = (np.sin(2 * np.pi * freq * t) * 0.3).astype(np.float32)
    if channels == 2:
        data = np.stack([wave, wave], axis=1)
    else:
        data = wave
    sf.write(path, data, sr, subtype='PCM_16')
    return path


def _write_test_aiff(path: str, duration_sec: float = 10.0, sr: int = 44100) -> str:
    """Erstellt eine synthetische AIFF-Datei fuer Tests."""
    n = int(sr * duration_sec)
    t = np.linspace(0, duration_sec, n, endpoint=False, dtype=np.float32)
    wave = (np.sin(2 * np.pi * 528 * t) * 0.3).astype(np.float32)
    data = np.stack([wave, wave], axis=1)
    sf.write(path, data, sr, subtype='PCM_16')
    return path


def _make_stereo_signal(frames: int, sr: int = 44100,
                        freq: float = 440.0) -> np.ndarray:
    """Erzeugt ein (frames, 2) float32 Sinus-Signal."""
    t = np.linspace(0, frames / sr, frames, endpoint=False, dtype=np.float32)
    wave = (np.sin(2 * np.pi * freq * t) * 0.5).astype(np.float32)
    return np.stack([wave, wave], axis=1)


def _render_and_check_peak(spec, output, monkeypatch):
    """PCM_16 begrenzt beim Schreiben. Deshalb zuerst die echten Floats prüfen."""
    original_write = sf.write
    peaks = []

    def checked_write(path, data, **kwargs):
        assert np.isfinite(data).all()
        peak = float(np.max(np.abs(data)))
        assert 0.0 < peak <= 1.0, f"Peak vor PCM-16: {peak}"
        peaks.append(peak)
        return original_write(path, data, **kwargs)

    monkeypatch.setattr(sf, "write", checked_write)
    render_transition_clip(spec, output)
    [peak] = peaks
    data, _ = sf.read(output, dtype="float32")
    assert float(np.max(np.abs(data))) == pytest.approx(peak, abs=1 / 32768)


def test_final_loudness_matches_solo_decks_and_recovers_blend_dip():
    from hpg_core.transition_renderer import _balance_rendered_loudness, _measure_segment_loudness

    sr = 8000
    length = 4 * sr
    a = _make_stereo_signal(length, sr, 240.0) * 0.40
    crossfade = _make_stereo_signal(length, sr, 240.0) * 0.20
    b = _make_stereo_signal(length, sr, 1000.0) * 0.30
    mix = np.concatenate((a, crossfade, b))
    result = _balance_rendered_loudness(mix, sr, length, length, strict=True)
    a_lufs = _measure_segment_loudness(result[:length], sr)
    b_lufs = _measure_segment_loudness(result[-length:], sr)
    assert abs(a_lufs - b_lufs) <= 0.5
    assert abs(_measure_segment_loudness(result[length:2 * length], sr) - a_lufs) <= 2.0


def test_final_loudness_rejects_a_silent_blend():
    from hpg_core.transition_renderer import TransitionLoudnessError, _balance_rendered_loudness

    sr = 8000
    length = 3 * sr
    part = _make_stereo_signal(length, sr)
    mix = np.concatenate((part, np.zeros_like(part), part))
    with pytest.raises(TransitionLoudnessError, match="Blende"):
        _balance_rendered_loudness(mix, sr, length, length, strict=True)


def _strict_spec(**overrides) -> TransitionClipSpec:
    values = dict(
        track_a_path="a.wav",
        track_b_path="b.wav",
        mix_out_sec=2.0,
        mix_in_sec=1.0,
        crossfade_sec=2.0,
        pre_roll_sec=1.0,
        post_roll_sec=1.0,
        target_sr=1000,
        bpm_a=120.0,
        bpm_b=120.0,
        beatgrid_status_a="verified",
        beatgrid_status_b="verified",
        analysis_mode_a="full",
        analysis_mode_b="full",
        strict_beat_sync=True,
        normalize_rms=False,
    )
    values.update(overrides)
    return TransitionClipSpec(**values)


def _spec_from_track_status(*, source, status, confidence):
    from hpg_core.models import Track
    plan = SimpleNamespace(
        mix_out_a=60.0,
        mix_in_b=30.0,
        overlap=16.0,
        transition_type="pro_eq_swap",
        target_sr=44100,
    )
    track = Track(
        filePath="track.wav",
        fileName="track.wav",
        duration=300.,
        bpm=128.0,
        first_downbeat=0.25,
        downbeat_confidence=confidence,
        beatgrid_source=source,
        beatgrid_status=status,
        analysis_mode="librosa_full_or_tail",
        bar_position_status="reference_verified" if source == "rekordbox" else "audio_estimate",
        measurement_diagnostics={"anchor": {"bar_position_comparison": {"status": "aligned"}}},
        lufs=0.0,
    )
    return TransitionClipSpec.from_plan(plan, track, track)


@pytest.mark.parametrize(
    "crossfade_sec", [0.0, -1.0, 64.000001, float("nan"), float("inf"), True]
)
def test_rendervertrag_verwirft_ungueltigen_overlap(crossfade_sec):
    with pytest.raises(ValueError, match="crossfade_sec"):
        validate_transition_clip_spec(
            _strict_spec(crossfade_sec=crossfade_sec)
        )


@pytest.mark.parametrize("feld", ["mix_out_sec", "mix_in_sec"])
@pytest.mark.parametrize("wert", [-1.0, float("nan"), float("inf"), True])
def test_rendervertrag_verwirft_ungueltige_mixzeiten_vor_audiozugriff(
    feld, wert
):
    with pytest.raises(ValueError, match=feld):
        validate_transition_clip_spec(_strict_spec(**{feld: wert}))


def test_rendervertrag_akzeptiert_64_sekunden_unveraendert():
    spec = _strict_spec(crossfade_sec=64.0)

    validate_transition_clip_spec(spec)

    assert spec.crossfade_sec == 64.0


@pytest.mark.parametrize("target_sr", [0, -1, 44100.0, True])
def test_rendervertrag_verwirft_ungueltige_samplerate(target_sr):
    with pytest.raises(ValueError, match="target_sr"):
        validate_transition_clip_spec(_strict_spec(target_sr=target_sr))


def test_rendervertrag_akzeptiert_alle_oeffentlichen_transition_types():
    for transition_type in SUPPORTED_TRANSITION_TYPES:
        validate_transition_clip_spec(
            _strict_spec(transition_type=transition_type, target_sr=44100)
        )


def test_from_plan_uebernimmt_tempovertrag_und_erzwingt_strikten_sync():
    plan = SimpleNamespace(
        mix_out_a=60.0,
        mix_in_b=30.0,
        overlap=16.0,
        transition_type="pro_eq_swap",
        target_sr=44100,
        tempo_ratio=1.05,
    )
    track_a = SimpleNamespace(filePath="a.wav", bpm=120.0)
    track_b = SimpleNamespace(filePath="b.wav", bpm=126.0)

    spec = TransitionClipSpec.from_plan(plan, track_a, track_b)

    assert spec.tempo_ratio == pytest.approx(1.05)
    assert spec.strict_beat_sync is True


def test_from_plan_verwirft_tempovertrag_der_den_bpm_widerspricht():
    plan = SimpleNamespace(
        mix_out_a=60.0,
        mix_in_b=30.0,
        overlap=16.0,
        transition_type="pro_eq_swap",
        target_sr=44100,
        tempo_ratio=1.10,
    )
    track_a = SimpleNamespace(filePath="a.wav", bpm=120.0)
    track_b = SimpleNamespace(filePath="b.wav", bpm=126.0)

    with pytest.raises(ValueError, match="tempo_ratio widerspricht"):
        TransitionClipSpec.from_plan(plan, track_a, track_b)


@pytest.mark.parametrize("tempo_ratio", [None, float("nan"), float("inf"), True])
def test_from_plan_verwirft_ungueltigen_tempovertrag(tempo_ratio):
    plan = SimpleNamespace(
        mix_out_a=60.0,
        mix_in_b=30.0,
        overlap=16.0,
        transition_type="pro_eq_swap",
        target_sr=44100,
        tempo_ratio=tempo_ratio,
    )
    track_a = SimpleNamespace(filePath="a.wav", bpm=120.0)
    track_b = SimpleNamespace(filePath="b.wav", bpm=120.0)

    with pytest.raises(ValueError, match="tempo_ratio"):
        TransitionClipSpec.from_plan(plan, track_a, track_b)


def test_rendervertrag_verwirft_unbekannten_transition_type():
    with pytest.raises(ValueError, match="transition_type"):
        validate_transition_clip_spec(
            _strict_spec(transition_type="smooth_blend_typo")
        )


@pytest.mark.parametrize("cutoff", [2500., 3000.])
def test_pro_eq_rejects_crossed_band_boundaries(cutoff):
    with pytest.raises(ValueError, match="Mitten-/Hoehengrenze"):
        validate_transition_clip_spec(_strict_spec(
            transition_type="pro_eq_swap", target_sr=44100, bass_cutoff_hz=cutoff))


def test_pro_eq_uses_requested_bass_cutoff_before_handover():
    # B allein: vor der Bassuebergabe muss sein eingestelltes Bassband fehlen.
    sr = 8000
    frames = sr * 2
    time = np.arange(frames) / sr
    incoming = np.repeat((0.2 * np.sin(2 * np.pi * 160 * time))[:, None], 2, axis=1)
    outgoing = np.zeros_like(incoming)
    narrow = _apply_eq_crossfade(outgoing, incoming,
        EqCrossfadeConfig(frames, sr, 80., "pro_eq_swap"))
    wide = _apply_eq_crossfade(outgoing, incoming,
        EqCrossfadeConfig(frames, sr, 400., "pro_eq_swap"))
    region = slice(sr // 5, sr // 2)
    narrow_rms = np.sqrt(np.mean(narrow[region] ** 2))
    wide_rms = np.sqrt(np.mean(wide[region] ** 2))
    assert narrow_rms > 0.01
    assert wide_rms < narrow_rms * 0.1


@pytest.mark.parametrize("status", ["mismatch", "unverifiable", "unsupported"])
def test_referenz_confidence_ohne_verifiziertes_rb_grid_vertraut_keiner_phase(status):
    spec = _spec_from_track_status(
        source="rekordbox", status=status, confidence=1.0
    )

    assert spec.downbeat_reliable_a is False
    assert spec.downbeat_reliable_b is False
    assert spec.bar_phase_reliable_a is False
    assert spec.bar_phase_reliable_b is False


def test_verifiziertes_rekordbox_grid_erlaubt_taktphase():
    spec = _spec_from_track_status(
        source="rekordbox", status="verified", confidence=1.0
    )

    assert spec.downbeat_reliable_a is True
    assert spec.bar_phase_reliable_a is True


def test_gemessener_audio_downbeat_bleibt_bei_diagnose_mismatch_nutzbar():
    spec = _spec_from_track_status(
        source="audio", status="mismatch", confidence=0.8
    )

    assert spec.downbeat_reliable_a is True
    assert spec.downbeat_reliable_b is True
    assert spec.bar_phase_reliable_a is False
    assert spec.bar_phase_reliable_b is False


class TestStrictKickSynchronitaet:
    """Der App-Pfad muss relative Kicklage korrigieren oder hart ablehnen."""

    def test_relative_kicklage_wird_auf_unter_sechs_ms_korrigiert(self):
        sr, bpm, duration = 2000, 120.0, 12.0
        frames = int(sr * duration)
        mono = np.zeros(frames, dtype=np.float32)
        burst_t = np.arange(int(0.12 * sr), dtype=np.float32) / sr
        burst = np.sin(2 * np.pi * 60.0 * burst_t) * np.exp(-28.0 * burst_t)
        for start in range(0, frames, int(0.5 * sr)):
            stop = min(frames, start + len(burst))
            mono[start:stop] += burst[:stop - start]
        ref = np.stack([mono, mono], axis=1)
        delay_frames = int(round(0.020 * sr))
        delayed = np.concatenate([
            np.zeros((delay_frames, 2), dtype=np.float32),
            ref[:-delay_frames],
        ])

        corrected = _synchronize_and_verify_kicks(
            ref, delayed, sr=sr, bpm=bpm, cf_frames=frames
        )
        residual = _relative_kick_lag(ref, corrected, sr, bpm)
        regional = _kick_lags_across_overlap(ref, corrected, sr, bpm, frames)

        assert residual is not None
        assert abs(residual[0]) <= KICK_SYNC_MAX_ERROR_SECONDS
        assert all(
            value is not None and abs(value) <= KICK_SYNC_MAX_ERROR_SECONDS
            for value in regional
        )
        assert len(corrected) == len(delayed)

    @pytest.mark.parametrize("preserve", [True, False])
    def test_unverschobene_kicks_einmal_messen_und_lueckenlos_pruefen(self, monkeypatch, preserve):
        initial = Mock(return_value=(0., 0., 0.))
        local = Mock(return_value=(0., 1.))
        monkeypatch.setattr("hpg_core.transition_renderer._kick_lags_across_overlap", initial)
        monkeypatch.setattr("hpg_core.transition_renderer._relative_kick_lag", local)
        signal = _make_stereo_signal(12000, sr=1000)
        evidence = {}
        actual = _synchronize_and_verify_kicks(
            signal, signal, 1000, 120., len(signal),
            preserve_cue=preserve, phase_evidence=evidence,
        )
        initial.assert_called_once()
        np.testing.assert_array_equal(actual, signal)
        assert evidence["correction_frames"] == 0
        assert local.call_count == len(evidence["windows"]) >= 3
        assert evidence["windows"][-1]["start_frame"] + evidence["window_frames"] == len(signal)

    def test_drift_nach_korrektur_wird_abgelehnt(self, monkeypatch):
        measurements = iter([
            [0.020, 0.020, 0.020],
            [0.001, 0.009, -0.011],
        ])
        monkeypatch.setattr(
            "hpg_core.transition_renderer._kick_lags_across_overlap",
            lambda *_args, **_kwargs: next(measurements),
        )

        with pytest.raises(BeatSyncError, match="driften"):
            _synchronize_and_verify_kicks(
                np.zeros((200, 2), dtype=np.float32),
                np.zeros((200, 2), dtype=np.float32),
                sr=1000,
                bpm=120.0,
                cf_frames=150,
            )

    def test_stille_unmessbare_fenster_werden_im_strict_pfad_abgelehnt(
        self, monkeypatch
    ):
        monkeypatch.setattr(
            "hpg_core.transition_renderer._kick_lags_across_overlap",
            lambda *_args, **_kwargs: [],
        )

        with pytest.raises(BeatSyncError, match="Anfang, Mitte und Ende") as error:
            _synchronize_and_verify_kicks(
                np.zeros((200, 2), dtype=np.float32),
                np.zeros((200, 2), dtype=np.float32),
                sr=1000,
                bpm=120.0,
                cf_frames=150,
            )
        assert "ungueltiges Messformat" in str(error.value)

    @pytest.mark.parametrize("lags,missing", [
        ([0.0, None, 0.0], "Mitte"),
        ([None, 0.0, None], "Anfang, Ende"),
    ])
    def test_unmessbare_region_vor_korrektur_wird_genannt(self, monkeypatch, lags, missing):
        calls = []
        def measure(*_args):
            calls.append(True)
            return lags
        monkeypatch.setattr("hpg_core.transition_renderer._kick_lags_across_overlap", measure)

        with pytest.raises(BeatSyncError, match=f"vor Korrektur: {missing}"):
            _synchronize_and_verify_kicks(
                np.zeros((200, 2), dtype=np.float32),
                np.zeros((200, 2), dtype=np.float32),
                sr=1000, bpm=120.0, cf_frames=150,
            )
        assert len(calls) == 1

    def test_unmessbare_region_nach_korrektur_wird_genannt(self, monkeypatch):
        calls = []
        def measure(*_args):
            calls.append(True)
            return [0.02, 0.02, 0.02] if len(calls) == 1 else [0.0, None, 0.0]
        monkeypatch.setattr("hpg_core.transition_renderer._kick_lags_across_overlap", measure)

        with pytest.raises(BeatSyncError, match="nach Korrektur: Mitte"):
            _synchronize_and_verify_kicks(
                np.zeros((200, 2), dtype=np.float32),
                np.zeros((200, 2), dtype=np.float32),
                sr=1000, bpm=120.0, cf_frames=150,
            )
        assert len(calls) == 2

    def test_vier_sekunden_blende_bleibt_bei_60_bpm_messbar(self):
        sr, bpm, duration = 2000, 60.0, 4.0
        frames = int(sr * duration)
        mono = np.zeros(frames, dtype=np.float32)
        burst_t = np.arange(int(0.12 * sr), dtype=np.float32) / sr
        burst = np.sin(2 * np.pi * 60.0 * burst_t) * np.exp(-28.0 * burst_t)
        for start in range(0, frames, sr):
            stop = min(frames, start + len(burst))
            mono[start:stop] += burst[:stop - start]
        stereo = np.stack([mono, mono], axis=1)

        regional = _kick_lags_across_overlap(
            stereo, stereo, sr=sr, bpm=bpm, cf_frames=frames
        )

        assert all(value is not None and abs(value) <= 1.0 / sr for value in regional)

    def test_nur_im_letzten_drittel_versetzte_kicks_werden_real_erkannt(self):
        sr, bpm, duration = 2000, 120.0, 12.0
        frames = int(sr * duration)
        mono = np.zeros(frames, dtype=np.float32)
        burst_t = np.arange(int(0.12 * sr), dtype=np.float32) / sr
        burst = np.sin(2 * np.pi * 60.0 * burst_t) * np.exp(-28.0 * burst_t)
        for start in range(0, frames, int(0.5 * sr)):
            stop = min(frames, start + len(burst))
            mono[start:stop] += burst[:stop - start]
        ref = np.stack([mono, mono], axis=1)
        drifted = ref.copy()
        region_start = int(8.0 * sr)
        delay_frames = int(round(0.020 * sr))
        drifted[region_start:] = 0.0
        drifted[region_start + delay_frames:] = ref[region_start:-delay_frames]

        regional = _kick_lags_across_overlap(ref, drifted, sr, bpm, frames)

        assert regional[0] is not None and abs(regional[0]) <= 1.0 / sr
        assert regional[1] is not None and abs(regional[1]) <= 1.0 / sr
        assert regional[2] is not None and regional[2] >= 0.015
        with pytest.raises(BeatSyncError, match="driften"):
            _synchronize_and_verify_kicks(ref, drifted, sr, bpm, frames)

    def test_reale_kicks_laufen_auch_mit_beatgrid_diagnose_durch_strikten_pfad(
        self, monkeypatch, tmp_path
    ):
        sr, bpm = 44100, 60.0

        def kick_segment(duration_sec):
            frames = int(round(duration_sec * sr))
            mono = np.zeros(frames, dtype=np.float32)
            burst_t = np.arange(int(0.12 * sr), dtype=np.float32) / sr
            burst = np.sin(2 * np.pi * 60.0 * burst_t) * np.exp(-28.0 * burst_t)
            for start in range(0, frames, sr):
                stop = min(frames, start + len(burst))
                mono[start:stop] += burst[:stop - start]
            return np.stack([mono, mono], axis=1)

        monkeypatch.setattr(
            "hpg_core.transition_renderer._load_segment",
            lambda _path, _start, duration, _sr: kick_segment(duration),
        )
        monkeypatch.setattr(
            "hpg_core.transition_renderer._align_beat_phase",
            lambda _a, b, _bpm, _sr, **kwargs: b[kwargs["lead_frames"]:],
        )
        output = tmp_path / "strict_4s_60bpm.wav"
        spec = _strict_spec(
            mix_out_sec=2.0,
            mix_in_sec=1.0,
            crossfade_sec=4.0,
            target_sr=sr,
            bpm_a=bpm,
            bpm_b=bpm,
            beatgrid_status_a="mismatch",
            beatgrid_status_b="unverifiable",
        )

        result = render_transition_clip(spec, str(output))

        assert result == str(output)
        assert output.exists()


class TestStrictRenderFehlerpfade:
    @staticmethod
    def _mock_audio(monkeypatch):
        segment = np.zeros((8000, 2), dtype=np.float32)
        monkeypatch.setattr(
            "hpg_core.transition_renderer._load_segment",
            lambda *_args, **_kwargs: segment.copy(),
        )

    @pytest.mark.parametrize("status_b, use_reference", [
        ("verified", True), ("mismatch", False),
    ])
    def test_beat_reference_checks_do_not_require_bar_alignment(
        self, monkeypatch, tmp_path, status_b, use_reference,
    ):
        self._mock_audio(monkeypatch)
        alignment = Mock(side_effect=lambda _a, b, *_args, **kwargs: b[kwargs["lead_frames"]:])
        verify = Mock(side_effect=lambda _a, b, *_args, **_kwargs: b)
        monkeypatch.setattr("hpg_core.transition_renderer._align_beat_phase", alignment)
        monkeypatch.setattr("hpg_core.transition_renderer._synchronize_and_verify_kicks", verify)
        monkeypatch.setattr("hpg_core.transition_renderer.measure_blend_harmony", lambda *_args: [])
        spec = _strict_spec(
            downbeat_reliable_a=True, downbeat_reliable_b=True,
            beatgrid_status_a="verified", beatgrid_status_b=status_b,
        )

        render_transition_clip(spec, str(tmp_path / "beat-reference.wav"))

        assert alignment.call_args.kwargs["bar_aligned"] is False
        assert (verify.call_args.kwargs["reference_phases"] is not None) is use_reference

    def test_stretch_clamp_lehnt_ab_ohne_datei_zu_schreiben(self, monkeypatch):
        self._mock_audio(monkeypatch)
        writer = Mock()
        monkeypatch.setattr("hpg_core.transition_renderer.sf.write", writer)

        with pytest.raises(BeatSyncError, match="ausserhalb des Stretch-Bereichs"):
            render_transition_clip(_strict_spec(bpm_b=150.0), "unused.wav")

        writer.assert_not_called()

    def test_time_stretch_fehler_lehnt_ab_ohne_datei_zu_schreiben(self, monkeypatch):
        self._mock_audio(monkeypatch)
        writer = Mock()
        monkeypatch.setattr("hpg_core.transition_renderer.sf.write", writer)

        def fail_stretch(*_args, **_kwargs):
            raise RuntimeError("stretch kaputt")

        monkeypatch.setattr(
            "hpg_core.preview_stretch.stretch", fail_stretch
        )

        with pytest.raises(BeatSyncError, match="Time-Stretching fehlgeschlagen"):
            render_transition_clip(_strict_spec(bpm_b=125.0), "unused.wav")

        writer.assert_not_called()

    def test_alignmentfehler_lehnt_ab_ohne_datei_zu_schreiben(self, monkeypatch):
        self._mock_audio(monkeypatch)
        writer = Mock()
        monkeypatch.setattr("hpg_core.transition_renderer.sf.write", writer)

        def fail_alignment(*_args, **_kwargs):
            raise RuntimeError("alignment kaputt")

        monkeypatch.setattr(
            "hpg_core.transition_renderer._align_beat_phase", fail_alignment
        )

        with pytest.raises(BeatSyncError, match="Alignment fehlgeschlagen"):
            render_transition_clip(_strict_spec(), "unused.wav")

        writer.assert_not_called()


@pytest.fixture(scope="module")
def native_compressor_outputs():
    """Fuehrt den nativen Effekt wie die App in einem isolierten Worker aus."""
    sr = 44100
    normal = _make_stereo_signal(sr * 2)
    loud = (normal * 1.8).astype(np.float32)
    with ProcessPoolExecutor(max_workers=1) as executor:
        normal_result = executor.submit(_apply_compressor, normal, sr).result(timeout=30)
        loud_result = executor.submit(_apply_compressor, loud, sr).result(timeout=30)
    return normal, normal_result, loud_result


# ---------------------------------------------------------------------------
# Tests: _ensure_len
# ---------------------------------------------------------------------------

class TestEnsureLen:
    def test_array_zu_lang_wird_gekuerzt(self):
        arr = np.ones((100, 2), dtype=np.float32)
        result = _ensure_len(arr, 50)
        assert result.shape == (50, 2)

    def test_array_genau_richtig_unveraendert(self):
        arr = np.ones((100, 2), dtype=np.float32)
        result = _ensure_len(arr, 100)
        assert result.shape == (100, 2)
        np.testing.assert_array_equal(result, arr)

    def test_array_zu_kurz_wird_aufgefuellt(self):
        arr = np.ones((50, 2), dtype=np.float32)
        result = _ensure_len(arr, 100)
        assert result.shape == (100, 2)
        # Erste 50 Frames unveraendert
        np.testing.assert_array_equal(result[:50], arr)
        # Rest ist Stille
        np.testing.assert_array_equal(result[50:], np.zeros((50, 2), dtype=np.float32))

    def test_leeres_array_wird_aufgefuellt(self):
        arr = np.zeros((0, 2), dtype=np.float32)
        result = _ensure_len(arr, 10)
        assert result.shape == (10, 2)
        np.testing.assert_array_equal(result, np.zeros((10, 2), dtype=np.float32))


# ---------------------------------------------------------------------------
# Tests: _make_sos
# ---------------------------------------------------------------------------

class TestMakeSos:
    def test_sos_lowpass_hat_richtige_form(self):
        sos = _make_sos(200.0, 44100, 'low', order=4)
        # SOS-Matrix: (n_sections, 6), fuer Butterworth 4. Ordnung = 2 Sektionen
        assert sos.ndim == 2
        assert sos.shape[1] == 6
        assert sos.shape[0] >= 1

    def test_sos_highpass_hat_richtige_form(self):
        sos = _make_sos(200.0, 44100, 'high', order=4)
        assert sos.ndim == 2
        assert sos.shape[1] == 6

    def test_sos_lowpass_daempft_hohe_frequenzen(self):
        """Lowpass bei 200 Hz soll 10 kHz stark daempfen (50x ueber Cutoff)."""
        from scipy.signal import sosfiltfilt
        sr = 44100
        sos = _make_sos(200.0, sr, 'low')
        n = sr * 2  # 2 Sekunden — laenger fuer stabile Messung
        t = np.linspace(0, 2.0, n, dtype=np.float32)
        signal_10khz = np.sin(2 * np.pi * 10000 * t).astype(np.float32)
        filtered = sosfiltfilt(sos, signal_10khz)
        # Nur Steady-State-Mitte pruefen (erste + letzte 200ms ausschliessen)
        margin = int(sr * 0.2)
        steady = filtered[margin:-margin]
        # Bei 10 kHz (50x ueber Cutoff) soll 4. Ordnung Butterworth < 0.001 ergeben
        assert np.max(np.abs(steady)) < 0.001


# ---------------------------------------------------------------------------
# Tests: _apply_eq_crossfade
# ---------------------------------------------------------------------------

class TestApplyEqCrossfade:
    SR = 44100
    CF_SEC = 4.0
    CF_FRAMES = int(SR * CF_SEC)

    def setup_method(self):
        self.seg_a = _make_stereo_signal(self.CF_FRAMES, self.SR, freq=440.0)
        self.seg_b = _make_stereo_signal(self.CF_FRAMES, self.SR, freq=528.0)

    def test_output_hat_richtige_form(self):
        config = EqCrossfadeConfig(self.CF_FRAMES, self.SR, 200.0, "smooth_blend")
        result = _apply_eq_crossfade(
            self.seg_a, self.seg_b,
            config
        )
        assert result.shape == (self.CF_FRAMES, 2)
        assert result.dtype == np.float32

    def test_smooth_blend_am_anfang_ist_track_a(self):
        """Erster Frame bleibt ungefiltertes Track A (fo=1.0, fi=0.0)."""
        config = EqCrossfadeConfig(self.CF_FRAMES, self.SR, 200.0, "smooth_blend")
        result = _apply_eq_crossfade(
            self.seg_a, self.seg_b,
            config
        )
        # Die kurze Filter-Rampe startet ohne harten Filter-Schalter.
        np.testing.assert_allclose(result[0], self.seg_a[0], atol=1e-6)

    def test_smooth_blend_am_ende_ist_track_b(self):
        """Letzter Frame soll hauptsaechlich Track B sein (fo=0.0, fi=1.0)."""
        config = EqCrossfadeConfig(self.CF_FRAMES, self.SR, 200.0, "smooth_blend")
        result = _apply_eq_crossfade(
            self.seg_a, self.seg_b,
            config
        )
        # Letzter Frame: fo≈0, fi=1.0 → result ≈ seg_b[-1]
        np.testing.assert_allclose(result[-1], self.seg_b[-1], atol=0.01)

    def test_bass_swap_output_hat_richtige_form(self):
        config = EqCrossfadeConfig(self.CF_FRAMES, self.SR, 200.0, "bass_swap")
        result = _apply_eq_crossfade(
            self.seg_a, self.seg_b,
            config
        )
        assert result.shape == (self.CF_FRAMES, 2)
        assert result.dtype == np.float32

    def test_filter_ride_output_hat_richtige_form(self):
        config = EqCrossfadeConfig(self.CF_FRAMES, self.SR, 200.0, "filter_ride")
        result = _apply_eq_crossfade(
            self.seg_a, self.seg_b,
            config
        )
        assert result.shape == (self.CF_FRAMES, 2)

    @pytest.mark.parametrize(
        ("transition_type", "cutoff_hz", "filter_type"),
        [
            ("smooth_blend", 300.0, "low"),
            ("filter_ride", 800.0, "high"),
            ("breakdown_bridge", 250.0, "high"),
        ],
    )
    def test_filter_einsatz_wird_kurz_eingeramped(
        self, transition_type, cutoff_hz, filter_type
    ):
        """Filter-Einsatz startet ungefiltert und erreicht Ziel nach 50 ms."""
        rng = np.random.RandomState(7)
        seg_a = (rng.randn(self.CF_FRAMES, 2) * 0.2).astype(np.float32)
        seg_b = np.zeros_like(seg_a)
        config = EqCrossfadeConfig(
            self.CF_FRAMES, self.SR, 200.0, transition_type
        )

        result = _apply_eq_crossfade(seg_a, seg_b, config)
        sos = _make_sos(cutoff_hz, self.SR, filter_type)
        filtered_a = sosfiltfilt(sos, seg_a, axis=0)
        ramp_frames = int(round(FILTER_RAMP_SECONDS * self.SR))
        fo = np.cos(
            np.linspace(0.0, 1.0, self.CF_FRAMES, dtype=np.float32)
            * (np.pi / 2.0)
        )

        np.testing.assert_allclose(result[0], seg_a[0], atol=1e-6)
        np.testing.assert_allclose(
            result[ramp_frames // 2],
            (
                seg_a[ramp_frames // 2] * 0.5
                + filtered_a[ramp_frames // 2] * 0.5
            ) * fo[ramp_frames // 2],
            rtol=1e-5,
            atol=1e-6,
        )
        np.testing.assert_allclose(
            result[ramp_frames - 1],
            filtered_a[ramp_frames - 1] * fo[ramp_frames - 1],
            rtol=1e-5,
            atol=1e-6,
        )

    def test_unbekannter_typ_verwendet_equal_power_crossfade(self):
        """Unbekannter transition_type -> Equal-Power-Crossfade (AUDIT-FIX C3).
        Vorher linear (fo/fi = linspace), was in der Mitte ein -3-dB-Loch
        erzeugte; jetzt cos/sin mit konstanter Summenleistung."""
        config_unknown = EqCrossfadeConfig(self.CF_FRAMES, self.SR, 200.0, "totally_unknown_type")
        result_unknown = _apply_eq_crossfade(
            self.seg_a, self.seg_b,
            config_unknown
        )
        # Equal-Power-Kurven (identisch zur Implementierung)
        t = np.linspace(0.0, 1.0, self.CF_FRAMES, dtype=np.float32)
        fo = np.cos(t * (np.pi / 2.0)).astype(np.float32)[:, np.newaxis]
        fi = np.sin(t * (np.pi / 2.0)).astype(np.float32)[:, np.newaxis]
        expected = self.seg_a * fo + self.seg_b * fi
        np.testing.assert_allclose(result_unknown, expected, rtol=1e-5, atol=1e-6)

    def test_pro_eq_swap_kein_energie_loch_am_mittelpunkt(self):
        """AUDIT-FIX N-01 (2026-07-26): pro_eq_swap (Default-Modus fuer
        Techno/Psy/Tech-House) fadete Mids+Highs mit amplituden-
        komplementaeren LINEAREN Envelopes -> Summenleistung 0.5 = -3.01 dB
        Energie-Loch am Uebergangs-Mittelpunkt. Mit Equal-Power (cos/sin,
        fo^2 + fi^2 == 1) muss die RMS in der Mitte der RMS am Rand
        entsprechen (unkorreliertes Rauschen = Worst Case fuer lineare
        Fades). Der harte Bass-Swap bleibt unveraendert (Bass-Anteil des
        weissen Rauschens < 1 %, beeinflusst die Messung nicht)."""
        rng = np.random.RandomState(0)
        noise_a = (rng.randn(self.CF_FRAMES, 2) * 0.2).astype(np.float32)
        noise_b = (rng.randn(self.CF_FRAMES, 2) * 0.2).astype(np.float32)
        config = EqCrossfadeConfig(self.CF_FRAMES, self.SR, 200.0, "pro_eq_swap")
        result = _apply_eq_crossfade(noise_a, noise_b, config)

        half = self.CF_FRAMES // 2
        win = 2000
        rms_mid = float(np.sqrt(np.mean(result[half - win:half + win] ** 2)))
        rms_edge = float(np.sqrt(np.mean(result[:2 * win] ** 2)))
        ratio_db = 20.0 * np.log10(rms_mid / (rms_edge + 1e-9))
        assert abs(ratio_db) < 1.0, (
            f"pro_eq_swap Mittelpunkt vs Rand = {ratio_db:+.2f} dB "
            f"(lineare Envelopes ergaeben ~-3 dB)"
        )

    def test_pro_eq_swap_hoehen_fenster_kein_energie_loch(self):
        """N-01: auch am Mittelpunkt des Hoehen-Fade-Fensters (1/2 des
        Crossfades = Mitte von [1/4..3/4]) und an den Fenster-Grenzen darf
        kein Leistungsloch entstehen — Stichproben ueber den Verlauf."""
        rng = np.random.RandomState(1)
        noise_a = (rng.randn(self.CF_FRAMES, 2) * 0.2).astype(np.float32)
        noise_b = (rng.randn(self.CF_FRAMES, 2) * 0.2).astype(np.float32)
        config = EqCrossfadeConfig(self.CF_FRAMES, self.SR, 200.0, "pro_eq_swap")
        result = _apply_eq_crossfade(noise_a, noise_b, config)

        win = 2000
        ref = float(np.sqrt(np.mean(result[:2 * win] ** 2)))
        # Stichproben bei 1/4, 3/8, 1/2, 5/8, 3/4 des Crossfades
        for frac in (0.25, 0.375, 0.5, 0.625, 0.75):
            c = int(self.CF_FRAMES * frac)
            rms = float(np.sqrt(np.mean(result[c - win:c + win] ** 2)))
            ratio_db = 20.0 * np.log10(rms / (ref + 1e-9))
            assert abs(ratio_db) < 1.0, (
                f"Energie-Loch bei {frac:.0%}: {ratio_db:+.2f} dB"
            )

    def test_kein_clipping_bei_bass_swap(self):
        """Bass-Swap darf nicht ueber 1.0 gehen (wegen Doppel-Addition)."""
        config = EqCrossfadeConfig(self.CF_FRAMES, self.SR, 200.0, "bass_swap")
        result = _apply_eq_crossfade(
            self.seg_a, self.seg_b,
            config
        )
        # Peaks koennen durch Bass-Dopplung groeßer sein, aber der Soft-Limiter
        # in render_transition_clip() wird sie begrenzen — hier nur pruefen
        # dass die Funktion selbst keine NaN/Inf produziert
        assert not np.any(np.isnan(result))
        assert not np.any(np.isinf(result))


# ---------------------------------------------------------------------------
# Tests: _align_beat_phase — N-02 Vorlauf-Logik (2026-07-26)
# ---------------------------------------------------------------------------

class TestAlignBeatPhaseLead:
    """AUDIT-FIX N-02: Das C1-Bar-Alignment darf nie in den Einsatz von
    Track B schneiden — der Cut konsumiert ausschliesslich den mit
    1 Takt Vorlauf geladenen Bereich davor.

    Alle Faelle hier beschreiben den TAKT-Pfad, seit D-03 explizit ueber
    `bar_aligned=True` angefordert (vorher implizit an bekannten Ankern)."""

    SR = 1000        # kleine Abtastrate fuer schnelle, exakte Sample-Rechnung
    BPM = 120.0      # beat_len = 500 Samples, Takt (grid) = 2000 Samples
    GRID = 2000
    LEAD = 2000      # 1 Takt Vorlauf

    def _seg_with_entry_marker(self, frames: int = 10000) -> np.ndarray:
        """Stilles Segment mit Impuls am Einsatzpunkt (Index LEAD)."""
        seg = np.zeros((frames, 2), dtype=np.float32)
        seg[self.LEAD] = 1.0
        return seg

    def _ref(self, frames: int = 8000) -> np.ndarray:
        return np.zeros((frames, 2), dtype=np.float32)

    def test_cut_schneidet_nur_in_den_vorlauf(self):
        """Phasenversatz 0.3s (< Takt/2): vorher wurden 300 Samples vom
        EINSATZ abgeschnitten — jetzt werden (lead - 1700) = 300 Samples
        des Vorlaufs behalten und der Einsatz bleibt vollstaendig."""
        seg_b = self._seg_with_entry_marker()
        out = _align_beat_phase(
            self._ref(), seg_b, self.BPM, self.SR,
            known_first_beat_a=0.0, known_first_beat_b=0.3,
            lead_frames=self.LEAD, bar_aligned=True,
        )
        # raw = 300 -> cut = 300 (<= lead), Einsatz-Impuls bei 2000-300 = 1700
        assert out[1700, 0] == 1.0
        assert float(np.sum(out[:, 0])) == 1.0  # Impuls nicht verworfen

    def test_phasengleich_konsumiert_exakt_den_vorlauf(self):
        """Kein Phasenversatz: der Cut entfernt genau den Vorlauf, der
        Einsatz liegt exakt am Crossfade-Start."""
        seg_b = self._seg_with_entry_marker()
        out = _align_beat_phase(
            self._ref(), seg_b, self.BPM, self.SR,
            known_first_beat_a=0.25, known_first_beat_b=0.25,
            lead_frames=self.LEAD, bar_aligned=True,
        )
        assert out[0, 0] == 1.0

    def test_einsatz_bleibt_fuer_alle_phasenlagen_erhalten(self):
        """Fuer jeden Versatz gilt: Impuls vorhanden und maximal
        grid_len-1 Samples hinter dem Crossfade-Start."""
        for offset_sec in (0.0, 0.1, 0.49, 0.5, 0.51, 1.0, 1.5, 1.99):
            seg_b = self._seg_with_entry_marker()
            out = _align_beat_phase(
                self._ref(), seg_b, self.BPM, self.SR,
                known_first_beat_a=0.0, known_first_beat_b=offset_sec,
                lead_frames=self.LEAD, bar_aligned=True,
            )
            idx = np.flatnonzero(out[:, 0] == 1.0)
            assert idx.size == 1, f"Einsatz verworfen bei offset={offset_sec}"
            assert 0 <= int(idx[0]) < self.GRID, (
                f"Einsatz {int(idx[0])} Samples hinter Start (offset={offset_sec})"
            )
            # Grid-Alignment: Der konsumierte Vorlauf ist phasenkongruent
            # zum Rohversatz. Die Einsatzposition im Ergebnis ist
            # `LEAD - cut`, nicht `LEAD + raw - cut`.
            raw = int(round(offset_sec * self.SR))
            consumed_cut = self.LEAD - int(idx[0])
            assert (consumed_cut - raw) % self.GRID == 0

    def test_ohne_vorlauf_bleibt_altes_verhalten(self):
        """lead_frames=0 (Mix-In am Track-Anfang): naechstgelegene
        Verschiebung wie bisher — Cut nach vorne bei Versatz <= Takt/2."""
        seg_b = np.zeros((10000, 2), dtype=np.float32)
        seg_b[500] = 1.0
        out = _align_beat_phase(
            self._ref(), seg_b, self.BPM, self.SR,
            known_first_beat_a=0.0, known_first_beat_b=0.3,
            lead_frames=0, bar_aligned=True,
        )
        # cut = 300 -> Marker wandert von 500 auf 200
        assert out[200, 0] == 1.0

    def test_ohne_vorlauf_padding_bei_grossem_versatz(self):
        """lead_frames=0 und Versatz > Takt/2: Null-Padding statt Cut."""
        seg_b = np.zeros((10000, 2), dtype=np.float32)
        seg_b[0] = 1.0
        out = _align_beat_phase(
            self._ref(), seg_b, self.BPM, self.SR,
            known_first_beat_a=0.0, known_first_beat_b=1.7,
            lead_frames=0, bar_aligned=True,
        )
        # offset = 1700 > 1000 -> pad = 300
        assert out[300, 0] == 1.0
        assert not np.any(out[:300])

    def test_degenerierte_segmente_trimmen_den_vorlauf(self):
        """Zu kurze Segmente: kein Alignment, aber der Vorlauf muss
        trotzdem entfernt werden (sonst laege der Crossfade 1 Takt zu
        frueh im Material von Track B)."""
        seg_b = np.zeros((900, 2), dtype=np.float32)  # < 1s -> kein Alignment
        seg_b[100] = 1.0
        out = _align_beat_phase(
            self._ref(), seg_b, self.BPM, self.SR, lead_frames=100,
        )
        assert out[0, 0] == 1.0
        assert len(out) == 800


class TestAlignBeatPhaseGridWidth:
    """AUDIT-FIX D-03 (2026-08-14): Bekannte Anker allein rechtfertigen noch
    kein TAKT-Alignment. Nur das Rekordbox-Referenz-Beatgrid belegt, welcher
    Beat die "1" ist; die Eigenschaetzung lag an 19 gemessenen Tracks bei 9
    um ganze Beats daneben. Ohne `bar_aligned` wird deshalb auf BEAT-Ebene
    ausgerichtet — Kick auf Kick, ohne Takt-Behauptung."""

    SR = 1000
    BPM = 120.0     # beat_len = 500, Takt = 2000

    def _seg(self, marker_at: int, frames: int = 10000) -> np.ndarray:
        seg = np.zeros((frames, 2), dtype=np.float32)
        seg[marker_at] = 1.0
        return seg

    def _ref(self) -> np.ndarray:
        return np.zeros((8000, 2), dtype=np.float32)

    def test_ohne_bar_aligned_ist_das_gitter_ein_beat(self):
        """Versatz 0.3 s, Vorlauf 2000: auf Beat-Gitter (500) ist der
        groesste phasengleiche Schnitt 1800, auf Takt-Gitter (2000) nur 300."""
        out = _align_beat_phase(
            self._ref(), self._seg(2000), self.BPM, self.SR,
            known_first_beat_a=0.0, known_first_beat_b=0.3,
            lead_frames=2000, bar_aligned=False,
        )
        idx = int(np.flatnonzero(out[:, 0] == 1.0)[0])
        assert idx == 200, f"Beat-Gitter erwartet (200), war {idx}"

    def test_bar_aligned_nutzt_das_taktgitter(self):
        out = _align_beat_phase(
            self._ref(), self._seg(2000), self.BPM, self.SR,
            known_first_beat_a=0.0, known_first_beat_b=0.3,
            lead_frames=2000, bar_aligned=True,
        )
        idx = int(np.flatnonzero(out[:, 0] == 1.0)[0])
        assert idx == 1700, f"Takt-Gitter erwartet (1700), war {idx}"

    def test_beat_gitter_ist_die_vorgabe(self):
        """Der Default darf nicht versehentlich das Taktgitter sein."""
        default = _align_beat_phase(
            self._ref(), self._seg(2000), self.BPM, self.SR,
            known_first_beat_a=0.0, known_first_beat_b=0.3,
            lead_frames=2000,
        )
        explicit = _align_beat_phase(
            self._ref(), self._seg(2000), self.BPM, self.SR,
            known_first_beat_a=0.0, known_first_beat_b=0.3,
            lead_frames=2000, bar_aligned=False,
        )
        assert np.array_equal(default, explicit)

    def test_takt_phasen_modulo_beat_bleiben_korrekt(self):
        """Die uebergebenen Phasen sind Takt-Phasen. Auf dem Beat-Gitter
        muss der Restversatz nach dem Cut ein Vielfaches des Beats sein."""
        for a_phase, b_phase in ((0.0, 1.7), (0.25, 1.95), (1.2, 0.4)):
            out = _align_beat_phase(
                self._ref(), self._seg(2000), self.BPM, self.SR,
                known_first_beat_a=a_phase, known_first_beat_b=b_phase,
                lead_frames=2000, bar_aligned=False,
            )
            idx = int(np.flatnonzero(out[:, 0] == 1.0)[0])
            raw = int(round((b_phase - a_phase) * self.SR))
            assert (2000 - idx - raw) % 500 == 0
            assert 0 <= idx < 500

    @pytest.mark.parametrize(
        ("bpm_a", "bpm_b"), ((140.0, 70.0), (70.0, 140.0))
    )
    def test_half_double_downbeats_teilen_den_gemeinsamen_langsamen_takt(
        self, bpm_a, bpm_b
    ):
        """Verifizierte Downbeats muessen im gemeinsamen langsamen Takt liegen."""
        common_bar_sec = max(60.0 / bpm_a * 4, 60.0 / bpm_b * 4)
        lead_frames = int(round(common_bar_sec * self.SR))
        seg_b = np.repeat(
            np.arange(10000, dtype=np.float32)[:, np.newaxis], 2, axis=1
        )
        out = _align_beat_phase(
            self._ref(),
            seg_b,
            bpm_a,
            self.SR,
            known_first_beat_a=0.5,
            known_first_beat_b=0.6,
            lead_frames=lead_frames,
            bar_aligned=True,
            bar_grid_frames=lead_frames,
        )

        cut_sec = float(out[0, 0]) / self.SR
        remaining_phase = ((0.6 - cut_sec) - 0.5) % common_bar_sec
        phase_error = min(remaining_phase, common_bar_sec - remaining_phase)
        assert phase_error < 0.002


# ---------------------------------------------------------------------------
# Tests: _load_segment
# ---------------------------------------------------------------------------

class TestLoadSegment:
    def test_laedt_stereo_wav_korrekt(self, tmp_path):
        wav_path = str(tmp_path / "test.wav")
        _write_test_wav(wav_path, duration_sec=10.0, sr=44100, channels=2)
        result = _load_segment(wav_path, start_sec=0.0, duration_sec=3.0, target_sr=44100)
        assert result.shape == (44100 * 3, 2)
        assert result.dtype == np.float32

    def test_mono_wird_zu_stereo_konvertiert(self, tmp_path):
        wav_path = str(tmp_path / "mono.wav")
        _write_test_wav(wav_path, duration_sec=10.0, sr=44100, channels=1)
        result = _load_segment(wav_path, start_sec=0.0, duration_sec=2.0, target_sr=44100)
        assert result.shape == (44100 * 2, 2)  # Immer 2 Kanaele!

    def test_offset_seeking_laedt_richtigen_abschnitt(self, tmp_path):
        """Testet ob start_sec korrekt angewendet wird."""
        wav_path = str(tmp_path / "test.wav")
        sr = 44100
        duration = 10.0
        n = int(sr * duration)
        # Track: erste Haelfte = 440 Hz, zweite Haelfte = 1000 Hz
        t1 = np.linspace(0, 5.0, n // 2, endpoint=False, dtype=np.float32)
        t2 = np.linspace(0, 5.0, n // 2, endpoint=False, dtype=np.float32)
        wave1 = (np.sin(2 * np.pi * 440 * t1) * 0.5).astype(np.float32)
        wave2 = (np.sin(2 * np.pi * 1000 * t2) * 0.5).astype(np.float32)
        combined = np.concatenate([wave1, wave2])
        sf.write(wav_path, combined, sr, subtype='PCM_16')

        # Ersten Abschnitt laden (440 Hz)
        seg_first = _load_segment(wav_path, start_sec=0.0, duration_sec=2.0, target_sr=sr)
        # Zweiten Abschnitt laden (1000 Hz)
        seg_second = _load_segment(wav_path, start_sec=5.0, duration_sec=2.0, target_sr=sr)

        # Beide sollen unterschiedlich sein
        assert not np.allclose(seg_first, seg_second, atol=0.01)

    def test_aiff_wird_korrekt_geladen(self, tmp_path):
        aiff_path = str(tmp_path / "test.aiff")
        _write_test_aiff(aiff_path, duration_sec=5.0, sr=44100)
        result = _load_segment(aiff_path, start_sec=0.0, duration_sec=3.0, target_sr=44100)
        assert result.shape == (44100 * 3, 2)

    def test_nicht_existente_datei_wirft_fehler(self):
        with pytest.raises(Exception):
            _load_segment("/nichtvorhanden/pfad/track.wav", 0.0, 5.0)

    def test_start_jenseits_dateiende_gibt_stille(self, tmp_path):
        """Wenn start_sec >= Dateilaenge, soll leeres Array zurueckkommen."""
        wav_path = str(tmp_path / "short.wav")
        _write_test_wav(wav_path, duration_sec=5.0, sr=44100)
        # Start bei 10s, Datei nur 5s lang → soundfile gibt [] zurueck
        result = _load_segment(wav_path, start_sec=10.0, duration_sec=3.0, target_sr=44100)
        # Ergebnis soll ein gültiges Array sein (kann leer sein oder Stille)
        assert result.ndim == 2
        assert result.shape[1] == 2


# ---------------------------------------------------------------------------
# Tests: render_transition_clip (Integration)
# ---------------------------------------------------------------------------

@pytest.fixture
def protected_sources(tmp_path, monkeypatch):
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    a.write_bytes(b"Deck A")
    b.write_bytes(b"Deck B")
    monkeypatch.setattr(
        "hpg_core.transition_renderer._load_segment",
        lambda path, start, duration, sr: _make_stereo_signal(round(duration * sr), sr),
    )
    spec = TransitionClipSpec(str(a), str(b), 1., 0., 2., target_sr=44100,
                              pre_roll_sec=0., post_roll_sec=0., normalize_rms=False)
    yield spec
    assert a.read_bytes() == b"Deck A"
    assert b.read_bytes() == b"Deck B"


@pytest.mark.parametrize("kind", ["a", "b", "relative", "hardlink", "late"])
def test_output_alias_never_reaches_writer(protected_sources, tmp_path, monkeypatch, kind):
    spec = protected_sources
    output = tmp_path / "clip.wav"
    if kind in ("a", "b"):
        output = tmp_path / f"{kind}.wav"
    elif kind == "relative":
        monkeypatch.chdir(tmp_path)
        output = "./a.wav"
    elif kind == "hardlink":
        os.link(spec.track_b_path, output)
    else:
        def change_target(audio):
            os.link(spec.track_a_path, output)
            return audio
        monkeypatch.setattr("hpg_core.transition_renderer._apply_soft_limiter", change_target)

    writer = Mock()
    monkeypatch.setattr(sf, "write", writer)
    with pytest.raises(TransitionSourceError, match="Quelldatei"):
        render_transition_clip(spec, output, keep_cue=True)
    writer.assert_not_called()


def test_separate_wav_and_memory_output_match(protected_sources, tmp_path):
    output = tmp_path / "clip.wav"
    output.write_bytes(b"older clip")
    assert render_transition_clip(protected_sources, output, keep_cue=True) == output
    buffer = io.BytesIO()
    buffer.name = "preview.wav"
    assert render_transition_clip(protected_sources, buffer, keep_cue=True) is buffer
    assert buffer.getvalue() == output.read_bytes()
    assert sf.info(output).frames == 88200


def test_open_source_handle_is_rejected(protected_sources):
    with open(protected_sources.track_a_path, "r+b") as handle:
        with pytest.raises(TransitionSourceError, match="Quelldatei"):
            render_transition_clip(protected_sources, handle)


class TestRenderTransitionClip:
    @pytest.mark.parametrize(
        ("bpm_a", "bpm_b"), ((140.0, 70.0), (70.0, 140.0))
    )
    def test_half_double_verwendet_gemeinsamen_takt_fuer_vorlauf_und_alignment(
        self, monkeypatch, tmp_path, bpm_a, bpm_b
    ):
        sr = 1000
        common_bar_frames = int(round(max(60 / bpm_a * 4, 60 / bpm_b * 4) * sr))
        loads = []
        alignment = {}

        def load(_path, start, duration, target_sr):
            loads.append((start, duration, target_sr))
            return np.zeros((int(round(duration * target_sr)), 2), dtype=np.float32)

        def align(_a, b, _bpm, _sr, **kwargs):
            alignment.update(kwargs)
            return b[kwargs["lead_frames"]:]

        monkeypatch.setattr("hpg_core.transition_renderer._load_segment", load)
        monkeypatch.setattr("hpg_core.transition_renderer._align_beat_phase", align)
        monkeypatch.setattr(
            "hpg_core.transition_renderer._synchronize_and_verify_kicks",
            lambda _a, b, *_args, **_kwargs: b,
        )
        monkeypatch.setattr("hpg_core.transition_renderer.measure_blend_harmony", lambda *_args: [])
        spec = _strict_spec(
            mix_in_sec=10.0,
            bpm_a=bpm_a,
            bpm_b=bpm_b,
            first_downbeat_a=0.25,
            first_downbeat_b=0.5,
            downbeat_reliable_a=True,
            downbeat_reliable_b=True,
            bar_phase_reliable_a=True,
            bar_phase_reliable_b=True,
        )

        render_transition_clip(spec, str(tmp_path / "half-double.wav"))

        assert loads[1][0] == pytest.approx(
            10.0 - common_bar_frames / sr, abs=0.001
        )
        assert alignment["lead_frames"] == common_bar_frames
        assert alignment["bar_grid_frames"] == common_bar_frames

    def test_grundlegender_render_erstellt_wav(self, tmp_path):
        """Einfachster Fall: zwei synthetische WAVs → Clip."""
        path_a = str(tmp_path / "track_a.wav")
        path_b = str(tmp_path / "track_b.wav")
        out_path = str(tmp_path / "preview.wav")

        _write_test_wav(path_a, duration_sec=60.0, freq=440.0)
        _write_test_wav(path_b, duration_sec=60.0, freq=528.0)

        spec = TransitionClipSpec(
            track_a_path    = path_a,
            track_b_path    = path_b,
            mix_out_sec     = 40.0,
            mix_in_sec      = 5.0,
            crossfade_sec   = 8.0,
            transition_type = "smooth_blend",
            pre_roll_sec    = 10.0,
            post_roll_sec   = 10.0,
        )
        result = render_transition_clip(spec, out_path)

        assert os.path.exists(result)
        info = sf.info(result)
        expected_dur = spec.pre_roll_sec + spec.crossfade_sec + spec.post_roll_sec
        assert abs(info.duration - expected_dur) < 0.5
        assert info.channels == 2
        assert info.samplerate == 44100

    def test_bass_swap_render_erstellt_gueltige_wav(self, tmp_path):
        path_a = str(tmp_path / "track_a.wav")
        path_b = str(tmp_path / "track_b.wav")
        out_path = str(tmp_path / "bass_swap_preview.wav")

        _write_test_wav(path_a, duration_sec=60.0, freq=440.0)
        _write_test_wav(path_b, duration_sec=60.0, freq=528.0)

        spec = TransitionClipSpec(
            track_a_path    = path_a,
            track_b_path    = path_b,
            mix_out_sec     = 30.0,
            mix_in_sec      = 5.0,
            crossfade_sec   = 8.0,
            transition_type = "bass_swap",
            pre_roll_sec    = 5.0,
            post_roll_sec   = 5.0,
        )
        render_transition_clip(spec, out_path)
        info = sf.info(out_path)
        assert info.channels == 2
        assert info.samplerate == 44100

    def test_pro_eq_swap_render_erstellt_gueltige_wav(self, tmp_path):
        path_a = str(tmp_path / "track_a.wav")
        path_b = str(tmp_path / "track_b.wav")
        out_path = str(tmp_path / "pro_eq_swap_preview.wav")

        _write_test_wav(path_a, duration_sec=60.0, freq=440.0)
        _write_test_wav(path_b, duration_sec=60.0, freq=528.0)

        spec = TransitionClipSpec(
            track_a_path    = path_a,
            track_b_path    = path_b,
            mix_out_sec     = 30.0,
            mix_in_sec      = 5.0,
            crossfade_sec   = 8.0,
            transition_type = "pro_eq_swap",
            pre_roll_sec    = 5.0,
            post_roll_sec   = 5.0,
        )
        render_transition_clip(spec, out_path)
        info = sf.info(out_path)
        assert info.channels == 2
        assert info.samplerate == 44100

    def test_soft_limiter_verhindert_clipping(self, tmp_path, monkeypatch):
        """Der Limiter muss auch bei einer tatsächlich übersteuerten Blende wirken."""
        path_a = str(tmp_path / "loud_a.wav")
        path_b = str(tmp_path / "loud_b.wav")
        out_path = str(tmp_path / "limited.wav")

        # Sehr laute Signale (0.95 Amplitude)
        sr = 44100
        n = sr * 60
        t = np.linspace(0, 60, n, dtype=np.float32)
        loud = (np.sin(2 * np.pi * 440 * t) * 0.95).astype(np.float32)
        loud_stereo = np.stack([loud, loud], axis=1)
        sf.write(path_a, loud_stereo, sr, subtype='PCM_16')
        sf.write(path_b, loud_stereo, sr, subtype='PCM_16')

        spec = TransitionClipSpec(
            track_a_path    = path_a,
            track_b_path    = path_b,
            mix_out_sec     = 30.0,
            mix_in_sec      = 5.0,
            crossfade_sec   = 8.0,
            transition_type = "bass_swap",  # Bass-Dopplung kann > 1.0 ergeben
            pre_roll_sec    = 5.0,
            post_roll_sec   = 5.0,
            normalize_rms   = False,
        )
        limiter = Mock(wraps=_apply_soft_limiter)
        monkeypatch.setattr("hpg_core.transition_renderer._apply_soft_limiter", limiter)
        _render_and_check_peak(spec, out_path, monkeypatch)
        assert np.max(np.abs(limiter.call_args.args[0])) > 1.0

    def test_kurzer_track_mit_nullpadding(self, tmp_path):
        """Track kuerzer als pre_roll_sec soll mit Stille aufgefuellt werden."""
        path_a = str(tmp_path / "short_a.wav")
        path_b = str(tmp_path / "short_b.wav")
        out_path = str(tmp_path / "padded.wav")

        # Nur 5 Sekunden lang
        _write_test_wav(path_a, duration_sec=5.0)
        _write_test_wav(path_b, duration_sec=5.0)

        spec = TransitionClipSpec(
            track_a_path    = path_a,
            track_b_path    = path_b,
            mix_out_sec     = 3.0,
            mix_in_sec      = 0.0,
            crossfade_sec   = 4.0,
            transition_type = "smooth_blend",
            pre_roll_sec    = 10.0,   # Laenger als der Track!
            post_roll_sec   = 10.0,
        )
        # Kein Fehler erwartet
        result = render_transition_clip(spec, out_path)
        assert os.path.exists(result)

    def test_kurzer_vorlauf_crossfade_nutzt_echtes_audio(self, tmp_path):
        """C1-Regression: mix_out_sec < pre_roll_sec darf den Crossfade NICHT
        pre_roll Sekunden hinter den echten Mix-Out schieben. Vorher landete
        a_cf komplett im Null-Padding (stilles/falsches Audio ohne Crash)."""
        path_a = str(tmp_path / "a.wav")
        path_b = str(tmp_path / "b.wav")
        out_path = str(tmp_path / "out.wav")
        _write_test_wav(path_a, duration_sec=20.0)
        _write_test_wav(path_b, duration_sec=20.0)

        spec = TransitionClipSpec(
            track_a_path    = path_a,
            track_b_path    = path_b,
            mix_out_sec     = 3.0,
            mix_in_sec      = 0.0,
            crossfade_sec   = 4.0,
            transition_type = "smooth_blend",
            pre_roll_sec    = 30.0,   # weit groesser als mix_out_sec
            post_roll_sec   = 10.0,
            normalize_rms   = False,
        )
        render_transition_clip(spec, out_path)
        info = sf.info(out_path)
        # Erwartet: real verfuegbarer Vorlauf (3s) + crossfade (4s) + post (10s) = 17s.
        # Beim pre_frames-Bug waeren es ~44s (30s Vorlauf, grossteils Stille).
        assert abs(info.duration - 17.0) < 0.5, \
            f"Dauer {info.duration:.1f}s deutet auf pre_frames-Clamp-Bug (erwartet ~17s)"
        # Kompletter Clip muss echtes Audio tragen — kein stiller Crossfade.
        data, _ = sf.read(out_path)
        assert np.sqrt(np.mean(data.astype(np.float64) ** 2)) > 0.01, \
            "Clip ist nahezu still — Crossfade griff ins Null-Padding statt echtes Audio"

    def test_crossfade_ueber_64s_wird_vor_dem_rendern_abgelehnt(self, tmp_path):
        """Eine zu lange Blende darf nicht still auf 64 Sekunden schrumpfen."""
        path_a = str(tmp_path / "a.wav")
        path_b = str(tmp_path / "b.wav")
        out_path = str(tmp_path / "rejected.wav")

        spec = TransitionClipSpec(
            track_a_path    = path_a,
            track_b_path    = path_b,
            mix_out_sec     = 60.0,
            mix_in_sec      = 10.0,
            crossfade_sec   = 99.0,
            transition_type = "smooth_blend",
            pre_roll_sec    = 10.0,
            post_roll_sec   = 10.0,
        )
        with pytest.raises(ValueError, match="hoechstens 64 Sekunden"):
            render_transition_clip(spec, out_path)
        assert not os.path.exists(out_path)

    def test_gibt_output_pfad_zurueck(self, tmp_path):
        path_a = str(tmp_path / "a.wav")
        path_b = str(tmp_path / "b.wav")
        out_path = str(tmp_path / "result.wav")
        _write_test_wav(path_a, duration_sec=30.0)
        _write_test_wav(path_b, duration_sec=30.0)
        spec = TransitionClipSpec(
            track_a_path=path_a, track_b_path=path_b,
            mix_out_sec=15.0, mix_in_sec=5.0, crossfade_sec=4.0,
        )
        result = render_transition_clip(spec, out_path)
        assert result == out_path


# ---------------------------------------------------------------------------
# Tests: make_temp_output_path
# ---------------------------------------------------------------------------

class TestMakeTempOutputPath:
    def test_gibt_pfad_mit_richtiger_erweiterung(self):
        path = make_temp_output_path(0)
        assert path.endswith(".wav")

    def test_index_ist_im_dateinamen(self):
        path = make_temp_output_path(5)
        assert "005" in os.path.basename(path)

    def test_verschiedene_indizes_unterschiedliche_pfade(self):
        assert make_temp_output_path(0) != make_temp_output_path(1)
        assert make_temp_output_path(42) != make_temp_output_path(43)


# ---------------------------------------------------------------------------
# Tests: TransitionClipSpec — neue Felder (2026-02-28)
# ---------------------------------------------------------------------------

class TestTransitionClipSpecNeueFeleder:
    """Prueft die drei neuen Felder: normalize_rms, normalize_target_db, use_compressor."""

    def _minimal_spec(self) -> TransitionClipSpec:
        return TransitionClipSpec(
            track_a_path="a.wav",
            track_b_path="b.wav",
            mix_out_sec=30.0,
            mix_in_sec=5.0,
            crossfade_sec=8.0,
        )

    def test_normalize_rms_standardwert_ist_true(self):
        """RMS-Normalisierung soll standardmaessig aktiviert sein."""
        assert self._minimal_spec().normalize_rms is True

    def test_normalize_target_db_standardwert(self):
        """Ziel-Pegel soll EBU-R128-Norm (-14 dBRMS) sein."""
        assert self._minimal_spec().normalize_target_db == -14.0

    def test_use_compressor_standardwert_ist_false(self):
        """Compressor soll standardmaessig NICHT aktiviert sein (opt-in)."""
        assert self._minimal_spec().use_compressor is False

    def test_felder_koennen_ueberschrieben_werden(self):
        spec = TransitionClipSpec(
            track_a_path="a.wav", track_b_path="b.wav",
            mix_out_sec=30.0, mix_in_sec=5.0, crossfade_sec=8.0,
            normalize_rms=False, normalize_target_db=-18.0, use_compressor=True,
        )
        assert spec.normalize_rms is False
        assert spec.normalize_target_db == -18.0
        assert spec.use_compressor is True


# ---------------------------------------------------------------------------
# Tests: _rms_normalize
# ---------------------------------------------------------------------------

class TestRmsNormalize:
    """Unit-Tests fuer die RMS-Lautheitsnormalisierung (scipy-only, kein I/O)."""

    SR = 44100

    def _make_signal(self, frames: int, amplitude: float, freq: float = 440.0) -> np.ndarray:
        """Erzeugt ein (frames, 2) float32 Sinus-Signal mit gewaehlter Amplitude."""
        t = np.linspace(0, frames / self.SR, frames, endpoint=False, dtype=np.float32)
        wave = (np.sin(2 * np.pi * freq * t) * amplitude).astype(np.float32)
        return np.stack([wave, wave], axis=1)

    def _rms_db(self, arr: np.ndarray) -> float:
        """Berechnet RMS-Pegel in dBFS (float64 fuer Genauigkeit)."""
        rms = np.sqrt(np.mean(arr.astype(np.float64) ** 2))
        return 20.0 * np.log10(max(rms, 1e-10))

    def test_normalisiert_auf_ziel_rms(self):
        """Signal auf -14 dBRMS normalisieren — Ergebnis soll nahe -14 dB liegen."""
        # Sinus 0.5 Amplitude ≈ -9 dBRMS → wird auf -14 dBRMS reduziert
        sig = self._make_signal(self.SR * 4, amplitude=0.5)
        result = _rms_normalize(sig, target_rms_db=-14.0)
        rms_out = self._rms_db(result)
        # Toleranz ±1.5 dB: active-frame Selektion kann leicht abweichen
        assert abs(rms_out - (-14.0)) < 1.5, \
            f"Erwartet ~-14 dBRMS, bekommen {rms_out:.1f} dBRMS"

    def test_lautes_signal_wird_leiser(self):
        """Lauteres Signal (Amplitude 0.9 ≈ -1.8 dBRMS) soll nach Norm leiser sein."""
        sig = self._make_signal(self.SR * 2, amplitude=0.9)
        result = _rms_normalize(sig, target_rms_db=-14.0)
        assert self._rms_db(result) < self._rms_db(sig)

    def test_leises_signal_wird_lauter(self):
        """Sehr leises Signal (Amplitude 0.01 ≈ -47 dBRMS) soll nach Norm lauter sein."""
        sig = self._make_signal(self.SR * 2, amplitude=0.01)
        result = _rms_normalize(sig, target_rms_db=-14.0)
        assert self._rms_db(result) > self._rms_db(sig)

    def test_stilles_signal_unveraendert(self):
        """Null-Array (RMS < 1e-6) soll identisch zurueckkommen."""
        sig = np.zeros((self.SR, 2), dtype=np.float32)
        result = _rms_normalize(sig, target_rms_db=-14.0)
        np.testing.assert_array_equal(result, sig)

    def test_output_form_unveraendert(self):
        """Shape und dtype sollen erhalten bleiben."""
        sig = self._make_signal(self.SR * 2, amplitude=0.5)
        result = _rms_normalize(sig, target_rms_db=-14.0)
        assert result.shape == sig.shape
        assert result.dtype == np.float32

    def test_gain_clamping_nach_oben(self):
        """Extrem leises Signal: Gain-Clamp auf max 4.0 (+12 dB)."""
        # Amplitude 0.001 → RMS ≈ -63 dBRMS → ohne Clamp Gain ≈ 282
        # Mit Clamp: Gain = 4.0 → Output-Peak = 0.001 * 4.0 = 0.004
        sig = self._make_signal(self.SR * 2, amplitude=0.001)
        result = _rms_normalize(sig, target_rms_db=-14.0)
        input_peak = float(np.max(np.abs(sig)))
        output_peak = float(np.max(np.abs(result)))
        # Output darf maximal 4.0x des Eingangs sein (Clamp greift)
        assert output_peak <= input_peak * 4.01

    def test_gain_clamping_nach_unten(self):
        """Extrem lautes Signal (ausserhalb 0..1): Gain-Clamp auf min 0.1 (-20 dB)."""
        # Amplitude 3.0 → RMS ≈ 2.12 → gain ≈ 0.094 → geclampt auf 0.1
        sig = self._make_signal(self.SR * 2, amplitude=3.0)
        result = _rms_normalize(sig, target_rms_db=-14.0)
        input_peak = float(np.max(np.abs(sig)))
        output_peak = float(np.max(np.abs(result)))
        # Gain wurde auf 0.1 geclampt: Output-Peak ≈ Input-Peak * 0.1
        # Kleine Toleranz wegen float32-Arithmetik
        assert abs(output_peak / input_peak - 0.1) < 0.01

    def test_benutzerdefiniertes_ziel_db(self):
        """Normalisierung auf -20 dBRMS (statt Standard -14) soll korrekt arbeiten."""
        sig = self._make_signal(self.SR * 4, amplitude=0.5)
        result = _rms_normalize(sig, target_rms_db=-20.0)
        rms_out = self._rms_db(result)
        assert abs(rms_out - (-20.0)) < 1.5

    def test_keine_nan_oder_inf(self):
        """Keine ungueltige Zahlen im Ergebnis."""
        sig = self._make_signal(self.SR * 2, amplitude=0.5)
        result = _rms_normalize(sig, target_rms_db=-14.0)
        assert not np.any(np.isnan(result))
        assert not np.any(np.isinf(result))

    def test_reference_bestimmt_den_gain(self):
        """Gain kommt aus der Referenz (Solo-Teil), wird aber auf das ganze
        Segment angewendet: lauter Referenz-Teil soll auf -14 dB landen, auch
        wenn der Rest des Segments 20 dB leiser ist."""
        loud = self._make_signal(self.SR * 4, amplitude=0.5)
        quiet = self._make_signal(self.SR * 8, amplitude=0.05)
        seg = np.concatenate([loud, quiet], axis=0)
        result = _rms_normalize(seg, target_rms_db=-14.0, reference=loud)
        rms_loud_out = self._rms_db(result[: self.SR * 4])
        assert abs(rms_loud_out - (-14.0)) < 1.5, (
            f"Referenz-Teil erwartet ~-14 dBRMS, bekommen {rms_loud_out:.1f}"
        )
        # Verhaeltnis laut/leise bleibt erhalten (ein Gain fuer alles)
        rms_quiet_out = self._rms_db(result[self.SR * 4:])
        assert abs((rms_loud_out - rms_quiet_out) - 20.0) < 0.5

    def test_stille_oder_kurze_reference_faellt_auf_segment_zurueck(self):
        """Stille oder zu kurze Referenz darf das Segment nicht unnormalisiert
        lassen — dann gilt der Segment-Pfad wie ohne Referenz."""
        sig = self._make_signal(self.SR * 4, amplitude=0.5)
        erwartet = _rms_normalize(sig, target_rms_db=-14.0)
        still = np.zeros((self.SR, 2), dtype=np.float32)
        kurz = self._make_signal(10, amplitude=0.5)
        for ref in (still, kurz, np.zeros((0, 2), dtype=np.float32)):
            result = _rms_normalize(sig, target_rms_db=-14.0, reference=ref)
            assert np.allclose(result, erwartet), "Fallback muss dem Segment-Pfad entsprechen"

class TestLufsDelta:
    """LUFS darf nach der RMS-Norm nur noch relativ wirken."""

    def test_delta_erhaelt_mittleren_absolutpegel(self):
        a = np.ones((100, 2), dtype=np.float32)
        b = np.ones((100, 2), dtype=np.float32)
        out_a, out_b = _apply_lufs_delta(a, b, -10.0, -14.0)
        assert np.mean(np.abs(out_a)) < 1.0
        assert np.mean(np.abs(out_b)) > 1.0
        assert np.mean(np.abs(out_a)) * np.mean(np.abs(out_b)) == pytest.approx(1.0)

    def test_unbekannte_lufs_bleiben_unveraendert(self):
        a = np.ones((10, 2), dtype=np.float32)
        b = np.full((10, 2), 2.0, dtype=np.float32)
        out_a, out_b = _apply_lufs_delta(a, b, 0.0, -12.0)
        np.testing.assert_array_equal(out_a, a)
        np.testing.assert_array_equal(out_b, b)


class TestSoftLimiter:
    """Limiter muss Stereo-Verhaeltnis und endliche Samples erhalten."""

    def test_channel_linked_und_nan_sicher(self):
        signal = np.array([[2.0, 1.0], [np.nan, np.inf]], dtype=np.float32)
        result = _apply_soft_limiter(signal)
        assert np.all(np.isfinite(result))
        assert result[0, 0] / result[0, 1] == pytest.approx(2.0)
        assert np.max(np.abs(result)) <= 1.0


# ---------------------------------------------------------------------------
# Tests: _apply_compressor
# ---------------------------------------------------------------------------

class TestApplyCompressor:
    """Unit-Tests fuer den optionalen pedalboard-Compressor."""

    SR = 44100

    def _make_signal(self, frames: int, amplitude: float = 0.5) -> np.ndarray:
        """Erzeugt ein (frames, 2) float32 Sinus-Signal."""
        t = np.linspace(0, frames / self.SR, frames, endpoint=False, dtype=np.float32)
        wave = (np.sin(2 * np.pi * 440 * t) * amplitude).astype(np.float32)
        return np.stack([wave, wave], axis=1)

    def test_pedalboard_erhaelt_zusammenhaengendes_kanal_layout(self, monkeypatch):
        """Die native Grenze bekommt float32 im Layout (channels, frames)."""
        observed = {}

        class FakePedalboard:
            def __init__(self, effects):
                assert len(effects) == 1

            def __call__(self, audio, sample_rate):
                observed["audio"] = audio
                observed["sample_rate"] = sample_rate
                return audio

        fake_module = types.SimpleNamespace(
            Pedalboard=FakePedalboard,
            Compressor=lambda **kwargs: kwargs,
        )
        monkeypatch.setitem(sys.modules, "pedalboard", fake_module)

        sig = self._make_signal(128)
        result = _apply_compressor(sig, self.SR)

        native_audio = observed["audio"]
        assert native_audio.shape == (2, 128)
        assert native_audio.dtype == np.float32
        assert native_audio.flags.c_contiguous
        assert observed["sample_rate"] == self.SR
        np.testing.assert_array_equal(result, sig)

    def test_output_hat_richtige_form(self, native_compressor_outputs):
        """Output soll gleiche Shape wie Input haben."""
        sig, result, _ = native_compressor_outputs
        assert result.shape == sig.shape

    def test_output_ist_float32(self, native_compressor_outputs):
        """dtype soll float32 sein."""
        _, result, _ = native_compressor_outputs
        assert result.dtype == np.float32

    def test_kein_clipping(self, native_compressor_outputs):
        """Output-Peak soll <= 1.0 sein (Compressor darf nicht verstaerken)."""
        _, _, result = native_compressor_outputs
        assert np.max(np.abs(result)) <= 1.0

    def test_keine_nan_oder_inf(self, native_compressor_outputs):
        """Keine NaN oder Inf im Ergebnis."""
        _, result, _ = native_compressor_outputs
        assert not np.any(np.isnan(result))
        assert not np.any(np.isinf(result))

    def test_fallback_bei_fehlendem_pedalboard(self):
        """Ohne pedalboard soll das unveraenderte Eingangssignal zurueckkommen."""
        import unittest.mock

        sig = self._make_signal(self.SR * 2)

        # sys.modules["pedalboard"] = None simuliert nicht installiertes Modul:
        # Python wirft ImportError wenn der Modul-Eintrag None ist
        with unittest.mock.patch.dict("sys.modules", {"pedalboard": None}):
            result = _apply_compressor(sig, self.SR)

        np.testing.assert_array_equal(result, sig)


# ---------------------------------------------------------------------------
# Tests: render_transition_clip — Integration mit Normalisierung
# ---------------------------------------------------------------------------

class TestRenderTransitionClipMitNormalisierung:
    """Integration-Tests fuer normalize_rms und use_compressor in render_transition_clip."""

    def test_render_mit_normalisierung_aktiviert(self, tmp_path):
        """normalize_rms=True soll gueltige WAV ohne Fehler erzeugen."""
        path_a = str(tmp_path / "a.wav")
        path_b = str(tmp_path / "b.wav")
        out_path = str(tmp_path / "norm.wav")

        _write_test_wav(path_a, duration_sec=30.0, freq=440.0)
        _write_test_wav(path_b, duration_sec=30.0, freq=528.0)

        spec = TransitionClipSpec(
            track_a_path=path_a,
            track_b_path=path_b,
            mix_out_sec=20.0,
            mix_in_sec=5.0,
            crossfade_sec=4.0,
            pre_roll_sec=5.0,
            post_roll_sec=5.0,
            normalize_rms=True,
            normalize_target_db=-14.0,
        )
        render_transition_clip(spec, out_path)

        assert os.path.exists(out_path)
        info = sf.info(out_path)
        assert info.channels == 2
        assert info.samplerate == 44100

    def test_solo_teile_gleich_laut_trotz_breakdown_in_der_blende(self, tmp_path):
        """Track A bricht in der Blende ein (-20 dB), Track B ist in der Blende
        noch leise und erst im Nachlauf laut. Der Pegel der beiden SOLO-Teile
        (Vorlauf nur A, Nachlauf nur B) muss trotzdem gleich sein — sonst
        verfaelscht ein Pegelsprung von mehreren dB die Bewertung des Uebergangs."""
        sr = 44100
        dur = 60.0
        mix_out, mix_in, cf, pre, post = 40.0, 5.0, 10.0, 8.0, 8.0
        t = np.linspace(0, dur, int(sr * dur), endpoint=False, dtype=np.float32)
        env_a = np.where(t < mix_out, 0.3, 0.03).astype(np.float32)
        env_b = np.where(t < mix_in + cf, 0.03, 0.3).astype(np.float32)
        wave_a = np.sin(2 * np.pi * 440 * t).astype(np.float32) * env_a
        wave_b = np.sin(2 * np.pi * 528 * t).astype(np.float32) * env_b
        path_a = str(tmp_path / "a.wav")
        path_b = str(tmp_path / "b.wav")
        out_path = str(tmp_path / "solo.wav")
        sf.write(path_a, np.stack([wave_a, wave_a], axis=1), sr, subtype="PCM_16")
        sf.write(path_b, np.stack([wave_b, wave_b], axis=1), sr, subtype="PCM_16")

        spec = TransitionClipSpec(
            track_a_path=path_a, track_b_path=path_b,
            mix_out_sec=mix_out, mix_in_sec=mix_in, crossfade_sec=cf,
            transition_type="smooth_blend",
            pre_roll_sec=pre, post_roll_sec=post,
            normalize_rms=True, normalize_target_db=-14.0,
        )
        render_transition_clip(spec, out_path)
        data, _ = sf.read(out_path, dtype="float32")

        def rms_db(x):
            return 20.0 * np.log10(max(float(np.sqrt(np.mean(x.astype(np.float64) ** 2))), 1e-10))

        pre_db = rms_db(data[: int(pre * sr)])
        post_db = rms_db(data[int((pre + cf) * sr):])
        assert abs(pre_db - post_db) < 1.5, (
            f"Solo-Teile ungleich laut: Vorlauf {pre_db:.1f} dB, Nachlauf {post_db:.1f} dB"
        )
        assert abs(pre_db - (-14.0)) < 2.0, f"Vorlauf {pre_db:.1f} dB statt ~-14"
        assert abs(post_db - (-14.0)) < 2.0, f"Nachlauf {post_db:.1f} dB statt ~-14"

    def test_render_deaktivierte_normalisierung_kein_fehler(self, tmp_path):
        """normalize_rms=False soll genauso funktionieren wie vorher."""
        path_a = str(tmp_path / "a.wav")
        path_b = str(tmp_path / "b.wav")
        out_path = str(tmp_path / "no_norm.wav")

        _write_test_wav(path_a, duration_sec=30.0, freq=440.0)
        _write_test_wav(path_b, duration_sec=30.0, freq=528.0)

        spec = TransitionClipSpec(
            track_a_path=path_a,
            track_b_path=path_b,
            mix_out_sec=20.0,
            mix_in_sec=5.0,
            crossfade_sec=4.0,
            normalize_rms=False,
        )
        render_transition_clip(spec, out_path)
        assert os.path.exists(out_path)

    def test_render_mit_kompressor_kein_fehler(self, tmp_path):
        """use_compressor=True soll gueltige WAV erzeugen (pedalboard installiert)."""
        path_a = str(tmp_path / "a.wav")
        path_b = str(tmp_path / "b.wav")
        out_path = str(tmp_path / "compressed.wav")

        _write_test_wav(path_a, duration_sec=30.0, freq=440.0)
        _write_test_wav(path_b, duration_sec=30.0, freq=528.0)

        spec = TransitionClipSpec(
            track_a_path=path_a,
            track_b_path=path_b,
            mix_out_sec=20.0,
            mix_in_sec=5.0,
            crossfade_sec=4.0,
            pre_roll_sec=5.0,
            post_roll_sec=5.0,
            normalize_rms=True,
            use_compressor=True,
        )
        with ProcessPoolExecutor(max_workers=1) as executor:
            executor.submit(
                _render_clip_subprocess_wrapper, (spec, out_path)
            ).result(timeout=30)

        assert os.path.exists(out_path)
        info = sf.info(out_path)
        assert info.channels == 2

    def test_peak_nach_normalisierung_kein_clipping(self, tmp_path, monkeypatch):
        """Vollstaendige Pipeline mit Normalisierung soll Peak <= 1.0 liefern."""
        # Zwei gleich laute Tracks — kein extremer Lautheitssprung erwartet
        path_a = str(tmp_path / "a.wav")
        path_b = str(tmp_path / "b.wav")
        out_path = str(tmp_path / "peak_test.wav")

        _write_test_wav(path_a, duration_sec=30.0, freq=440.0)
        _write_test_wav(path_b, duration_sec=30.0, freq=528.0)

        spec = TransitionClipSpec(
            track_a_path=path_a,
            track_b_path=path_b,
            mix_out_sec=20.0,
            mix_in_sec=5.0,
            crossfade_sec=4.0,
            transition_type="bass_swap",
            normalize_rms=True,
        )
        _render_and_check_peak(spec, out_path, monkeypatch)

    def test_level_mix_loudness_konstante_lautstaerke(self):
        """Befund 1 & Anforderung David: Der Leveler haelt das Signal konstant auf target_db
        und verhindert Lautstaerkespruenge zwischen Vorlauf, Blende und Nachlauf."""
        from hpg_core.transition_renderer import _level_mix_loudness
        sr = 44100
        dur = 20.0
        t = np.linspace(0, dur, int(sr * dur), endpoint=False, dtype=np.float32)
        # 0..6s: Amp 0.20, 6..14s: +4.8 dB Sprung (Amp 0.35), 14..20s: Amp 0.20
        env = np.where((t >= 6.0) & (t <= 14.0), 0.35, 0.20).astype(np.float32)
        signal = (np.sin(2 * np.pi * 440 * t) * env)[:, np.newaxis]
        stereo = np.repeat(signal, 2, axis=1)

        leveled = _level_mix_loudness(stereo, sr, target_db=-14.0)
        assert leveled.shape == stereo.shape
        assert leveled.dtype == np.float32

        # RMS in den drei Regionen messen
        pre_rms = 20.0 * np.log10(np.sqrt(np.mean(leveled[:int(5 * sr)] ** 2)))
        mid_rms = 20.0 * np.log10(np.sqrt(np.mean(leveled[int(7 * sr):int(13 * sr)] ** 2)))
        post_rms = 20.0 * np.log10(np.sqrt(np.mean(leveled[int(15 * sr):] ** 2)))

        # Vorher betrug der Sprung im Signal 20*log10(0.35/0.2) = +4.86 dB
        # Nach dem Leveler muss der Unterschied < 1.0 dB sein
        assert abs(mid_rms - pre_rms) < 1.0
        assert abs(post_rms - pre_rms) < 1.0

    def test_level_mix_loudness_silence_gate(self):
        """Befund 1: Passagen unter -32 dBFS (Stille/Breakdown) duerfen nicht hochgepumpt werden."""
        from hpg_core.transition_renderer import _level_mix_loudness
        sr = 44100
        # Signal mit extrem niedrigem Pegel (-50 dBFS, Amplitude ~0.003)
        t = np.linspace(0, 10.0, int(sr * 10.0), endpoint=False, dtype=np.float32)
        silent_signal = (np.sin(2 * np.pi * 440 * t) * 0.003)[:, np.newaxis]
        stereo = np.repeat(silent_signal, 2, axis=1)

        leveled = _level_mix_loudness(stereo, sr, target_db=-14.0)
        # Amplitude darf nicht auf ~0.2 (-14 dB) aufgeblasen werden
        peak = np.max(np.abs(leveled))
        assert peak < 0.01

    def test_level_mix_loudness_deckt_nicht_ausgerichteten_clip_schwanz_ab(self):
        """Der Rest nach dem letzten vollen Fenster darf nicht stumm werden."""
        from hpg_core.transition_renderer import _level_mix_loudness

        sr = 8000
        n_frames = 81040  # 10,13 s: Fenster-/Hop-Laenge laesst 1040 Frames Rest.
        t = np.arange(n_frames, dtype=np.float32) / sr
        mono = (0.2 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
        stereo = np.repeat(mono[:, np.newaxis], 2, axis=1)

        leveled = _level_mix_loudness(stereo, sr, target_db=-14.0)

        tail_rms = float(np.sqrt(np.mean(leveled[-100:] ** 2)))
        assert tail_rms > 0.1


class TestTor1GridRegression:
    """Ausgabephase nach Stretch; Quellvorlauf bleibt in Quellsekunden."""

    @pytest.mark.parametrize("sr", [44100, 48000])
    def test_near_equal_tempos_preserve_planned_entry(self, monkeypatch, sr):
        # A short rounding residual at a late cue must not move B by a beat.
        import hpg_core.transition_renderer as renderer

        spec = _strict_spec(
            target_sr=sr, bpm_a=137.999, bpm_b=138.0, tempo_ratio=138 / 137.999,
            mix_out_sec=257.38609736664756, mix_in_sec=250.43376,
            first_downbeat_a=1.7320315288865982, first_downbeat_b=1.73876,
            downbeat_reliable_a=True, downbeat_reliable_b=True,
        )
        align = renderer._align_beat_phase
        cuts = []

        def observe(a, b, *args, **kwargs):
            aligned = align(a, b, *args, **kwargs)
            cuts.append(len(b) - len(aligned))
            return aligned

        monkeypatch.setattr(renderer, "_align_beat_phase", observe)
        monkeypatch.setattr(renderer, "_load_segment", lambda path, start, duration, sr:
                            np.ones((round(duration * sr), 2), dtype=np.float32))
        monkeypatch.setattr(renderer, "_synchronize_and_verify_kicks", lambda a, b, *args, **kw: b)
        monkeypatch.setattr(renderer.sf, "write", Mock())
        render_transition_clip(spec, "unused.wav")
        assert cuts == [round(240 / spec.bpm_b * sr)]

    @pytest.mark.parametrize("bpm_a,bpm_b,factor,rate", [
        (140.0, 71.0, 2.0, 140.0 / 142.0),
        (71.0, 140.0, 1.0, 71.0 / 70.0),
    ])
    @pytest.mark.parametrize("mix_in", [0.0, 0.2, 10.0])
    @pytest.mark.parametrize("reliable,bar_reliable", [
        (True, True), (True, False), (False, True),
    ])
    def test_stretched_source_and_output_phase_grids(
        self, monkeypatch, bpm_a, bpm_b, factor, rate, mix_in,
        reliable, bar_reliable,
    ):
        loads = []
        seen = {}

        def load(_path, start, duration, sr):
            loads.append((start, duration))
            return np.ones((int(round(duration * sr)), 2), dtype=np.float32)

        def align(a, b, bpm, sr, **kwargs):
            seen.update(kwargs)
            return b[kwargs["lead_frames"]:]

        stretch = Mock(side_effect=lambda audio, sr, rate: audio)
        monkeypatch.setattr("hpg_core.transition_renderer._load_segment", load)
        monkeypatch.setattr("hpg_core.transition_renderer._align_beat_phase", align)
        monkeypatch.setattr(
            "hpg_core.preview_stretch.stretch", stretch
        )
        monkeypatch.setattr(
            "hpg_core.transition_renderer._synchronize_and_verify_kicks",
            lambda _a, b, *_args, **_kwargs: b,
        )
        monkeypatch.setattr("hpg_core.transition_renderer.sf.write", Mock())
        output_grid = 240.0 / bpm_a * factor
        source_grid = output_grid * rate
        spec = _strict_spec(
            bpm_a=bpm_a, bpm_b=bpm_b, tempo_ratio=bpm_b / bpm_a,
            mix_out_sec=0.2, pre_roll_sec=1.0, mix_in_sec=mix_in,
            first_downbeat_a=0.0, first_downbeat_b=0.7,
            downbeat_reliable_a=reliable, downbeat_reliable_b=reliable,
            bar_phase_reliable_a=bar_reliable,
            bar_phase_reliable_b=bar_reliable,
        )

        render_transition_clip(spec, "unused.wav")

        # Vorlauf in Quellzeit. Die Dauer nach dem Einstieg deckt die
        # Phasenkorrektur und die Blende in der gestretchten Ausgabe ab.
        source_lead = min(mix_in, max(240.0 / bpm_a, 240.0 / bpm_b))
        source_start = mix_in - source_lead
        phase_interval = output_grid if reliable and bar_reliable else 60.0 / bpm_a
        reserve = (phase_interval / 2 if mix_in == 0.0 else 0.0) + 15.0 / bpm_a
        source_duration = source_lead + (3.0 + reserve) * max(1.0, rate) + 2.0 / 1000
        assert loads[0][0] == 0.0
        assert loads[1] == pytest.approx((source_start, source_duration))
        assert stretch.call_args.args[1] == 1000
        assert stretch.call_args.args[2] == pytest.approx(rate)
        assert seen["lead_frames"] == round(source_lead / rate * 1000)
        assert seen["bar_grid_frames"] == round(output_grid * 1000)
        assert seen["bar_aligned"] is (reliable and bar_reliable)
        if reliable:
            assert seen["known_first_beat_a"] == pytest.approx(
                output_grid - 0.2
            )
            assert seen["known_first_beat_b"] == pytest.approx(
                ((0.7 - source_start) % source_grid) / rate
            )
        else:
            assert seen["known_first_beat_a"] is None
            assert seen["known_first_beat_b"] is None

    @pytest.mark.parametrize("bpm,grid_seconds", [
        (140.0, 240.0 / 140.0 * 2), (71.0, 240.0 / 71.0),
    ])
    def test_signed_cut_padding_preserves_entry(self, bpm, grid_seconds):
        """Kurzer Vorlauf braucht negativen Cut; Einsatz und Stereobild bleiben."""
        sr = 1000
        lead = 200
        grid = round(grid_seconds * sr)
        b = np.zeros((6000, 2), dtype=np.float32)
        b[lead] = (0.8, 0.4)
        out = _align_beat_phase(
            np.zeros((3000, 2), dtype=np.float32), b, bpm, sr,
            known_first_beat_a=0.0, known_first_beat_b=0.7,
            lead_frames=lead, bar_aligned=True, bar_grid_frames=grid,
        )
        padding = grid - 700
        assert len(out) == len(b) + padding
        assert not np.any(out[:padding])
        np.testing.assert_array_equal(out[padding:], b)


class TestTor1LoudnessEdges:
    """Konstanter Stereogain inklusive Rand und Randumgebung."""

    @pytest.mark.parametrize("frames", [19999, 20000, 20001, 81040])
    @pytest.mark.parametrize("amplitude", [0.0, 0.003, 0.05, 0.2, 0.8])
    def test_constant_stereo_first_last_and_neighborhood(self, frames, amplitude):
        from hpg_core.transition_renderer import _level_mix_loudness

        stereo = np.tile(np.array([amplitude, -amplitude / 2], np.float32), (frames, 1))
        rms = amplitude * np.sqrt(0.625)
        gain = 1.0
        if rms > 10 ** (-32.0 / 20.0):
            gain = 10 ** (np.clip(-14.0 - 20 * np.log10(rms), -8, 8) / 20)
        expected = stereo * gain

        out = _level_mix_loudness(stereo, 8000, target_db=-14.0)

        assert out.dtype == np.float32
        assert out.shape == stereo.shape
        assert np.all(np.isfinite(out))
        # Einzelne Samples verhindern, dass ein RMS-Mittel den Randfehler verdeckt.
        np.testing.assert_allclose(out[[0, -1]], expected[[0, -1]], rtol=2e-6, atol=1e-8)
        np.testing.assert_allclose(out[:100], expected[:100], rtol=2e-6, atol=1e-8)
        np.testing.assert_allclose(out[-100:], expected[-100:], rtol=2e-6, atol=1e-8)
        np.testing.assert_allclose(out, expected, rtol=2e-6, atol=1e-8)


class TestHalfDoubleRate:
    """Half/Double im App-Pfad: `tempo_ratio` ist gesetzt, `strict_beat_sync` an."""

    @staticmethod
    def _mock_audio(monkeypatch):
        segment = np.zeros((8000, 2), dtype=np.float32)
        monkeypatch.setattr(
            "hpg_core.transition_renderer._load_segment",
            lambda *_args, **_kwargs: segment.copy(),
        )

    def _gemessene_rate(self, monkeypatch, spec) -> float:
        self._mock_audio(monkeypatch)
        gesehen = {}

        def _stretch(daten, sr, rate):
            gesehen["rate"] = rate
            return daten

        monkeypatch.setattr(
            "hpg_core.preview_stretch.stretch", _stretch
        )
        monkeypatch.setattr("hpg_core.transition_renderer.sf.write", Mock())
        try:
            render_transition_clip(spec, "unused.wav")
        except BeatSyncError as fehler:
            if "Stretch-Bereichs" in str(fehler):
                raise
            # Spaetere Kick-Synchronisation auf Nullsegmenten -- nicht Gegenstand
            # dieses Tests. Entscheidend ist die Rate, die vorher gemessen wurde.
        return gesehen.get("rate", float("nan"))

    def test_halftime_wird_gar_nicht_erst_gestreckt(self, monkeypatch, caplog):
        """140 -> 70 BPM ist ein vom Scoring unterstuetztes Paar.

        Solange die Rate aus `tempo_ratio` kam, ergab sich 2.0, wurde auf 1.08
        geklemmt und endete als BeatSyncError -- die App konnte diesen
        Uebergang gar nicht als Preview rendern, das Hoertest-Werkzeug schon.

        Bei Rate 1.0 wird `time_stretch` jetzt uebersprungen: der Aufruf waere
        ein voller Phase-Vocoder-Roundtrip und hinterliesse
        Rekonstruktionsartefakte auf Material, das unveraendert bleiben soll.

        Anmerkung: `BPM_HALF_DOUBLE_ENABLED` steuert das SCORING. Der Renderer
        hat mit `bpm_a * 0.04` seine eigene Half/Double-Erkennung und liest die
        Konstante nicht -- dieser Test wird von ihr nicht beeinflusst.
        """
        import logging
        import math

        spec = _strict_spec(bpm_a=140.0, bpm_b=70.0, tempo_ratio=0.5)

        with caplog.at_level(logging.INFO, logger="hpg_core.transition_renderer"):
            rate = self._gemessene_rate(monkeypatch, spec)

        # Kein Aufruf von time_stretch ...
        assert math.isnan(rate)
        # ... und der Beleg, dass der Zweig ueberhaupt erreicht wurde. Ohne
        # ihn waere der Test auch dann gruen, wenn der Render vorher abbricht.
        assert "Kein Time-Stretching noetig" in caplog.text
        # "geclamped" steht wirklich im Log; der Fehlertext dagegen nur in
        # der Exception -- darauf zu pruefen waere eine wirkungslose Zusicherung.
        assert "geclamped" not in caplog.text

    def test_normales_paar_bleibt_unveraendert(self, monkeypatch):
        """Ohne Half/Double muss die Rate exakt bleiben, was sie vorher war."""
        spec = _strict_spec(bpm_a=128.0, bpm_b=124.0, tempo_ratio=124.0 / 128.0)

        assert self._gemessene_rate(monkeypatch, spec) == pytest.approx(128.0 / 124.0)


@pytest.mark.parametrize("bpm_a, bpm_b, relation", [
    (50.0, 24.0, "half"), (50.0, 26.0, "half"),
    (50.0, 96.0, "double"), (50.0, 104.0, "double"),
    (50.0, 23.9, None), (50.0, 104.2, None),
])
def test_half_double_boundary_matches_pair_gate_at_exactly_four_percent(bpm_a, bpm_b, relation):
    """Exakt 4 % Pitchbedarf ist Half/Double wie im Paar-Gate, nicht strikt verworfen."""
    from hpg_core.transition_renderer import _half_double_relation

    assert _half_double_relation(bpm_a, bpm_b) == relation
