"""Befunde 6, 7 und 10 der Prüfung vom 24.12.2026: kurze Reserveblende und Nachweis."""
from contextlib import nullcontext

import pytest

from hpg_core import pair_candidates, verified_playlist as verified
from hpg_core.config import MIN_TRANSITION_BARS
from hpg_core.playlist import resolve_run_scoring_context
from tests.test_pair_candidates import _grid, _track_mit_kandidaten, _voll


def _short_only(monkeypatch):
    """Nur die kurze Reserve besteht die Audioprüfung."""
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_renders_audibly", lambda render, clip, plan, first, second:
                        plan.overlap <= MIN_TRANSITION_BARS * 240 / first.bpm + 1e-6)


def _tracks(names):
    entry, leave = round(3 * _grid(), 3), round(5 * _grid(), 3)
    tracks = []
    for name in names:
        track = _track_mit_kandidaten(f"{name}.mp3", outs=[_voll(leave)], ins=[_voll(entry)])
        track.fileName = name
        track.phrases = [dict(start_s=0., end_s=track.duration, label="Chorus", mood=1)]
        track.phrase_grid = [0., entry, leave]
        track.beatgrid_source = "rekordbox"
        tracks.append(track)
    return tracks


def _generate(tracks, length, **options):
    return verified.generate_verified_set(
        tracks, length, 2., resolve_run_scoring_context("Harmonic Flow", {}), {}, None,
        preferred=tracks[:length], **options)


@pytest.mark.parametrize("action, index", [("insert", 1), ("reorder", 1), ("replace", 1)])
def test_repair_keeps_a_checked_short_blend_before_the_change(monkeypatch, action, index):
    _short_only(monkeypatch)
    tracks = _tracks("abcd")
    base = _generate(tracks, 3)
    short = base.recommendations[0].plan
    assert short.overlap == pytest.approx(MIN_TRANSITION_BARS * 240 / tracks[0].bpm)
    changed = verified.propose_transition_repair(base, index, action, tracks, verify_audio=True)
    assert changed.recommendations[0].plan == short
    assert verified.transitions_fit(changed)
    assert all(rec.plan.overlap <= short.overlap + 1e-6 for rec in changed.recommendations)


def test_latest_exit_knows_the_short_blend(monkeypatch):
    first = _tracks("a")[0]
    leave = first.mix_out_candidates[0]["t"] if isinstance(first.mix_out_candidates[0], dict) else first.mix_out_candidates[0].t
    short = MIN_TRANSITION_BARS * 240 / first.bpm
    # In den Mischbereich passt nur die kurze Reserve.
    monkeypatch.setattr(pair_candidates, "_within_mix_region",
                        lambda regions, start, end: end <= leave + short + .01)
    assert MIN_TRANSITION_BARS not in pair_candidates.blend_bars_options(
        first, pair_candidates.MixCandidate.from_dict(first.mix_out_candidates[0])
        if isinstance(first.mix_out_candidates[0], dict) else first.mix_out_candidates[0], "direct")
    assert verified._latest_usable_exit(first, None) == leave


def test_single_title_is_not_reported_as_confirmed():
    summary = verified.audio_evidence_summary([], 0)
    assert summary["fully_confirmed"] is False
    assert summary["technically_confirmed"] is False
