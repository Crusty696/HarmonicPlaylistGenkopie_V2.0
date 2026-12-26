"""Lokale Energie- und Gain-Hinweise ohne Audio, Ranking- oder DJ-Attrappen."""
import pytest

from hpg_core import pair_candidates as pc, playlist as pl
from hpg_core.dj_brain import generate_dj_recommendation
from hpg_core.transition_notes import bind_candidate_recommendation, format_dj_notes
from tests.test_pair_candidates import _grid, _track_mit_kandidaten, _voll


def _pair():
    out = _voll(round(6 * _grid(), 3), energy_lokal=40, lufs_lokal=-8.0)
    entry = _voll(round(3 * _grid(), 3), energy_lokal=75, lufs_lokal=-11.0)
    a = _track_mit_kandidaten("a.wav", outs=[out])
    b = _track_mit_kandidaten("b.wav", ins=[entry])
    for track in (a, b):
        track.keyNote, track.keyMode = "A", "Minor"
        track.energy, track.lufs = 60, -10.0
    return a, b


@pytest.mark.parametrize("path", ["snapshot", "legacy"])
def test_strong_local_warnings_despite_equal_track_values(path):
    a, b = _pair()
    if path == "snapshot":
        result = pl.generate_playlist_result([a, b], "Warm-Up", candidate_choice_snapshot={})
        assert result.tracks == (a, b) and result.all_transitions_planned
        rec, = result.recommendations
        assert rec.active_candidate_key == result.boundaries[0].selected.key
    else:
        rec, = pl.compute_transition_recommendations([a, b])
    assert rec.energy_delta == 35
    assert "Diff +35" in rec.notes and "Track B Gain 3.0 dB rauf" in rec.notes
    assert rec.notes.count("Grosser Energie-Sprung (35)") == 1
    assert rec.notes.count("Lautheits-Sprung 3.0 dB (-8.0 vs -11.0 LUFS)") == 1
    assert "Diff +0" not in rec.notes and "Pegel passt" not in rec.notes


@pytest.mark.parametrize("side", ["out_a", "in_b"])
@pytest.mark.parametrize("field", ["energy_lokal", "lufs_lokal"])
@pytest.mark.parametrize("value", [None, float("nan"), float("inf"), -float("inf")])
def test_invalid_window_removes_only_affected_global_advice(side, field, value):
    a, b = _pair()
    a.energy, b.energy = 80, 60
    a.lufs, b.lufs = -13.0, -9.0
    candidate = pc.build_pair_candidates(a, b)[0]
    dj = generate_dj_recommendation(a, b, mix_points=(candidate.t_out, candidate.t_in))
    before = "\n".join(format_dj_notes(dj))
    assert "Deutlicher Energie-Shift" in before and "Lautheits-Sprung 4.0 dB" in before
    assert "Diff -20" in before and "Track B Gain 4.0 dB runter" in before
    setattr(getattr(candidate, side), field, value)
    bind_candidate_recommendation(dj, a, b, candidate, dj.transition_type)
    notes = "\n".join(format_dj_notes(dj))
    assert "Deutlicher Energie-Shift" not in notes and "Lautheits-Sprung 4.0 dB" not in notes
    if field == "energy_lokal":
        assert dj.energy_advice == "" and "Energie:" not in notes
        assert "Grosser Energie-Sprung" not in notes
        assert "Track B Gain 3.0 dB rauf" in notes and "Lautheits-Sprung 3.0 dB" in notes
    else:
        assert dj.gain_advice == "" and "Gain:" not in notes
        assert "Lautheits-Sprung" not in notes
        assert "Diff +35" in notes and "Grosser Energie-Sprung (35)" in notes


@pytest.mark.parametrize("side", ["out", "in"])
@pytest.mark.parametrize("field", ["energy_lokal", "lufs_lokal"])
@pytest.mark.parametrize("value", [None, float("nan"), float("inf"), -float("inf")])
def test_invalid_window_cannot_produce_a_plan_on_either_path(side, field, value):
    a, b = _pair()
    window = a.mix_out_candidates[0] if side == "out" else b.mix_in_candidates[0]
    window[field] = value
    assert pl.compute_transition_recommendations([a, b]) == []
    result = pl.generate_playlist_result([a, b], "Warm-Up", candidate_choice_snapshot={})
    assert not result.all_transitions_planned
    rec, = result.recommendations
    assert rec.plan is None and rec.active_candidate_key is None
    assert "Energie:" not in rec.notes and "Gain:" not in rec.notes
