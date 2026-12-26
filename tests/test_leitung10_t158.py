"""Einzelwerte der Qualitätsansicht unterscheiden fehlende und echte Nullwerte."""
import pytest

import main
from hpg_core.playlist import calculate_playlist_quality, compute_adjacent_transition_metrics
from tests.fixtures.track_factories import make_track


@pytest.fixture
def panel(qtbot):
    widget = main.AnalyticsPanel()
    qtbot.addWidget(widget)
    return widget


def test_single_track_clears_previous_averages_without_changing_scores(panel):
    track = make_track(filePath="solo.wav", bpm=128.)
    quality = calculate_playlist_quality([track], bpm_tolerance=2.)
    original = quality.copy()
    panel.set_analytics(dict(quality, avg_harmonic_score=65., avg_energy_jump=8., avg_bpm_jump=1.5))
    assert panel._facts["avg_harmonic_score"].text() == "65,0/100"
    panel.set_analytics(quality, [track])
    panel.refresh_theme()
    assert {label.text() for label in panel._facts.values()} == {"Nicht vorhanden"}
    assert quality == original
    for key, (bar, _) in panel._meter_values.items():
        assert bar.value() == round(original[key] * 1000)


def test_measured_zero_jumps_stay_numeric(panel):
    tracks = [make_track(filePath=name, bpm=128., energy=45) for name in ("a.wav", "b.wav")]
    tracks[0].mix_out_candidates[0].energy_lokal = 45
    tracks[1].mix_in_candidates[0].energy_lokal = 45
    metrics = compute_adjacent_transition_metrics(tracks, bpm_tolerance=2.)
    assert metrics[0].energy_delta == 0
    quality = calculate_playlist_quality(tracks, bpm_tolerance=2., transition_metrics=metrics)
    assert quality["avg_energy_jump"] == quality["avg_bpm_jump"] == 0
    panel.set_analytics(quality, tracks, bpm_tolerance=2.)
    assert panel._facts["avg_energy_jump"].text() == "0,0"
    assert panel._facts["avg_bpm_jump"].text() == "0,0"


def test_missing_and_zero_in_same_report(panel):
    panel.set_analytics({"overall_score": 0.5, "avg_harmonic_score": 0, "avg_energy_jump": None})
    assert panel._facts["avg_harmonic_score"].text() == "0,0/100"
    assert panel._facts["avg_energy_jump"].text() == "Nicht vorhanden"
    assert panel._facts["avg_bpm_jump"].text() == "Nicht vorhanden"
