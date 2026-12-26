import math
from pathlib import Path

import pytest

from hpg_core import candidate_choices, candidate_preferences, tolerances
from hpg_core.dj_brain import _bpm_advice
from hpg_core.playlist_results import _freeze_choice_snapshot, _thaw_choice_snapshot


def test_choice_snapshot_preserves_decomposed_path():
    key = candidate_choices.schluessel("Cafe\u0301.mp3", "other.mp3")
    choices = {key: {"t_out": 20.0}}
    assert _thaw_choice_snapshot(_freeze_choice_snapshot(choices)) == choices


def test_candidate_preferences_reject_oversized_integer():
    weights = dict.fromkeys(candidate_preferences.GEWICHT_SCHLUESSEL, 0.0)
    weights[next(iter(weights))] = 10**309
    assert candidate_preferences._gueltige_gewichte(weights) is None


def test_tolerances_reject_oversized_integer():
    assert not tolerances._gueltiges_gewicht(10**309)


def test_tolerances_publish_matching_deleted_payload_with_locked_marker(monkeypatch, tmp_path):
    path = tmp_path / "tolerances.json"
    marker = tolerances._loeschmarke_pfad(path)
    payload = {"Techno": {"bpm_weight": 0.2}}
    tolerances._schreibe_override_atomar(path, payload)
    tolerances._schreibe_loeschmarke_atomar(path, tolerances._digest(path.read_bytes()))
    assert tolerances._lies_override_bytes(path) is None
    unlink = Path.unlink

    def locked_unlink(self, *args, **kwargs):
        if self == marker:
            raise PermissionError("marker locked")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked_unlink)
    tolerances._schreibe_override_atomar(path, payload)
    assert tolerances._lies_override(path) == payload


def test_partial_lufs_record_preserves_measurement(tmp_path):
    from hpg_core import caching, playlist, saved_set
    from hpg_core.models import Track

    track = Track(
        "partial.wav", "partial.wav", bpm=120.0, duration=60.0,
        analysis_mode="librosa_full_or_tail",
        analysis_coverage=[{"start": 0.0, "end": 60.0}], outro_covered=True,
        lufs_status="partial", lufs=-14.0, lufs_coverage_seconds=30.0,
        lufs_channels=2, lufs_sample_rate=48000,
    )
    cached = caching.dict_to_track(caching.track_to_dict(track))
    path = tmp_path / "partial.hpgset"
    result = playlist.generate_playlist_result([track], "Harmonic Flow",
                                               candidate_choice_snapshot={})
    saved_set.save_result(path, result)
    [restored] = saved_set.load_result(path).tracks
    for item in (cached, restored):
        assert (item.lufs_status, item.lufs, item.lufs_coverage_seconds,
                item.lufs_channels, item.lufs_sample_rate) == ("partial", -14.0, 30.0, 2, 48000)


@pytest.mark.parametrize(("incoming", "direction"), [(138.0, "rauf"), (142.0, "runter")])
def test_direct_bpm_advice_adjusts_incoming_deck(incoming, direction):
    advice = _bpm_advice(140.0, incoming)
    assert "Deck B" in advice
    assert f"{math.fabs(140.0 / incoming - 1.0) * 100:.1f}% {direction}" in advice


def test_completed_run_accepts_loader_weight_rounding():
    from hpg_core import playlist

    context = playlist.resolve_run_scoring_context("Harmonic Flow", {})
    pair = context["candidate_tolerances_by_genre"]["Techno"]
    track = context["track_tolerances_by_genre"]["Techno"]
    pair_key = candidate_preferences.GEWICHT_SCHLUESSEL[0]
    track_key = next(key for key, value in track.items()
                     if key in tolerances.TRACK_GEWICHT_SCHLUESSEL and value > 0.0)
    pair[pair_key] -= 5e-7
    track[track_key] -= 5e-7
    result = playlist._complete_run_scoring_context("Harmonic Flow", {}, context)
    assert result["candidate_tolerances_by_genre"]["Techno"][pair_key] == pair[pair_key]
    assert result["track_tolerances_by_genre"]["Techno"][track_key] == track[track_key]


def test_playlist_sorting_cache_belongs_to_one_context(monkeypatch):
    from contextvars import Context
    from hpg_core import playlist
    from hpg_core.models import Track

    tracks = [Track(f"{name}.wav", name, bpm=120.0) for name in ("one", "two")]
    calls = []
    monkeypatch.setattr(playlist, "_calculate_compatibility_inner",
                        lambda *args, **kwargs: calls.append(args) or 90)

    def sort(items, **kwargs):
        playlist.calculate_compatibility(*items, 2.0)
        playlist.calculate_compatibility(*items, 2.0)
        Context().run(playlist.calculate_compatibility, *items, 2.0)
        return items

    monkeypatch.setitem(playlist.STRATEGIES, "Harmonic Flow", sort)
    playlist.generate_playlist_result(tracks, "Harmonic Flow", candidate_choice_snapshot={})
    assert len(calls) == 2


def test_verified_set_reports_source_decoder_error_separately(monkeypatch, tmp_path):
    from hpg_core import transition_renderer, verified_playlist
    from hpg_core.ai_models import native_audio_reader

    def broken_decoder(*args, **kwargs):
        raise native_audio_reader.NativeContractError("source cannot be decoded")

    monkeypatch.setattr(native_audio_reader, "NativeAudioStream", broken_decoder)
    monkeypatch.setattr(verified_playlist.TransitionClipSpec, "from_plan",
                        lambda *args: None)

    def render(spec, destination):
        transition_renderer._load_segment("damaged.wav", 0.0, 1.0, 44100)

    # Die Suche muss eine defekte Datei von einem ungeeigneten Mixpunkt unterscheiden.
    with pytest.raises(transition_renderer.TransitionSourceError, match=r"damaged\.wav.*source cannot be decoded") as error:
        verified_playlist._renders_audibly(render, tmp_path / "clip.wav", None, None, None)
    assert isinstance(error.value.__cause__, native_audio_reader.NativeContractError)


def test_accelerated_incoming_audio_fills_the_requested_post_roll(monkeypatch):
    import numpy as np
    from hpg_core import transition_renderer as renderer

    sample_rate = 44100
    monkeypatch.setattr(renderer, "_load_segment",
                        lambda path, start, duration, sr: np.full((round(duration * sr), 2), 0.2))
    monkeypatch.setattr(renderer, "_align_beat_phase",
                        lambda a, b, bpm, sr, **kw: b[kw["lead_frames"]:])
    monkeypatch.setattr("hpg_core.preview_stretch.stretch",
                        lambda audio, sr, rate: audio[:round(len(audio) / rate)])
    written = []
    monkeypatch.setattr(renderer.sf, "write", lambda path, audio, **kwargs: written.append(audio))
    spec = renderer.TransitionClipSpec(
        track_a_path="a.wav", track_b_path="b.wav", mix_out_sec=20.0, mix_in_sec=10.0,
        crossfade_sec=32.0, pre_roll_sec=0.0, post_roll_sec=30.0, target_sr=sample_rate,
        bpm_a=140.0, bpm_b=138.0, tempo_ratio=138.0 / 140.0, normalize_rms=False,
    )
    renderer.render_transition_clip(spec, "synthetic.wav")
    assert len(written[0]) == 62 * sample_rate
    assert written[0][-1, 0] > 0.1


@pytest.mark.parametrize("value", ["invalid", "-inf", "inf", "nan", "-1", "0"])
def test_invalid_timeout_names_the_setting(monkeypatch, value):
    from hpg_core.config import analysis_timeout_seconds

    monkeypatch.setenv("HPG_ANALYSIS_TIMEOUT", value)
    with pytest.raises(ValueError, match="HPG_ANALYSIS_TIMEOUT"):
        analysis_timeout_seconds()


def test_set_timing_does_not_drop_an_exact_second():
    from hpg_core.models import Track
    from hpg_core.set_timeline import compute_set_timeline, get_set_timing_summary

    timeline = compute_set_timeline([Track("track.wav", "track", duration=123.0)])
    assert get_set_timing_summary(timeline)["total_time"] == "2:03"


def test_small_parallel_batch_respects_single_cpu(monkeypatch):
    from hpg_core import parallel_analyzer

    monkeypatch.setattr(parallel_analyzer.config, "PARALLEL_MAX_WORKERS", None)
    monkeypatch.setattr(parallel_analyzer.mp, "cpu_count", lambda: 1)
    assert parallel_analyzer.get_optimal_worker_count(8) == 1


def test_invalid_easy_bpm_passes_through_to_raw_tags(monkeypatch):
    from types import SimpleNamespace
    from hpg_core import analysis

    def read(path, easy=False):
        return ({"bpm": ["invalid"], "tempo": ["invalid"]}
                if easy else {"TBPM": SimpleNamespace(text=["137"])})

    monkeypatch.setattr(analysis.mutagen, "File", read)
    assert analysis.extract_bpm_from_tags("synthetic.mp3") == 137.0


def test_subsecond_beatgrid_is_unverifiable():
    from hpg_core.analysis import _validate_track_beatgrid

    result = _validate_track_beatgrid("short.wav", 0.8, 120.0, 0.0)
    assert result.status == "unverifiable"


@pytest.mark.filterwarnings("ignore:.*found in sys.modules.*:RuntimeWarning")
def test_renderer_smoke_test_leaves_shared_temp_names_alone(monkeypatch, tmp_path):
    import runpy
    from hpg_core import transition_renderer

    shared_file = tmp_path / "hpg_test_track_a.wav"
    shared_file.write_bytes(b"existing clip")
    monkeypatch.setattr(transition_renderer.tempfile, "tempdir", str(tmp_path))
    destinations = []

    def failed_write(path, *args, **kwargs):
        destinations.append(Path(path))
        Path(path).write_bytes(b"partial output")
        raise OSError("simulated smoke-test interruption")

    monkeypatch.setattr(transition_renderer.sf, "write", failed_write)
    with pytest.raises(OSError, match="smoke-test interruption"):
        runpy.run_module(transition_renderer.__name__, run_name="__main__")
    assert shared_file.read_bytes() == b"existing clip"
    [destination] = destinations
    assert destination.parent.parent == tmp_path
    assert not destination.parent.exists()
