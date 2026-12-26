"""Gespeicherte Messwerte müssen in der Anzeige denselben Vertrag erfüllen."""
from types import SimpleNamespace

import pytest

from hpg_core import measurement_panel as panel
from hpg_core.measurement_contract import TEMPO_REASONS, _validate_tempo_diagnostic
from tests.test_deep_features import embedding
from tests.test_native_phrase_integration import native_snapshot


def test_measured_tempo_names_both_models():
    samples = [{"model_id": f"model{i}", "start_s": start, "bpm": 128.}
               for i in (7, 8) for start in (0., 30., 60.)]
    snapshot = SimpleNamespace(rekordbox_bpm=None, track_bpm=128.,
                               tempo_diagnostic=dict(model_samples=samples, model_bpm=128.,
                                                     model_spread=0., refined_bpm=128.,
                                                     status="accepted", reason="accepted"))
    _validate_tempo_diagnostic(snapshot.tempo_diagnostic)
    text = panel._tempo_summary(snapshot)
    assert "Beat-Modell 7@" in text and "Beat-Modell 8@" in text
    assert "Unbekannt" not in text


@pytest.mark.parametrize("code", sorted(TEMPO_REASONS | {"baseline", "model_grid_adopted"}))
def test_all_tempo_codes_are_labelled(code):
    assert panel._code(code) != "Unbekannt"


def test_negative_one_is_a_measured_tempo_difference():
    samples = [{"model_id": f"model{i}", "start_s": start, "bpm": 127. if start == 0 else 128.}
               for i in (7, 8) for start in (0., 30., 60.)]
    decision = dict(status="baseline", reason="candidate_matches_baseline", model_samples=samples,
                    model_bpm=128., model_spread=128/127-1, refined_bpm=None)
    _validate_tempo_diagnostic(decision)
    snapshot = SimpleNamespace(rekordbox_bpm=None, track_bpm=128., tempo_diagnostic=decision)
    assert "Delta zum Median: -1.000 BPM" in panel._tempo_summary(snapshot)


def test_measured_signed_difference_is_not_a_missing_value(qtbot):
    from tests.test_measurement_panel import phase_offset_diagnosis, make, track, cell
    data = phase_offset_diagnosis()
    grid = data["grid"]
    grid.update(status="verified", reason="verified", phase_center_ms=-1.,
                max_phase_error_ms=1., phase_pattern="aligned")
    for window in grid["window_diagnostics"]:
        window.update(phase_error_ms=1., signed_phase_error_ms=-1.)
    panel.validate_measurement_diagnostics(data)
    dialog = make(qtbot, [track(data)])
    assert cell(dialog.window_table, 0, 5) == "-1.000"
    assert "Zentrum Audio minus Grid: -1.000 ms" in dialog.detail_label.text()


def test_phrase_raw_score_is_signed():
    sample = SimpleNamespace(phrase_unit=8, phrase_unit_source="genre_prior",
                             phrase_unit_candidate=16, phrase_unit_score=-1., phrase_unit_margin=0.)
    assert "Rohkorrelation -1.000" in panel._phrase_unit_summary(sample)


@pytest.mark.parametrize("intervals,expected", [
    ([(0., 360.), (362., 542.)], "(<100%)"),
    ([(0., 1.)], "(<1%)"),
    ([(0., 360.), (360., 542.)], "(100%)"),
    ([], "Audioabdeckung unbekannt"),
])
def test_coverage_does_not_round_to_false_extremes(intervals, expected):
    track = SimpleNamespace(duration=542., analysis_mode="rekordbox_fast_tail",
                            analysis_coverage=[dict(start=a, end=b) for a, b in intervals])
    assert expected in panel._analysis_summary(track)


@pytest.mark.parametrize("status", ["audio_estimate", "blocked"])
def test_recognized_bar_status_is_labelled(status):
    track = SimpleNamespace(bar_position_status=status, beatgrid_status="verified")
    assert "Taktposition: Unbekannt" not in panel._status_summary(track, {})
    assert panel._code("model_grid") != "Unbekannt"
    assert panel._code("future_code") == "Unbekannt"


@pytest.mark.parametrize("suffix,valid", [("mp3", True), ("aac", True), ("wav", False)])
def test_embedding_source_tolerance(suffix, valid):
    track = SimpleNamespace(filePath="test."+suffix, duration=58.05, embedding_analysis=embedding())
    text = panel._deep_summary(track)
    assert ("2 Fenster" in text) == valid
    assert ("Klang-Embedding: ungültige" in text) != valid


@pytest.mark.parametrize("confidence,bar,valid", [
    (0., "audio_estimate", False), (1., "audio_estimate", True), (0., "native_candidate", True)])
def test_phrase_summary_matches_grid_contract(confidence, bar, valid):
    track = SimpleNamespace(duration=120., native_phrase_analysis=native_snapshot(),
                            beatgrid_status="verified", downbeat_confidence=confidence,
                            bar_position_status=bar)
    assert ("Native Phrasen: 2 Abschnitte" in panel._deep_summary(track)) == valid
