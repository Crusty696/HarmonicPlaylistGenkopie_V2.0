"""Mixkarte gegen die Messwerte des aktiven Plans prüfen, ohne Audiozugriff."""
import pytest
from PyQt6.QtWidgets import QLabel

from hpg_core import pair_candidates as pc, playlist as pl
from hpg_core.dj_brain import _energy_advice, _gain_advice
from hpg_core.playlist_results import PlaylistGenerationResult
from tests.test_pair_candidates import _grid, _track_mit_kandidaten, _voll
from tests.test_playlist_generation_result import _candidate, _track


@pytest.fixture(params=["real", "minimal"])
def card(request, qtbot, monkeypatch):
    from main import MixTipsPanel

    out, entry = round(6 * _grid(), 3), round(3 * _grid(), 3)
    if request.param == "real":
        a = _track_mit_kandidaten("a.wav", outs=[_voll(out, energy_lokal=72, lufs_lokal=-10.)])
        b = _track_mit_kandidaten("b.wav", ins=[_voll(entry, energy_lokal=62, lufs_lokal=-9.)])
    else:
        a, b = _track("a.wav"), _track("b.wav")
        candidate = _candidate(out, entry)
        candidate.overlap_sec = candidate.blend_bars * 240 / a.bpm
        candidate.out_a.energy_lokal, candidate.in_b.energy_lokal = 72, 62
        monkeypatch.setattr(pc, "rank_pair_candidates", lambda *args, **kw: [candidate])
    a.energy, b.energy = 40, 75
    a.lufs, b.lufs = -8., -11.
    for track in (a, b):
        track.keyNote, track.keyMode = "A", "Minor"
    result = pl.generate_playlist_result([a, b], "Warm-Up", candidate_choice_snapshot={})
    assert isinstance(result, PlaylistGenerationResult) and result.all_transitions_planned
    assert result.tracks == (a, b)
    rec = result.recommendations[0]
    assert (rec.plan.mix_out_a, rec.plan.mix_in_b) == (out, entry)
    assert rec.active_candidate_key == result.boundaries[0].selected.key
    assert rec.energy_delta == result.metrics[0].energy_delta == -10
    assert result.metrics[0].lufs_delta == 1
    panel = MixTipsPanel()
    qtbot.addWidget(panel)
    panel.set_recommendations(pl.legacy_transition_recommendations(result), result.tracks)
    panel.select_transition(0)
    labels = panel._detail_cards[0].findChildren(QLabel)
    text = "\n".join(label.text() for label in labels)
    assert "Energie -10" in text
    assert "Tonart:" in text and "Übergang:" in text
    return rec.notes, text


def test_energy_advice_matches_active_plan(card):
    notes, text = card
    assert _energy_advice(40, 75) not in text, text
    assert _energy_advice(72, 62) in notes and _energy_advice(72, 62) in text


def test_gain_advice_matches_active_plan(card):
    notes, text = card
    assert _gain_advice(-8., -11.) not in text, text
    assert _gain_advice(-10., -9.) in notes and _gain_advice(-10., -9.) in text


def test_energy_warning_matches_active_plan(card):
    notes, text = card
    assert "Grosser Energie-Sprung (35)" not in notes and "Grosser Energie-Sprung (35)" not in text


def test_loudness_warning_matches_active_plan(card):
    notes, text = card
    assert "Lautheits-Sprung 3.0 dB" not in notes and "Lautheits-Sprung 3.0 dB" not in text


def test_matching_local_and_global_values_keep_real_advice():
    a = _track_mit_kandidaten("a.wav", outs=[_voll(round(6 * _grid(), 3), energy_lokal=72,
                                                  lufs_lokal=-10.)])
    b = _track_mit_kandidaten("b.wav", ins=[_voll(round(3 * _grid(), 3), energy_lokal=62,
                                                 lufs_lokal=-9.)])
    a.energy, b.energy = 72, 62
    a.lufs, b.lufs = -10., -9.
    result = pl.generate_playlist_result([a, b], "Warm-Up", candidate_choice_snapshot={})
    assert result.all_transitions_planned
    notes = result.recommendations[0].notes
    assert _energy_advice(72, 62) in notes and "Diff -10" in notes
    assert _gain_advice(-10., -9.) in notes and "Track B Gain 1.0 dB runter" in notes
    assert "Lautheits-Sprung" not in notes and "Grosser Energie-Sprung" not in notes
