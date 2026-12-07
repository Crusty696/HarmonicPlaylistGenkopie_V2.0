"""Verdrahtung der Kick-Bewertung: Analyse, Wiedergabe-Messverfahren, Export, Cache-Pruefung."""
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from hpg_core import analysis
from hpg_core.cache_validation import CacheValidationError
from hpg_core.grid_evidence import (
    ReferenceGrid, shift_cues, shift_grid, shift_phrases,
)

SR = 22050
PERIOD = 0.5  # 120 BPM
FIRST_KICK = 0.2


def _write_track(path, seconds=150, kick_shift=0.0):
    audio = np.zeros(int(SR * seconds))
    t = np.arange(int(SR * 0.12)) / SR
    pulse = (np.sin(2 * np.pi * 1700 * t) * np.exp(-90 * t)
             + np.sin(2 * np.pi * 60 * t) * np.exp(-25 * t) * 3)
    for beat in np.arange(FIRST_KICK, seconds - 0.5, PERIOD):
        start = round((beat + kick_shift) * SR)
        audio[start:start + len(pulse)] += pulse[: len(audio) - start]
    sf.write(path, audio, SR, subtype='PCM_16')
    return audio


def _grid(first, seconds=150):
    return [{'time': float(first + i * PERIOD), 'beat': i % 4 + 1}
            for i in range(int((seconds - first) / PERIOD) - 1)]


def test_exact_grid_keeps_ticks_and_uses_attack_measure(tmp_path):
    path = tmp_path / 'exact.wav'
    audio = _write_track(path)
    grid = _grid(FIRST_KICK)
    result = analysis._apply_kick_evidence(
        str(path), 150.0, 120.0, audio[: SR * 60], SR, grid, 120.0)
    assert isinstance(result, ReferenceGrid)
    assert result.verdict == 'aligned'
    assert result.phase_method == 'native_attack_v1'
    assert result.offset_ms == 0.0
    assert result[0]['time'] == pytest.approx(FIRST_KICK)
    assert result.window_starts and len(result.window_starts) == 3


def test_constant_offset_is_folded_into_all_ticks(tmp_path):
    path = tmp_path / 'mp3_like.wav'
    audio = _write_track(path, kick_shift=-0.025)  # Audio-Kicks 25 ms frueher
    grid = _grid(FIRST_KICK)                       # Raster wie in Rekordbox
    result = analysis._apply_kick_evidence(
        str(path), 150.0, 120.0, audio[: SR * 60], SR, grid, 120.0)
    assert result.verdict == 'constant_offset'
    assert result.offset_ms == pytest.approx(-25.0, abs=3.0)
    assert result[0]['time'] == pytest.approx(FIRST_KICK - 0.025, abs=0.003)
    assert result[-1]['time'] - result[0]['time'] == pytest.approx(
        grid[-1]['time'] - grid[0]['time'])
    # Der Original-Eingabewert bleibt unveraendert.
    assert grid[0]['time'] == FIRST_KICK


def test_reference_attempt_verifies_the_shifted_grid(tmp_path):
    path = tmp_path / 'mp3_like.wav'
    audio = _write_track(path, kick_shift=-0.025)
    grid = analysis._apply_kick_evidence(
        str(path), 150.0, 120.0, audio[: SR * 60], SR, _grid(FIRST_KICK), 120.0)
    reference = analysis._reference_grid_attempt(
        str(path), 150.0, 120.0, audio[: SR * 60], SR, grid, 120.0, 'exact_path')
    assert reference['measurement']['grid']['status'] == 'verified'
    # Ohne die Bewertung bleibt dasselbe Raster abgelehnt (altes Verhalten).
    unshifted = analysis._reference_grid_attempt(
        str(path), 150.0, 120.0, audio[: SR * 60], SR, _grid(FIRST_KICK), 120.0,
        'exact_path')
    assert unshifted['measurement']['grid']['status'] != 'verified'


def test_unmeasurable_or_bad_grid_stays_untouched(tmp_path):
    path = tmp_path / 'silence.wav'
    sf.write(path, np.zeros(SR * 150), SR, subtype='PCM_16')
    grid = _grid(FIRST_KICK)
    result = analysis._apply_kick_evidence(
        str(path), 150.0, 120.0, np.zeros(SR * 60), SR, grid, 120.0)
    assert result is grid
    assert analysis._apply_kick_evidence(
        str(path), 150.0, 120.0, np.zeros(SR), SR, [], 120.0) == []


def test_choice_only_applies_to_an_adopted_verified_rekordbox_grid():
    grid = shift_grid(_grid(FIRST_KICK)[:8], -25.0)
    grid.phase_method, grid.offset_ms, grid.verdict = 'native_attack_v1', -25.0, 'constant_offset'
    verified = SimpleNamespace(status='verified')
    assert analysis._grid_measurement_choice(grid, 'rekordbox', verified) == ('native_attack_v1', -25.0)
    assert analysis._grid_measurement_choice(grid, 'audio', verified) == ('bass_fold', 0.0)
    assert analysis._grid_measurement_choice(
        grid, 'rekordbox', SimpleNamespace(status='mismatch')) == ('bass_fold', 0.0)


def test_negative_shift_never_yields_an_anchor_before_audio_start():
    grid = shift_grid(_grid(0.012)[:8], -25.0)
    assert all(point['time'] >= 0.0 for point in grid)
    anchor = next(point['time'] for point in grid if point['beat'] == 1)
    assert anchor == pytest.approx(0.012 + 4 * PERIOD - 0.025)


def test_phrases_and_cues_follow_the_same_shift():
    phrases = [{'start_s': 10.0, 'end_s': 20.0, 'label': 'Intro'}]
    cues = [{'t': 5.0, 'name': 'A'}, {'position': 7.0, 'name': 'B'}, {'name': 'ohne'}]
    assert shift_phrases(phrases, -25.0)[0]['start_s'] == pytest.approx(9.975)
    assert phrases[0]['start_s'] == 10.0
    moved = shift_cues(cues, -25.0)
    assert moved[0]['t'] == pytest.approx(4.975)
    assert moved[1]['position'] == pytest.approx(6.975)
    assert 't' not in moved[2] and 'position' not in moved[2]


@pytest.mark.parametrize("offset_ms", [-25.0, 25.0])
def test_shifted_rekordbox_boundaries_remain_cacheable(offset_ms):
    from hpg_core.cache_validation import _validate_cue_points, _validate_phrases, _validate_phrase_grid
    from hpg_core.rekordbox_phrases import phrase_grid_from_phrases

    phrases = [
        dict(start_s=start, end_s=end, label="Intro", mood=1, kind=1, fill=0)
        for start, end in ((0.0, 0.01), (0.01, 10.0), (10.0, 20.0), (20.0, 20.01))
    ]
    cues = [dict(t=t, name="Marker", provenance="manual") for t in (0.0, 10.0, 20.01)]
    moved = shift_phrases(phrases, offset_ms, duration=20.01)
    moved_cues = shift_cues(cues, offset_ms, duration=20.01)

    assert len(moved) == 3
    assert 10.0 + offset_ms / 1000.0 in [phrase["end_s"] for phrase in moved]
    assert moved_cues[1]["t"] == pytest.approx(10.0 + offset_ms / 1000.0)
    _validate_phrases(moved, 20.01)
    _validate_cue_points(moved_cues, 20.01)
    _validate_phrase_grid(phrase_grid_from_phrases(moved), 20.01)


def test_render_uses_the_chosen_phase_method_for_verified_rekordbox_grids():
    from hpg_core.transition_spec import TransitionClipSpec
    from hpg_core.models import Track
    base = dict(filePath='x.wav', fileName='x.wav', bpm=120.0, duration=200.0,
                first_downbeat=0.2, downbeat_confidence=1.0,
                beatgrid_source='rekordbox', beatgrid_status='verified',
                beatgrid_windows_checked=3, beatgrid_max_phase_error_ms=1.0)
    attack = Track(**base, grid_phase_method='native_attack_v1')
    fold = Track(**base)
    plan = SimpleNamespace(mix_out_a=100.0, mix_in_b=10.0, overlap=16.0,
                           transition_type='smooth_blend', target_sr=44100,
                           tempo_ratio=1.0, bass_swap_fraction=None)
    spec = TransitionClipSpec.from_plan(plan, attack, fold)
    assert spec.phase_method_a == 'native_attack_v1'
    assert spec.phase_method_b == 'bass_fold'


def test_export_subtracts_the_offset_for_rekordbox():
    from hpg_core.exporters.rekordbox_xml_exporter import _to_rekordbox_time
    shifted = SimpleNamespace(grid_time_offset_ms=-25.0)
    assert _to_rekordbox_time(shifted, 10.0) == pytest.approx(10.025)
    assert _to_rekordbox_time(SimpleNamespace(), 10.0) == 10.0
    assert _to_rekordbox_time(SimpleNamespace(grid_time_offset_ms=30.0), 0.01) == 0.0


@pytest.mark.parametrize('field, value', [
    ('grid_phase_method', 'unbekannt'),
    ('grid_time_offset_ms', 41.0),
    ('grid_time_offset_ms', float('nan')),
])
def test_cache_validation_rejects_bad_grid_choice(field, value):
    from hpg_core import cache_validation
    data = {'beatgrid_source': 'rekordbox', 'beatgrid_status': 'verified',
            'grid_phase_method': 'native_attack_v1', 'grid_time_offset_ms': -25.0}
    data[field] = value
    with pytest.raises(CacheValidationError):
        cache_validation.validate_grid_choice(data)


def test_cache_validation_ties_offset_to_a_verified_rekordbox_grid():
    from hpg_core import cache_validation
    ok = {'beatgrid_source': 'rekordbox', 'beatgrid_status': 'verified',
          'grid_phase_method': 'native_attack_v1', 'grid_time_offset_ms': -25.0}
    cache_validation.validate_grid_choice(ok)
    for source, status in (('audio', 'verified'), ('rekordbox', 'mismatch')):
        with pytest.raises(CacheValidationError):
            cache_validation.validate_grid_choice({**ok, 'beatgrid_source': source,
                                                  'beatgrid_status': status})
