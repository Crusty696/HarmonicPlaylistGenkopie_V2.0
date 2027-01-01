"""Diagnosevertrag mit RAM-Signalen; keine Originalmusik oder Datenbanken."""

import json
from dataclasses import FrozenInstanceError, asdict
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from hpg_core import downbeat


def test_audio_confirmation_requires_both_models_at_three_disjoint_starts():
  from copy import deepcopy
  from hpg_core.measurement_contract import _validate_bar_audio_confirmation

  valid = dict(
      status="audio_confirmed", reason="measured", expected_anchor_s=0.75, final_grid_status="verified",
      windows=[dict(model_id=model, start_s=start, status="confirmed", reason="measured",
                    anchor_s=start + .75, confidence=.9, phase_error_ms=6.)
               for model in ("model7", "model8") for start in (34.24, 2.24, 18.24)])
  _validate_bar_audio_confirmation(valid)
  for models, starts, phase in [
      ("777777", (0, 16, 32, 48, 64, 80), 1.),
      ("777888", (0, 16, 32, 0, 16, 48), 1.),
      ("777888", (0, 16, 32, 0, 16, 16), 1.),
      ("777888", (0, 15.999, 32, 0, 15.999, 32), 1.),
      ("777888", (0, 16, 32, 0, 16, 32), 6.1),
  ]:
    invalid = deepcopy(valid)
    for row, model, start in zip(invalid["windows"], models, starts, strict=True):
      row.update(model_id="model" + model, start_s=start, anchor_s=start + .75, phase_error_ms=phase)
    with pytest.raises(ValueError):
      _validate_bar_audio_confirmation(invalid)


def _controlled_estimator(monkeypatch):
  # Kontrollierte DSP-Ausgaben machen den ausgefuehrten Zweig eindeutig.
  tracker = Mock(return_value=(120.0, np.arange(32)))
  onset = Mock(return_value=np.arange(34, dtype=float))
  chroma = Mock(return_value=np.ones((12, 34)))
  fold = Mock(return_value=(0.1, 0.8))
  # Keine verzögerten DSP-Importe beim Einrichten der Testattrappen.
  monkeypatch.setattr(downbeat, "librosa", SimpleNamespace(
    beat=SimpleNamespace(beat_track=tracker),
    onset=SimpleNamespace(onset_strength=onset),
    feature=SimpleNamespace(chroma_stft=chroma),
    frames_to_time=lambda frames, **kw: frames * 0.5,
    time_to_frames=lambda times, **kw: np.floor(np.asarray(times) / 0.5).astype(int),
  ))
  monkeypatch.setattr(downbeat, "_beat_phase_from_fold", fold)
  monkeypatch.setattr(downbeat, "_bar_phase_confidence", lambda votes: 0.8)
  return tracker, onset, chroma, fold


def test_validation_legacy_constructor_defaults():
  result = downbeat.BeatgridValidation("verified", 3, 2.0)
  assert result.reason is None
  assert result.window_diagnostics == ()


def test_grid_diagnostics_immutable_json_and_same_legacy_values(monkeypatch):
  fold = Mock(return_value=(0.0, 0.8))
  monkeypatch.setattr(downbeat, "_beat_phase_from_fold", fold)
  windows = [(offset, np.ones(100)) for offset in (0.0, 30.0, 60.0)]
  legacy = downbeat.validate_beatgrid_windows(windows, 1024, 120.0, anchor=0.0)
  fold.reset_mock()
  result = downbeat.validate_beatgrid_windows(
    windows, 1024, 120.0, anchor=0.0, collect_diagnostics=True,
  )
  assert (result.status, result.windows_checked, result.max_phase_error_ms) == (
    legacy.status, legacy.windows_checked, legacy.max_phase_error_ms,
  )
  assert (result.status, result.windows_checked, result.max_phase_error_ms) == ("verified", 3, 0.0)
  assert result.reason == "verified"
  assert isinstance(result.window_diagnostics, tuple)
  assert len(result.window_diagnostics) == 3
  assert fold.call_count == 3
  first = result.window_diagnostics[0]
  assert first.offset_seconds == 0.0
  assert first.phase_seconds == 0.0
  assert first.fold_lock == 0.8
  assert first.phase_error_ms == 0.0
  assert first.reason == "measured"
  with pytest.raises(FrozenInstanceError):
    first.reason = "changed"
  raw = json.loads(json.dumps(asdict(result), allow_nan=False))
  assert raw["window_diagnostics"][0]["reason"] == "measured"


def test_signed_offset_persists_in_v3_and_legacy_v1_v2_still_validate(monkeypatch):
  from copy import deepcopy
  from hpg_core.measurement_contract import (
    measurement_snapshot, validate_measurement_diagnostics,
  )

  fold = Mock(return_value=(0.02, 0.8))
  monkeypatch.setattr(downbeat, "_beat_phase_from_fold", fold)
  grid = downbeat.validate_beatgrid_windows(
    [(offset, np.ones(100)) for offset in (0.0, 30.0, 60.0)],
    1024, 120.0, anchor=0.0, collect_diagnostics=True,
  )
  snapshot = measurement_snapshot(
    {"reason": "fewbeats", "stage": "trim"}, grid,
    anchor_decision={
      "source": "audio", "method": "dsp", "anchor_s": 0.0,
      "confidence": 0.5, "reference": None,
      "bar_position_comparison": {
        "status": "unknown", "reason": "reference_not_verified",
        "rotation_beats": None, "windows": [],
        "audio_confirmation": {
          "status": "unknown", "reason": "not_attempted",
          "expected_anchor_s": None, "final_grid_status": "unknown", "windows": [],
        },
      },
      "neural": {"reason": "baseline_preferred", "transient": False,
                 "windows": [], "candidate_anchor_s": None},
    },
  )

  assert snapshot["version"] == 5
  assert snapshot["grid"]["phase_pattern"] == "consistent_offset"
  assert snapshot["grid"]["phase_center_ms"] == pytest.approx(20.0)
  assert [window["signed_phase_error_ms"] for window in snapshot["grid"]["window_diagnostics"]] == pytest.approx([20.0] * 3)
  validate_measurement_diagnostics(snapshot)

  legacy_grid = deepcopy(snapshot["grid"])
  legacy_grid.pop("phase_pattern")
  legacy_grid.pop("phase_center_ms")
  for window in legacy_grid["window_diagnostics"]:
    window.pop("signed_phase_error_ms")
  legacy_base = {
    "version": 1, "downbeat": deepcopy(snapshot["downbeat"]),
    "grid": legacy_grid,
  }
  validate_measurement_diagnostics(legacy_base)
  legacy_anchor = deepcopy(snapshot["anchor"])
  legacy_anchor.pop("bar_position_comparison")
  legacy_v2 = dict(legacy_base, version=2, anchor=legacy_anchor)
  validate_measurement_diagnostics(legacy_v2)
  legacy_v3 = dict(snapshot, version=3)
  legacy_v3["anchor"] = deepcopy(snapshot["anchor"])
  legacy_v3["anchor"].pop("bar_position_comparison")
  validate_measurement_diagnostics(legacy_v3)


@pytest.mark.parametrize("status,reason,valid", [
  ("disabled", "disabled", True),
  ("unavailable", "native_unavailable", True),
  ("rejected", "grid_unverified", True),
  ("accepted", "verified", False),  # Das gemessene Raster widerspricht dem Status.
  ("rejected", "verified", False),
  ("disabled", "unknown", False),
])
def test_v8_native_status_matches_reason_and_grid(status, reason, valid):
  from hpg_core.measurement_contract import measurement_snapshot

  def snapshot():
    return measurement_snapshot(
      {"reason": "fewbeats", "stage": "trim"},
      downbeat.BeatgridValidation("mismatch", 3, 16.3, "phasemismatch", phase_pattern="variable_phase"),
      phrase_unit_diagnostic=dict(unit=None, source="unknown", candidate=None,
                                  raw_score=None, ranking_margin=None),
      native_grid_diagnostic=dict(status=status, reason=reason),
    )

  if valid:
    assert snapshot()["version"] == 8
  else:
    with pytest.raises(ValueError, match="Diagnosevertrag"):
      snapshot()


def test_schema_v5_records_rekordbox_path_match_and_rejects_unknown_value():
  from hpg_core.measurement_contract import measurement_snapshot, validate_measurement_diagnostics
  from hpg_core.downbeat import BeatgridValidation
  anchor = {
    "source": "audio", "method": "dsp", "anchor_s": 0.0, "confidence": 0.5,
    "reference": {"anchor_s": 0.1, "bpm": 120.0, "target_bpm": 120.0,
                  "path_match": "volume_rebind",
                  "measurement": {"version": 1,
                      "downbeat": {"reason": "unknown", "stage": None},
                      "grid": {"status": "verified", "windows_checked": 3,
                          "max_phase_error_ms": 0.0, "reason": "verified",
                          "window_diagnostics": [], "decode_failures": []}}},
    "neural": {"reason": "baseline_preferred", "transient": False,
               "windows": [], "candidate_anchor_s": None},
    "bar_position_comparison": {
      "status": "unknown", "reason": "insufficient_evidence",
      "rotation_beats": None, "windows": [],
      "audio_confirmation": {
        "status": "unknown", "reason": "not_attempted",
        "expected_anchor_s": None, "final_grid_status": "unknown", "windows": [],
      },
    },
  }
  snapshot = measurement_snapshot(
    {"reason": "fewbeats", "stage": "trim"},
    BeatgridValidation("mismatch", 3, 16.3, "phasemismatch", phase_pattern="variable_phase"),
    anchor_decision=anchor)
  assert snapshot["anchor"]["reference"]["path_match"] == "volume_rebind"
  validate_measurement_diagnostics(snapshot)
  snapshot["anchor"]["reference"]["path_match"] = "made_up"
  with pytest.raises(ValueError):
    validate_measurement_diagnostics(snapshot)


def test_tempo_mismatch_without_phase_measurements_persists_as_unknown():
  from hpg_core.measurement_contract import measurement_snapshot

  grid = downbeat.validate_beatgrid_windows(
    [(0.0, np.ones(100)) for _ in range(3)],
    1024, 120.0, anchor=0.0, grid_times=[0.0, 0.75, 1.5],
    collect_diagnostics=True,
  )
  snapshot = measurement_snapshot(
    {"reason": "fewbeats", "stage": "trim"}, grid,
  )

  assert (snapshot["grid"]["status"], snapshot["grid"]["phase_pattern"]) == (
    "mismatch", "unknown",
  )
  assert snapshot["grid"]["windows_checked"] == 0
  assert snapshot["grid"]["phase_center_ms"] is None


def test_gridcoverage_window_is_persistable_with_three_measured_windows(monkeypatch):
  from hpg_core.measurement_contract import measurement_snapshot

  monkeypatch.setattr(downbeat, "_beat_phase_from_fold", lambda *args: (0.02, 0.8))
  grid = downbeat.validate_beatgrid_windows(
    [(offset, np.ones(100)) for offset in (0.0, 30.0, 60.0, 90.0)],
    1024, 120.0, anchor=0.0,
    grid_times=[index * 0.5 for index in range(121)],
    collect_diagnostics=True,
  )

  assert grid.status == "mismatch"
  assert [item.reason for item in grid.window_diagnostics] == [
    "measured", "measured", "measured", "gridcoverage",
  ]
  snapshot = measurement_snapshot(
    {"reason": "fewbeats", "stage": "trim"}, grid,
  )
  assert snapshot["grid"]["window_diagnostics"][-1]["reason"] == "gridcoverage"


def test_fold_alignment_diagnostic_is_schema_valid():
  from hpg_core.measurement_contract import measurement_snapshot
  from hpg_core.downbeat import BeatgridValidation

  result = measurement_snapshot(
    {"reason": "fold_alignment", "stage": "fold"},
    BeatgridValidation("unverifiable", 0, -1.0, "fewwindows"),
  )
  assert result["downbeat"] == {"reason": "fold_alignment", "stage": "fold"}


def test_retry_reason_is_optional_validated_and_snapshotted():
  from hpg_core.measurement_contract import measurement_snapshot, validate_measurement_diagnostics
  from hpg_core.downbeat import BeatgridValidation

  result = measurement_snapshot(
    {"reason": "incommensurate", "stage": "beat_tracking", "retry_reason": "fold_alignment"},
    BeatgridValidation("unverifiable", 0, -1.0, "fewwindows"),
  )
  assert result["downbeat"]["retry_reason"] == "fold_alignment"
  validate_measurement_diagnostics(result)
  result["downbeat"]["retry_reason"] = "made_up_reason"
  with pytest.raises(ValueError):
    validate_measurement_diagnostics(result)


@pytest.mark.parametrize("case, reason", [
  ("short", "inputshort"), ("few", "fewbeats"),
  ("trim", "fewbeats"), ("tempo", "incommensurate"),
  ("silent", "noactivity"), ("fold", "weakfold"),
  ("vote", "voteweak"), ("error", "estimationerror"), ("ok", "ok"),
])
def test_estimator_records_actual_branch_preserves_tuple(monkeypatch, case, reason):
  tracker, onset, chroma, fold = _controlled_estimator(monkeypatch)
  audio = np.ones(16384)
  if case == "short":
    audio = np.ones(10)
  elif case == "few":
    tracker.return_value = (120.0, np.arange(3))
  elif case == "trim":
    audio[2048:] = 0.0
  elif case == "tempo":
    monkeypatch.setattr(downbeat.librosa, "frames_to_time", lambda frames, **kw: frames * 0.75)
  elif case == "silent":
    audio[:] = 0.0
  elif case == "fold":
    fold.return_value = (None, 0.0)
  elif case == "vote":
    monkeypatch.setattr(downbeat, "_bar_phase_confidence", lambda votes: 0.0)
  elif case == "error":
    tracker.side_effect = ValueError("controlled failure")
  legacy = downbeat.estimate_first_downbeat(audio, 1024, 120.0)
  calls = tuple(mock.call_count for mock in (tracker, onset, chroma, fold))
  for mock in (tracker, onset, chroma, fold):
    mock.reset_mock()
  diagnostics = {}
  result = downbeat.estimate_first_downbeat(audio, 1024, 120.0, diagnostics=diagnostics)
  assert isinstance(result, tuple) and len(result) == 2
  assert result == legacy
  # Nach Fold-Ausrichtung endet der letzte Beat bei 16.1 s ausserhalb
  # der 16-s-Fixture. Er darf nicht abstimmen; die Onset-Rampe waehlt Klasse 2.
  expected = (1.1, 0.8) if case == "ok" else (1.1, 0.0) if case == "vote" else (0.0, 0.0)
  assert result == expected
  assert diagnostics["reason"] == reason
  assert tuple(mock.call_count for mock in (tracker, onset, chroma, fold)) == calls
  if case == "trim":
    assert diagnostics["stage"] == "trim"
  if case == "few":
    assert diagnostics["stage"] == "beat_tracking"
  if case == "silent":
    assert diagnostics["loud_max"] == 0.0
  if case == "vote":
    # Bestehende Taktphase bleibt erhalten, auch bei null Voting-Konfidenz.
    assert result == (1.1, 0.0)
  json.dumps(diagnostics, allow_nan=False)


@pytest.mark.parametrize("field, value", [
  ("bpm", np.nan), ("bpm", np.inf), ("sr", np.nan),
  ("sr", np.inf), ("sr", 0), ("audio", np.nan), ("audio", np.inf),
])
def test_estimator_invalid_input_rejected_before_dsp(monkeypatch, field, value):
  tracker, *_ = _controlled_estimator(monkeypatch)
  audio, sr, bpm = np.ones(16384), 1024, 120.0
  if field == "audio":
    audio[0] = value
  elif field == "sr":
    sr = value
  else:
    bpm = value
  diagnostics = {}
  assert downbeat.estimate_first_downbeat(audio, sr, bpm, diagnostics=diagnostics) == (0.0, 0.0)
  assert diagnostics["reason"] == "invalidinput"
  assert tracker.call_count == 0


@pytest.mark.parametrize("field, value", [
  ("bpm", np.nan), ("bpm", np.inf), ("sr", np.nan), ("sr", np.inf),
])
def test_grid_invalid_scalar_rejected_before_fold(monkeypatch, field, value):
  fold = Mock(return_value=(0.0, 0.8))
  monkeypatch.setattr(downbeat, "_beat_phase_from_fold", fold)
  kwargs = {"sr": 1024, "bpm": 120.0}
  kwargs[field] = value
  result = downbeat.validate_beatgrid_windows(
    [(0.0, np.ones(100))] * 3, **kwargs, anchor=0.0, collect_diagnostics=True,
  )
  assert result.status == "unverifiable"
  assert result.reason == "invalidinput"
  assert fold.call_count == 0


@pytest.mark.parametrize("field", ["offset", "audio", "phase", "lock"])
def test_invalid_window_not_counted_or_serialized_as_nan(monkeypatch, field):
  audio = np.ones(100)
  offset, phase, lock = 0.0, 0.0, 0.8
  if field == "audio":
    audio[0] = np.nan
  elif field == "offset":
    offset = np.nan
  elif field == "phase":
    phase = np.nan
  else:
    lock = np.nan
  fold = Mock(return_value=(phase, lock))
  monkeypatch.setattr(downbeat, "_beat_phase_from_fold", fold)
  result = downbeat.validate_beatgrid_windows(
    [(offset, audio)] * 3, 1024, 120.0, anchor=0.0, collect_diagnostics=True,
  )
  assert result.status == "unverifiable"
  assert result.windows_checked == 0
  assert all(item.reason == "invalidinput" for item in result.window_diagnostics)
  if field in ("audio", "offset"):
    assert fold.call_count == 0
  json.dumps(asdict(result), allow_nan=False)


def test_estimator_resets_owned_fields_without_erasing_caller_context(monkeypatch):
  _controlled_estimator(monkeypatch)
  diagnostics = {"caller": "main"}
  downbeat.estimate_first_downbeat(np.ones(16384), 1024, 120.0, diagnostics=diagnostics)
  assert diagnostics["phase_seconds"] == 0.1
  diagnostics["error_type"] = "stale"
  downbeat.estimate_first_downbeat(np.ones(10), 1024, 120.0, diagnostics=diagnostics)
  assert diagnostics == {
    "caller": "main", "reason": "inputshort", "stage": "input",
    "beats_detected": 0, "beats_used": 0, "grid_ibi_seconds": None,
    "bar_confidence": None, "fold_lock": None, "phase_seconds": None,
    "loud_max": None, "error_type": None,
  }


@pytest.mark.parametrize("lock", [0.0, 0.05, 0.1])
def test_estimator_does_not_add_fold_lock_gate(monkeypatch, lock):
  _, _, _, fold = _controlled_estimator(monkeypatch)
  fold.return_value = (0.1, lock)
  audio = np.ones(16384)
  diagnostics = {}
  result = downbeat.estimate_first_downbeat(audio, 1024, 120.0, diagnostics=diagnostics)
  # Nur ein ausreichend belastbarer Fold richtet die Featurefenster aus.
  # Dabei faellt das letzte unvollstaendige Fenster aus der Rampe heraus.
  assert result == (1.1 if lock >= downbeat.BEATGRID_MIN_FOLD_LOCK else 1.6, lock)
  assert diagnostics["reason"] == "ok"
  assert diagnostics["phase_seconds"] == 0.1


@pytest.mark.parametrize("field", ["frames", "times", "onset", "chroma", "vote", "phase", "lock"])
def test_estimator_nonfinite_dsp_values_rejected(monkeypatch, field):
  tracker, onset, chroma, fold = _controlled_estimator(monkeypatch)
  if field == "frames":
    tracker.return_value = (120.0, np.full(32, np.nan))
  elif field == "times":
    monkeypatch.setattr(downbeat.librosa, "frames_to_time", lambda *a, **kw: np.full(32, np.inf))
  elif field == "onset":
    onset.return_value[0] = np.nan
  elif field == "chroma":
    chroma.return_value[0, 0] = np.inf
  elif field == "vote":
    monkeypatch.setattr(downbeat, "_bar_phase_confidence", lambda votes: np.nan)
  elif field == "phase":
    fold.return_value = (np.nan, 0.8)
  else:
    fold.return_value = (0.1, np.inf)
  diagnostics = {}
  assert downbeat.estimate_first_downbeat(np.ones(16384), 1024, 120.0, diagnostics=diagnostics) == (0.0, 0.0)
  assert diagnostics["reason"] == "invalidinput"
  json.dumps(diagnostics, allow_nan=False)


def test_grid_rejected_window_kept_but_not_counted(monkeypatch):
  fold = Mock(side_effect=[(0.0, 0.8), (None, 0.0), (0.0, 0.8)])
  monkeypatch.setattr(downbeat, "_beat_phase_from_fold", fold)
  result = downbeat.validate_beatgrid_windows(
    [(offset, np.ones(100)) for offset in (0.0, 30.0, 60.0)],
    1024, 120.0, anchor=0.0, collect_diagnostics=True,
  )
  assert result.status == "unverifiable"
  assert result.reason == "fewwindows"
  assert result.windows_checked == 2
  assert [item.reason for item in result.window_diagnostics] == ["measured", "weakfold", "measured"]
  assert result.window_diagnostics[1].phase_seconds is None
  assert result.window_diagnostics[1].phase_error_ms is None
  assert fold.call_count == 3


@pytest.mark.parametrize("lock, checked", [(0.099, 0), (0.1, 3)])
def test_validator_preserves_existing_fold_lock_gate(monkeypatch, lock, checked):
  fold = Mock(return_value=(0.0, lock))
  monkeypatch.setattr(downbeat, "_beat_phase_from_fold", fold)
  windows = [(offset, np.ones(100)) for offset in (0.0, 30.0, 60.0)]
  result = downbeat.validate_beatgrid_windows(
    windows, 1024, 120.0, anchor=0.0, collect_diagnostics=True,
  )
  assert result.windows_checked == checked
  expected = ("verified", 3, 0.0) if checked else ("unverifiable", 0, -1.0)
  assert (result.status, result.windows_checked, result.max_phase_error_ms) == expected


@pytest.mark.parametrize("error", [0.006, 0.006 + 1.0 / 1024])
def test_validator_preserves_phase_error_boundary(monkeypatch, error):
  fold = Mock(return_value=(error, 0.8))
  monkeypatch.setattr(downbeat, "_beat_phase_from_fold", fold)
  windows = [(offset, np.ones(100)) for offset in (0.0, 30.0, 60.0)]
  result = downbeat.validate_beatgrid_windows(
    windows, 1024, 120.0, anchor=0.0, collect_diagnostics=True,
  )
  expected_status = "verified" if error == 0.006 else "mismatch"
  assert (result.status, result.windows_checked, result.max_phase_error_ms) == (
    expected_status, 3, round(error * 1000.0, 3),
  )
  assert result.reason == ("verified" if error == 0.006 else "phasemismatch")


@pytest.mark.parametrize("ticks, anchor, reason, status", [
  ([0.0, 0.0, 0.0], None, "duplicategrid", "unsupported"),
  ([0.0, 0.5, 1.1], None, "variablegrid", "unsupported"),
  ([0.0, 0.75, 1.5], None, "tempomismatch", "mismatch"),
  ([], None, "fewgridpoints", "unverifiable"),
])
def test_grid_early_reasons_skip_dsp(monkeypatch, ticks, anchor, reason, status):
  fold = Mock(return_value=(0.0, 0.8))
  monkeypatch.setattr(downbeat, "_beat_phase_from_fold", fold)
  windows = [(0.0, np.ones(100))] * 3
  result = downbeat.validate_beatgrid_windows(
    windows, 1024, 120.0, anchor=anchor, grid_times=ticks, collect_diagnostics=True,
  )
  assert result.status == status
  assert result.max_phase_error_ms == -1.0
  assert result.reason == reason
  assert result.windows_checked == 0
  assert fold.call_count == 0


def test_window_phase_is_local_to_offset(monkeypatch):
  fold = Mock(return_value=(0.37, 0.8))
  monkeypatch.setattr(downbeat, "_beat_phase_from_fold", fold)
  result = downbeat.validate_beatgrid_windows(
    [(offset, np.ones(100)) for offset in (0.13, 30.13, 60.13)],
    1024, 120.0, anchor=0.0, collect_diagnostics=True,
  )
  assert result.status == "verified"
  assert result.window_diagnostics[0].offset_seconds == 0.13
  assert result.window_diagnostics[0].phase_seconds == 0.37
  assert result.window_diagnostics[0].duration_seconds == 100 / 1024
  assert result.window_diagnostics[0].phase_error_ms == pytest.approx(0.0)


def test_window_fold_exception_is_explicit_and_missing_values_none(monkeypatch):
  fold = Mock(side_effect=ValueError("controlled failure"))
  monkeypatch.setattr(downbeat, "_beat_phase_from_fold", fold)
  result = downbeat.validate_beatgrid_windows(
    [(0.0, np.ones(100))], 1024, 120.0, anchor=0.0, collect_diagnostics=True,
  )
  assert result.windows_checked == 0
  item = result.window_diagnostics[0]
  assert item.reason == "estimationerror"
  assert item.phase_seconds is None and item.fold_lock is None
  assert item.phase_error_ms is None


@pytest.mark.parametrize('phase', [0., .005])
def test_verified_measured_grid_can_be_snapshotted(monkeypatch, phase):
  from hpg_core.measurement_contract import measurement_snapshot, validate_measurement_diagnostics
  monkeypatch.setattr(downbeat, '_beat_phase_from_fold', lambda *a: (phase, .8))
  grid = downbeat.validate_beatgrid_windows(
    [(offset, np.ones(1024)) for offset in (0., 30., 60.)],
    1024, 120., anchor=0., collect_diagnostics=True)
  assert grid.status == 'verified'
  snapshot = measurement_snapshot({'reason': 'ok', 'stage': 'result'}, grid)
  assert snapshot['grid']['phase_center_ms'] == pytest.approx(phase*1000.)
  snapshot['grid']['phase_center_ms'] = 6.001
  with pytest.raises(ValueError):
    validate_measurement_diagnostics(snapshot)
