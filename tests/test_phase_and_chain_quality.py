"""DSP fallback, timing on deck B and replay without a new render."""
from types import SimpleNamespace

import numpy as np
import pytest

from hpg_core import analysis
from hpg_core.candidate_path import _candidate_link_consistent
from hpg_core.downbeat import BeatgridValidation
from hpg_core.models import Track
from hpg_core.playlist_results import TransitionPlan
from hpg_core.verified_playlist import transitions_fit
from tests.test_grid_evidence import FIRST_KICK, SR, _track


def _variable():
    return BeatgridValidation("mismatch", 3, 210., "phasemismatch",
                              phase_pattern="variable_phase")


@pytest.mark.parametrize("shift,expected", [(0., "verified"), (.032, "mismatch")])
def test_independent_attacks_confirm_or_reject_existing_anchor(shift, expected):
    audio = _track(kick_shift=shift)
    verdict = analysis._check_audio_phase_evidence(
        "unused", 150., 120., FIRST_KICK, audio, SR, _variable())
    assert verdict.status == expected
    if expected == "verified":
        assert verdict.max_phase_error_ms <= 6.
        assert len(verdict.window_diagnostics) == 3
        assert all(w.offset_seconds + 16 <= 40 or w.offset_seconds >= 75
                   for w in verdict.window_diagnostics)


@pytest.mark.parametrize("attack_status,bass_status,expected", [
    ("unverifiable", "unverifiable", "attack"),
    ("unverifiable", "verified", "attack"),
    ("verified", "unverifiable", "bass"),
    ("verified", "verified", "bass"),
    ("mismatch", "verified", "baseline"),
    ("verified", "mismatch", "baseline"),
])
def test_phase_diagnosis_preserves_evidence(monkeypatch, attack_status, bass_status, expected):
    baseline = _variable()
    bass = BeatgridValidation(bass_status, 3, 1., "bass")
    attack = BeatgridValidation(attack_status, 3, 2., "attack")

    def validate(*args, phase_method=None, **kwargs):
        return attack if phase_method == "native_attack_v1" else bass

    monkeypatch.setattr(analysis, "validate_beatgrid_windows", validate)
    result = analysis._check_audio_phase_evidence(
        "unused", 150., 120., FIRST_KICK, _track(kick_shift=0.), SR, baseline)
    assert result is {"attack": attack, "bass": bass, "baseline": baseline}[expected]


def test_no_kicks_no_claim_of_correct_phase():
    result = analysis._check_audio_phase_evidence(
        "unused", 150., 120., FIRST_KICK, np.zeros(150 * SR), SR, _variable())
    assert (result.status, result.windows_checked, result.max_phase_error_ms) == (
        "unverifiable", 0, -1.)


@pytest.mark.parametrize("status,pattern", [
    ("verified", "aligned"), ("mismatch", "consistent_offset"),
    ("unsupported", "unknown"), ("unverifiable", "unknown"),
])
def test_no_retry_of_verified_or_systematically_displaced_grid(status, pattern):
    original = BeatgridValidation(status, 3, 2., phase_pattern=pattern)
    assert analysis._check_audio_phase_evidence(
        "unused", 150., 120., FIRST_KICK, None, SR, original) is original


@pytest.mark.parametrize("source,target,earliest_exit", [
    (124., 125., 121.44),
    (140., 138., 60. + 128 * 60 / 138),
])
def test_32_bar_blend_ends_on_middle_source_clock(source, target, earliest_exit):
    middle = Track("b.wav", "b", bpm=target, phrase_unit=8, phrase_unit_source="configured")
    previous = SimpleNamespace(t_in=60., overlap_sec=32 * 240 / source, bpm_relation="direct")

    def fits(exit_time):
        return _candidate_link_consistent(previous, SimpleNamespace(t_out=exit_time), middle, source)

    assert fits(earliest_exit)
    assert not fits(earliest_exit - .001)
    assert fits(previous.t_in + previous.overlap_sec) == (source < target)


@pytest.mark.parametrize("source,relation,exit_time,ok", [
    (120., "direct", 55., False),  # Two phrases have elapsed but the blend is active.
    (120., "direct", 70., True),
    (123., "direct", 70., False),
    (123., "direct", 71.5, True),
    (117., "direct", 68.5, True),
    (61.5, "double", 70., False),
    (246., "half", 71.5, True),
])
def test_blend_end_on_middle_track_includes_source_rate(source, relation, exit_time, ok):
    middle = Track("b.wav", "b", bpm=120., phrase_unit=8, phrase_unit_source="configured")
    prev = SimpleNamespace(t_in=10., overlap_sec=60., bpm_relation=relation)
    assert _candidate_link_consistent(
        prev, SimpleNamespace(t_out=exit_time), middle, source) is ok

    def edge(start):
        plan = TransitionPlan(start, 10., start, start + 60., 60., "blend")
        return SimpleNamespace(plan=plan, compatibility_score=99)

    result = SimpleNamespace(tracks=(Track("a.wav", "a", bpm=source), middle, middle),
                             recommendations=(edge(200.), edge(exit_time)))
    assert transitions_fit(result) is ok


def test_stop_resets_position_without_unloading_preview(qtbot, monkeypatch):
    import main
    import hpg_core.ui.preview_widgets as preview_widgets
    transition = SimpleNamespace(
        from_track=Track("a.wav", "a"), to_track=Track("b.wav", "b"),
        plan=SimpleNamespace(mix_out_a=40., mix_in_b=0., overlap=8.),
        transition_type="blend",
    )
    panel = main.MixTipsPanel()
    qtbot.addWidget(panel)
    widget = main.TransitionPreviewWidget(0, transition, panel)
    assert not widget._stop_btn.isEnabled()
    calls = []
    widget._player = SimpleNamespace(duration=lambda: 90000)
    # Stopp laeuft ueber den GIL-freien Helfer; die Quelle bleibt geladen.
    monkeypatch.setattr(preview_widgets, "stop_player", lambda player: calls.append("stop"))
    monkeypatch.setattr(preview_widgets, "release_player_source", lambda player: calls.append("unload"))
    widget._on_state_changed(main.QMediaPlayer.PlaybackState.PausedState)
    widget._on_position_changed(32000)
    widget._stop_btn.click()
    assert calls == ["stop"]
    assert widget._slider.value() == 0
    assert widget._time_label.text() == "0:00 / 1:30"
