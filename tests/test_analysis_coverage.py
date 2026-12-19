"""Regressionstests fuer Tail-Coverage und vollstaendige LUFS-Provenienz."""

import numpy as np
import pytest

from hpg_core import analysis

from hpg_core.analysis import (
  FeatureCache,
  analyze_structure_windows,
  calculate_file_lufs,
)
from hpg_core.structure_analyzer import TrackSection, TrackStructure


def test_structure_windows_include_real_tail_and_mark_gap(monkeypatch):
  from hpg_core import analysis

  sr = 10
  head = np.zeros(360 * sr, dtype=np.float32)
  tail = np.zeros(180 * sr, dtype=np.float32)

  def fake_structure(audio, sample_rate, bpm, genre, anchor=0.0, phrase_unit=None, phrase_unit_source=None):
    duration = len(audio) / sample_rate
    return TrackStructure(
      sections=[
        TrackSection("main", 0.0, duration / 2, 0, 32, 70.0),
        TrackSection("outro", duration / 2, duration, 32, 64, 30.0),
      ],
      total_bars=64,
      phrase_unit=8,
    )

  monkeypatch.setattr(analysis, "analyze_structure", fake_structure)
  monkeypatch.setattr(analysis, "_load_analysis_audio",
                      lambda *args, **kwargs: (tail, sr))

  structure, coverage, outro_covered = analyze_structure_windows(
    "long.wav", head, sr, 120.0, "Techno", 600.0
  )

  assert coverage == [{"start": 0.0, "end": 360.0}, {"start": 420.0, "end": 600.0}]
  assert any(section.label == "unanalysed" for section in structure.sections)
  assert structure.sections[-1].label == "outro"
  assert structure.sections[-1].end_time == 600.0
  assert outro_covered is True


def test_short_successful_tail_marks_remaining_coverage_gap(monkeypatch):
  from hpg_core import analysis

  def structure(audio, sr, *args, **kwargs):
    duration = len(audio) / sr
    return TrackStructure(
      sections=[TrackSection("main", 0.0, duration, 0, 1, 50.0)],
      total_bars=1, phrase_unit=8,
    )

  monkeypatch.setattr(analysis, "analyze_structure", structure)
  monkeypatch.setattr(analysis, "_load_analysis_audio", lambda *a, **k: (np.zeros(100), 10))
  result, coverage, outro_covered = analyze_structure_windows(
    "short-read.wav", np.zeros(200), 10, 120.0, "Techno", 60.0
  )
  assert coverage[-1]["end"] == 30.0
  assert not outro_covered
  last = result.sections[-1]
  assert (last.label, last.start_time, last.end_time) == ("unanalysed", 30.0, 60.0)


def test_structure_windows_degrades_when_tail_decode_fails(monkeypatch):
  from hpg_core import analysis

  sr = 10
  head_audio = np.zeros(360 * sr, dtype=np.float32)

  def fake_structure(audio, sample_rate, bpm, genre, anchor=0.0, phrase_unit=None, phrase_unit_source=None):
    duration = len(audio) / sample_rate
    return TrackStructure(
      sections=[TrackSection("outro", 0.0, duration, 0, 180, 50.0)],
      total_bars=180,
      phrase_unit=8,
    )

  monkeypatch.setattr(analysis, "analyze_structure", fake_structure)

  def fail_tail_decode(*args, **kwargs):
    raise RuntimeError("tail decode failed")

  monkeypatch.setattr(analysis, "_load_analysis_audio", fail_tail_decode)

  structure, coverage, outro_covered = analyze_structure_windows(
    "long.wav", head_audio, sr, 120.0, "Techno", 600.0
  )

  assert coverage == [{"start": 0.0, "end": 360.0}]
  assert structure.sections[0].label == "main"
  assert structure.sections[-1].label == "unanalysed"
  assert structure.sections[-1].end_time == 600.0
  assert outro_covered is False


def test_structure_windows_rounding_never_exceeds_raw_duration(monkeypatch):
  """Eine auf Centisekunden gerundete Grenze bleibt cache-validierbar."""
  from hpg_core import analysis

  sr = 100
  raw_duration = 367.0668480725624
  head_audio = np.zeros(10 * sr, dtype=np.float32)
  tail_audio = np.zeros(180 * sr, dtype=np.float32)

  def fake_structure(audio, sample_rate, bpm, genre, anchor=0.0, phrase_unit=None, phrase_unit_source=None):
    local_duration = len(audio) / sample_rate
    return TrackStructure(
      sections=[TrackSection("main", 0.0, local_duration, 0, 1, 50.0)],
      total_bars=1,
      phrase_unit=8,
    )

  monkeypatch.setattr(analysis, "analyze_structure", fake_structure)
  monkeypatch.setattr(
    analysis,
    "_load_analysis_audio",
    lambda *args, **kwargs: (tail_audio, sr),
  )

  structure, coverage, _ = analyze_structure_windows(
    "fractional.aif", head_audio, sr, 140.0, "Psytrance", raw_duration
  )

  assert coverage[-1]["end"] == raw_duration
  assert all(window["end"] <= raw_duration for window in coverage)
  assert all(section.end_time <= raw_duration for section in structure.sections)


def test_complete_head_fractional_duration_is_cache_valid(monkeypatch):
  from hpg_core import analysis
  from hpg_core.caching import track_to_dict, validate_track_dict
  from hpg_core.models import Track

  sr = 100
  raw_duration = 367.0668480725624
  head_audio = np.zeros(368 * sr, dtype=np.float32)

  monkeypatch.setattr(
    analysis,
    "analyze_structure",
    lambda *args, **kwargs: TrackStructure(
      sections=[TrackSection("main", 0.0, raw_duration, 0, 1, 50.0)],
      total_bars=1,
      phrase_unit=8,
    ),
  )

  structure, coverage, _ = analyze_structure_windows(
    "fractional.aif", head_audio, sr, 140.0, "Psytrance", raw_duration
  )
  track = Track(
    filePath="C:/fractional.aif",
    fileName="fractional.aif",
    duration=raw_duration,
    bpm=140.0,
    analysis_mode="librosa_full_or_tail",
    sections=[section.to_dict() for section in structure.sections],
    analysis_coverage=coverage,
  )

  validated = validate_track_dict(track_to_dict(track))
  assert validated["analysis_coverage"] == [{"start": 0.0, "end": raw_duration}]


def test_fractional_tail_decode_error_remains_within_duration(monkeypatch):
  from hpg_core import analysis

  sr = 100
  raw_duration = 600.006
  head_audio = np.zeros(360 * sr, dtype=np.float32)
  monkeypatch.setattr(
    analysis,
    "analyze_structure",
    lambda *args, **kwargs: TrackStructure(
      sections=[TrackSection("outro", 0.0, 360.0, 0, 1, 50.0)],
      total_bars=1,
      phrase_unit=8,
    ),
  )
  monkeypatch.setattr(
    analysis,
    "_load_analysis_audio",
    lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("tail kaputt")),
  )

  structure, coverage, _ = analyze_structure_windows(
    "fractional.aif", head_audio, sr, 140.0, "Psytrance", raw_duration
  )

  assert coverage[0]["end"] <= raw_duration
  assert structure.sections[-1].end_time == raw_duration


def test_file_lufs_uses_complete_native_stereo(tmp_path):
  import soundfile as sf

  sr = 48000
  seconds = 3
  time = np.arange(sr * seconds) / sr
  mono = 0.1 * np.sin(2 * np.pi * 440 * time)
  stereo = np.column_stack([mono, mono]).astype(np.float32)
  path = tmp_path / "stereo.wav"
  sf.write(path, stereo, sr)

  lufs, status, coverage, channels, sample_rate = calculate_file_lufs(str(path))

  assert lufs < 0
  assert status == "complete"
  assert coverage == seconds
  assert channels == 2
  assert sample_rate == sr


@pytest.mark.parametrize("overestimate", [0, 1600, 4000])
def test_file_lufs_coverage_follows_decoded_frames_not_metadata(tmp_path, monkeypatch, overestimate):
  """MP3: sf.info meldet mehr Frames als dekodiert werden; Abdeckung darf nicht darueber liegen."""
  import soundfile as sf

  sr = 44100
  rng = np.random.default_rng(7)
  audio = (0.1 * rng.standard_normal((sr * 3, 2))).astype(np.float32)
  path = tmp_path / "lossy.wav"
  sf.write(path, audio, sr)
  real_info = sf.info

  class Info:
    def __init__(self, info):
      self.samplerate, self.channels = info.samplerate, info.channels
      self.frames = info.frames + overestimate

  monkeypatch.setattr(analysis.sf, "info", lambda *a, **k: Info(real_info(*a, **k)))

  lufs, status, coverage, channels, sample_rate = calculate_file_lufs(str(path))

  assert status == "complete" and lufs < 0
  assert coverage == len(audio) / sr  # real dekodiert, nie info.frames / rate
  assert coverage <= len(audio) / sr + 1e-12


def test_file_lufs_counts_read_frames_even_if_blocks_and_info_pad_the_end(tmp_path, monkeypatch):
  """MP3-Verhalten: info.frames und sf.blocks melden/liefern mehr Frames als read() dekodiert."""
  import soundfile as sf

  sr, padding = 44100, 1599
  audio = (0.1 * np.random.default_rng(9).standard_normal((sr * 3, 2))).astype(np.float32)
  path = tmp_path / "padded.wav"
  sf.write(path, audio, sr)
  real_info, real_blocks = sf.info, sf.blocks

  class Info:
    def __init__(self, info):
      self.samplerate, self.channels = info.samplerate, info.channels
      self.frames = info.frames + padding

  def padded_blocks(*args, **kwargs):
    yield from real_blocks(*args, **kwargs)
    yield np.zeros((padding, 2), dtype=np.float32)  # aufgefuelltes Ende, nie dekodiert

  monkeypatch.setattr(analysis.sf, "info", lambda *a, **k: Info(real_info(*a, **k)))
  monkeypatch.setattr(analysis.sf, "blocks", padded_blocks)

  lufs, status, coverage, channels, sample_rate = calculate_file_lufs(str(path))

  assert status == "complete" and lufs < 0
  assert round(coverage * sample_rate) == len(audio)  # real gelesene Frames
  from hpg_core.cache_validation import _validate_lufs_contract
  _validate_lufs_contract(dict(lufs_status=status, lufs=lufs, lufs_coverage_seconds=coverage,
                               lufs_channels=channels, lufs_sample_rate=sample_rate),
                          duration=len(audio) / sr)


def test_file_lufs_rejects_a_real_truncation_instead_of_reporting_it_complete(tmp_path, monkeypatch):
  import soundfile as sf

  sr = 44100
  audio = (0.1 * np.random.default_rng(8).standard_normal((sr * 3, 2))).astype(np.float32)
  path = tmp_path / "short.wav"
  sf.write(path, audio, sr)
  real_info = sf.info

  class Info:
    def __init__(self, info):
      self.samplerate, self.channels = info.samplerate, info.channels
      self.frames = info.frames + sr  # eine ganze Sekunde fehlt

  monkeypatch.setattr(analysis.sf, "info", lambda *a, **k: Info(real_info(*a, **k)))

  lufs, status, coverage, *_ = calculate_file_lufs(str(path))

  assert (lufs, status) == (0.0, "invalid")


def test_file_lufs_blockwise_matches_pyloudnorm(tmp_path):
  """Blockweises LUFS bleibt numerisch auf der bisherigen Referenz."""
  import pyloudnorm as pyln
  import soundfile as sf

  sr = 48000
  rng = np.random.default_rng(42)
  audio = (0.1 * rng.standard_normal((sr * 3, 2))).astype(np.float32)
  path = tmp_path / "reference.wav"
  sf.write(path, audio, sr)

  streamed, status, *_ = calculate_file_lufs(str(path))
  reference = pyln.Meter(sr, filter_class="DeMan").integrated_loudness(
    audio.astype(np.float64)
  )

  assert status == "complete"
  assert abs(streamed - round(float(reference), 2)) <= 0.01


def test_feature_cache_reuses_same_feature_matrix():
  """Wiederholte Feature-Anfragen führen keine zweite Berechnung aus."""
  sr = 22050
  audio = np.zeros(sr * 2, dtype=np.float32)
  cache = FeatureCache(audio, sr)

  first_mfcc = cache.get_mfcc(n_mfcc=13, hop_length=1024)
  second_mfcc = cache.get_mfcc(n_mfcc=13, hop_length=1024)
  first_rms = cache.get_rms(hop_length=1024)
  second_rms = cache.get_rms(hop_length=1024)

  assert first_mfcc is second_mfcc
  assert first_rms is second_rms


@pytest.mark.parametrize("fast_path", [False, True])
@pytest.mark.parametrize("bpm", [128.0, 138.0])
@pytest.mark.parametrize("split_windows", [False, True])
def test_analyse_struktur_teilt_das_bpm_raster(
  monkeypatch, tmp_path, fast_path, bpm, split_windows,
):
  """Kein zweites Raster aus Hop-Median: echte Pipeline bis zur Quantisierung.

  Ersetzt den alten Helpervertrag bewusst: gemessene Trackerintervalle
  duerfen nicht nur der Struktur ein vom Track-BPM abweichendes Raster geben.
  Tempo-/Downbeat-Erkennung sind hier kontrollierte Eingaben, keine Audioabnahme.
  """
  from types import SimpleNamespace
  from unittest.mock import Mock
  from hpg_core import analysis, structure_analyzer
  from hpg_core.rekordbox_importer import RekordboxTrackData
  from tests.test_analyze_track import _create_click_wav

  sr = 22050
  wav = tmp_path / "struktur-raster.wav"
  _create_click_wav(str(wav), bpm=bpm, duration=64.0, sr=sr)
  if split_windows:
    monkeypatch.setattr(analysis, "LIBROSA_MAX_DURATION", 32.0)
    monkeypatch.setattr(analysis, "LIBROSA_FAST_PATH_DURATION", 32.0)
    monkeypatch.setattr(analysis, "LIBROSA_TAIL_DURATION", 32.0)
  importer = Mock()
  importer.get_track_data.return_value = RekordboxTrackData(
    bpm=bpm if fast_path else None, duration=64.0, camelot_code="8A",
  )
  importer.get_track_signature.return_value = "synthetic-structure-grid"
  importer.get_beatgrid.return_value = []
  importer.get_phrases.return_value = []
  monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: importer)
  monkeypatch.setattr(analysis, "get_cached_track", lambda *a, **k: None)
  monkeypatch.setattr(analysis, "extract_bpm_from_tags", lambda *_: bpm)
  frames = np.rint(np.arange(128) * 60.0 / bpm * sr / 512).astype(int)
  monkeypatch.setattr(analysis.librosa.beat, "beat_track", lambda **k: (bpm, frames))
  monkeypatch.setattr(analysis, "_estimate_audio_downbeat", lambda *a, **k: (0.3, 0.8))
  monkeypatch.setattr(analysis, "estimate_first_phrase", lambda *a, **k: (0.3, 0.8))
  monkeypatch.setattr(analysis, "_validate_track_beatgrid", lambda *a, **k:
                      analysis.BeatgridValidation("unverifiable", 0, -1.0))
  monkeypatch.setattr(analysis, "calculate_file_lufs", lambda *_: (-14., "complete", 1., 1, sr))
  monkeypatch.setattr(analysis, "classify_genre", lambda *a, **k:
                      SimpleNamespace(genre="Techno", confidence=1., source="test"))
  monkeypatch.setattr(structure_analyzer, "_compute_novelty_curve", lambda *a, **k:
                      (np.ones(64), np.arange(64, dtype=float)))
  monkeypatch.setattr(structure_analyzer, "_pick_boundaries", lambda *a, **k: [0., 10., 20., 30.])
  measured = []
  original_quantize = structure_analyzer._quantize_to_bars

  def quantize(*args, **kwargs):
    result = original_quantize(*args, **kwargs)
    measured.append((kwargs["seconds_per_bar"], args[4], result))
    return result

  monkeypatch.setattr(structure_analyzer, "_quantize_to_bars", quantize)
  original_windows = analysis.analyze_structure_windows

  class StructureReached(BaseException):
    """Nach dem realen Strukturaufruf stoppen, ohne Ergebnis zu persistieren."""

  def structure_then_stop(*args, **kwargs):
    original_windows(*args, **kwargs)
    raise StructureReached

  monkeypatch.setattr(analysis, "analyze_structure_windows", structure_then_stop)
  with pytest.raises(StructureReached):
    analysis.analyze_track(str(wav))
  assert len(measured) == (2 if split_windows else 1)
  for bar_length, local_anchor, boundaries in measured:
    assert bar_length == pytest.approx(240.0 / bpm, abs=1e-12)
    for boundary in boundaries:
      if boundary > 0.0:
        beat_number = (boundary - local_anchor) / (60.0 / bpm)
        assert beat_number == pytest.approx(round(beat_number), abs=1e-9)


def test_ladefenster_entscheidet_ueber_die_zerlegung(monkeypatch):
  """D11: bei gleicher Trackdauer zerlegen die beiden Analysepfade verschieden.

  Der Fast-Path laedt `LIBROSA_FAST_PATH_DURATION` (360 s), der Vollpfad
  `LIBROSA_MAX_DURATION` (600 s). Bei einem 420-s-Track heisst das:

    Fast-Path : head_duration 360, `420 > 361` -> Head + Tail. Im Head wird
                `outro` zu `main` degradiert (AUDIT-FIX N1), weil das Fenster
                nicht am Trackende endet.
    Vollpfad  : head_duration 420, `420 <= 421` -> ein Durchgang, `outro`
                bleibt.

  Geprueft wird die FOLGE, nicht die Bedingung: bei identischem
  `fake_structure` und identischer `duration` unterscheiden sich Labelfolge,
  Sektionszahl und `coverage`. Die Bedingung selbst ist bereits durch
  `test_complete_head_fractional_duration_is_cache_valid` abgedeckt; sie hier
  noch einmal nachzuspielen waere eine Spiegelung des `if`.

  Der Test behauptet NICHT, dass eine der beiden Zerlegungen richtig ist. Er
  haelt die Divergenz fest, damit sie nicht unbemerkt waechst (wie D7).
  """
  from hpg_core import analysis

  sr = 10
  dauer = 420.0

  def fake_structure(audio, sample_rate, bpm, genre, **kwargs):
    # `**kwargs` faengt `anchor`, das `analyze_structure_windows` immer setzt
    # (analysis.py:1579). `seconds_per_bar` und `phrase_unit` kaemen dazu,
    # sobald ein Aufruf sie mitgibt -- dieser Test gibt sie NICHT mit, er
    # isoliert die Zerlegung. Der Rasterunterschied ist D23.
    laenge = len(audio) / sample_rate
    return TrackStructure(
      sections=[
        TrackSection("main", 0.0, laenge / 2, 0, 32, 70.0),
        TrackSection("outro", laenge / 2, laenge, 32, 64, 30.0),
      ],
      total_bars=64,
      phrase_unit=8,
    )

  monkeypatch.setattr(analysis, "analyze_structure", fake_structure)
  # WAV analyse windows use the shared reader; patch that seam so this test
  # measures only head/tail decomposition.
  monkeypatch.setattr(
    analysis, "_load_analysis_audio",
    lambda *a, **k: (np.zeros(int(60 * sr), dtype=np.float32), sr),
  )

  # Fast-Path: 360 s geladen, Track 420 s lang.
  kurz, cov_kurz, _ = analyze_structure_windows(
    "t.wav", np.zeros(int(360 * sr), dtype=np.float32), sr, 128.0, "Techno", dauer
  )
  # Vollpfad: 420 s geladen, derselbe Track.
  lang, cov_lang, _ = analyze_structure_windows(
    "t.wav", np.zeros(int(dauer * sr), dtype=np.float32), sr, 128.0, "Techno", dauer
  )

  labels_kurz = [s.label for s in kurz.sections]
  labels_lang = [s.label for s in lang.sections]

  assert labels_kurz != labels_lang, (
    "Beide Ladefenster liefern dieselbe Labelfolge -- die in D11 "
    "beschriebene Pfadabhaengigkeit besteht nicht mehr. Das ist keine "
    "Verschlechterung, aber dieser Test beschreibt dann den Code nicht mehr "
    "und gehoert ueberarbeitet."
  )
  # Der Vollpfad behaelt sein Outro, der Fast-Path degradiert es im Head.
  assert "outro" in labels_lang
  # Ueber die ZEIT, nicht ueber einen Index-Slice: sobald das Double eine
  # Sektion mehr liefert, traefe ein Slice halb ins Tail-Fenster und die
  # Meldung beschriebe nicht mehr, was geprueft wurde.
  outro_im_head = [
    s for s in kurz.sections if s.label == "outro" and s.start_time < 360.0
  ]
  assert not outro_im_head, (
    "Im Head des Fast-Path steht noch ein `outro` -- AUDIT-FIX N1 "
    "(analysis.py:1602-1604) greift nicht mehr."
  )
  assert len(kurz.sections) > len(lang.sections), (
    f"Fast-Path {len(kurz.sections)} Sektionen, Vollpfad "
    f"{len(lang.sections)} -- der Fast-Path setzt Head und Tail zusammen und "
    "sollte deshalb mehr Sektionen liefern."
  )
  # Und nur der zerlegte Lauf traegt ein zweites Coverage-Fenster. Ohne diese
  # Zusicherung behauptete der Docstring etwas, das der Test nicht prueft.
  assert len(cov_kurz) == 2 and len(cov_lang) == 1, (
    f"Coverage-Fenster: Fast-Path {cov_kurz}, Vollpfad {cov_lang}"
  )
