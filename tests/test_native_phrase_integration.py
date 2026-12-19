"""Native Phrasen: nur noch der Persistenzvertrag; der Rekordbox-Erzeuger ist entfernt."""
from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pytest

from hpg_core.ai_models import native_phrase_adapter as adapter, native_provenance as provenance
from hpg_core.rekordbox_phrases import phrase_grid_from_phrases


def native_snapshot():
    """Gespeichertes 'ok'-Ergebnis eines frueheren Laufs; Herkunftsfelder sind freier Text."""
    return dict(version=7, status='ok', reason=None,
        source='rekordbox_native_phrase_generator', contract=provenance.PHRASE_CONTRACT,
        executable_sha256=provenance.EXECUTABLE_SHA256, terminal_boundary_source='native_terminal_beat',
        key_source='native_unknown_fallback_zero',
        native_flags=[0, 1, 1],
        input_grid=dict(bpm_hundredths=12000, offset_ms=0, bar_position=1, key_index=0,
                        basis='hpg_verified_constant_grid', beat_count=240,
                        first_tick_s=0., last_tick_s=119.5, terminal_beat=240,
                        origin_extension_beats=0, source_beat_count=240),
        reader_backend='hpg-libsndfile',
        phrases=[dict(start_s=0., end_s=32., label='Intro', kind=1, mood=1, fill=0),
                 dict(start_s=32., end_s=119.5, label='Outro', kind=6, mood=1, fill=0)])


PARAMETERS = dict(bpm=120., duration=120., first_downbeat=0., grid_usable=True,
                  usage_blocked=False, reference_grid=[], grid_source='audio')


def test_adapter_has_no_generator_pins_or_switches():
    for name in ('generate_phrases', 'enabled', 'identity', 'SHA256', 'EXE', 'CONTRACT_VERSION',
                 'configured_native_flags'):
        assert not hasattr(adapter, name)


@pytest.mark.parametrize('switch,flags', [(None, None), ('0', None), ('1', '011'), ('1', '000')])
def test_old_env_switches_have_no_effect_and_no_service_starts(monkeypatch, switch, flags):
    from hpg_core.ai_models import cue_service
    for name, value in (('HPG_NATIVE_PHRASE', switch), ('HPG_NATIVE_PHRASE_FLAGS', flags)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(cue_service, 'session', lambda: pytest.fail('Unexpected native service'))
    result = adapter.analyze_track_phrases('unused', imported_phrases=[], **PARAMETERS)
    assert (result['status'], result['reason']) == ('disabled', 'disabled_by_configuration')
    assert result['phrases'] == [] and result['input_grid'] == {}
    adapter.validate_snapshot(result, duration=120., grid_verified=True, usage_blocked=False)
    result = adapter.analyze_track_phrases('unused', imported_phrases=[{}], **PARAMETERS)
    assert (result['status'], result['reason']) == ('skipped', 'imported_phrases_preferred')
    adapter.validate_snapshot(result, duration=120., grid_verified=True, usage_blocked=False)


@pytest.mark.parametrize('usage_blocked,grid_usable', [(True, True), (False, False)])
def test_blocked_or_unusable_grid_changes_nothing(usage_blocked, grid_usable):
    parameters = dict(PARAMETERS, usage_blocked=usage_blocked, grid_usable=grid_usable)
    result = adapter.analyze_track_phrases('unused', imported_phrases=[], **parameters)
    assert result['status'] == 'disabled' and result['phrases'] == []


@pytest.mark.parametrize('note,mode,source', [
    ('', '', 'native_unknown_fallback_zero'),
    ('A', 'Major', 'hpg_key_native_table'),
    ('F#', 'Minor', 'hpg_key_native_table'),
])
def test_key_source_follows_the_known_key_table(note, mode, source):
    result = adapter.analyze_track_phrases('unused', imported_phrases=[], key_note=note,
                                           key_mode=mode, **PARAMETERS)
    assert result['key_source'] == source


def test_snapshot_written_by_the_old_producer_in_disabled_state_stays_valid():
    old = dict(version=7, status='disabled', reason='disabled_by_configuration',
        source='rekordbox_native_phrase_generator', contract='rb-7.2.19-native-phrase-static-v8',
        executable_sha256='c9ed23e974c51c75e2ec069fbd2679a3dbe606be9e79e9cbbd13d6418ab11c37',
        phrases=[], input_grid={}, terminal_boundary_source='native_terminal_beat',
        key_source='hpg_key_native_table', reader_backend=None, native_flags=[0, 1, 1])
    adapter.validate_snapshot(old, duration=120., grid_verified=False, usage_blocked=False)
    adapter.validate_snapshot({}, duration=120., grid_verified=False, usage_blocked=False)


@pytest.mark.parametrize('damage', [
    'provenance', 'phase', 'interval', 'terminal', 'flags', 'blocked', 'unverified'])
def test_native_snapshot_rejects_provenance_and_grid_corruption(damage):
    value = native_snapshot()
    if damage == 'provenance':
        value['executable_sha256'] = 7
    elif damage == 'phase':
        value['phrases'][1]['start_s'] = 32.1
        value['phrases'][0]['end_s'] = 32.1
    elif damage == 'interval':
        value['phrases'][0]['end_s'] = 33.
    elif damage == 'terminal':
        value['phrases'][-1]['end_s'] = 119.
    elif damage == 'flags':
        value['native_flags'] = [1, 0, 1]
    with pytest.raises(ValueError):
        adapter.validate_snapshot(value, duration=120., grid_verified=damage != 'unverified',
                                  usage_blocked=damage == 'blocked')


def test_native_boundaries_reach_head_and_tail_without_filling_coverage(monkeypatch):
    from hpg_core import analysis
    from hpg_core.structure_analyzer import TrackSection, TrackStructure
    contexts = []
    def structure(audio, sr, bpm, genre, **kwargs):
        contexts.append(kwargs['native_phrase_context'])
        return TrackStructure(sections=[TrackSection('main', 0., len(audio)/sr, 0, 1, 50.)])
    monkeypatch.setattr(analysis, 'analyze_structure', structure)
    monkeypatch.setattr(analysis, 'LIBROSA_TAIL_DURATION', 10)
    monkeypatch.setattr(analysis.librosa, 'load', lambda *a, **kw: (np.ones(100), 10))
    structure, coverage, covered = analysis.analyze_structure_windows(
        'unused', np.ones(100), 10, 120., 'Unknown', 120., native_phrase_analysis=native_snapshot())
    assert [x['window_start_s'] for x in contexts] == [0., 110.]
    assert coverage == [{'start': 0., 'end': 10.}, {'start': 110., 'end': 120.}]
    assert covered and any(section.label == 'unanalysed' for section in structure.sections)


def test_native_candidate_provenance_is_not_pssi():
    from hpg_core.mix_candidates import collect_candidate_times
    phrases = native_snapshot()['phrases']
    ins, outs = collect_candidate_times(seite_grid=phrase_grid_from_phrases(phrases),
        sections=[dict(start_time=0., end_time=120., label='main')], phrases=[], native_phrases=phrases,
        cues=[], analyzer_in=None, analyzer_out=None, duration=120., grid_sec=16.,
        intro_end=16., outro_start=96., outro_covered=True)
    candidates = ins + outs
    assert candidates
    assert all('pssi_phrase' not in item.schema for item in candidates)
    assert any(item.provenance == 'rekordbox_native_phrase_generator' for item in candidates)


def test_playlist_retains_native_phrases_after_origin_extension():
    from hpg_core.dj_brain import _verified_native_phrase_grid
    snapshot = native_snapshot()
    snapshot['input_grid'].update(
        basis='native_verified_audio_grid', origin_extension_beats=5,
        source_beat_count=235)
    track = SimpleNamespace(
        native_phrase_analysis=snapshot, phrases=[], duration=120., bpm=120.,
        phrase_grid=phrase_grid_from_phrases(snapshot['phrases']),
        beatgrid_status='verified', beatgrid_source='audio',
        bar_position_usage_blocked=False, phrase_anchor=4., first_downbeat=4.,
        downbeat_confidence=.9, bar_position_status='audio_estimate',
        native_beat_analysis=dict(status='ok', first_downbeat=4.,
            grid=[dict(pos=index * 22050, numBar=index % 4 + 1)
                  for index in range(5, 240)]))
    assert _verified_native_phrase_grid(track)
    # Eine formal passende, aber nicht aus dem Rohgrid abgeleitete Herkunft
    # darf die gleiche Prüfung nicht passieren.
    snapshot['input_grid'].update(origin_extension_beats=4, source_beat_count=236)
    assert not _verified_native_phrase_grid(track)


def test_native_cache_contract_roundtrip_and_tampering(tmp_path):
    from hpg_core import caching
    from hpg_core.models import Track
    snapshot = native_snapshot()
    path = tmp_path/'source.bin'
    path.write_bytes(b'cache identity only')
    track = Track(filePath=str(path), fileName=path.name, duration=120., bpm=120.,
        downbeat_confidence=.9, beatgrid_status='verified', beatgrid_source='audio',
        bar_position_status='audio_estimate',
        beatgrid_windows_checked=3, beatgrid_max_phase_error_ms=1.,
        analysis_mode='librosa_full_or_tail', native_phrase_analysis=snapshot,
        phrase_grid=phrase_grid_from_phrases(snapshot['phrases']),
        neural_analysis=dict(version=2, fingerprint='a'*64, windows=[], beat_windows=[]),
        rekordbox_signature='source|neural:'+'a'*64)
    payload = caching.track_to_dict(track)
    restored = caching.dict_to_track(payload)
    assert restored.native_phrase_analysis == snapshot
    assert restored.phrases == []
    corrupt = deepcopy(payload)
    corrupt['phrase_grid'] = []
    with pytest.raises(caching.CacheValidationError):
        caching.dict_to_track(corrupt)


def test_pair_grid_uses_native_boundaries_and_rejects_forged_provenance():
    from hpg_core.models import Track
    from hpg_core.pair_candidates import _auf_gitter
    snapshot = native_snapshot()
    snapshot['phrases'][0]['end_s'] = 30.
    snapshot['phrases'][1]['start_s'] = 30.
    track = Track(filePath='unused.wav', fileName='unused.wav', duration=120., bpm=120.,
                  first_downbeat=0., downbeat_confidence=.9, bar_position_status='audio_estimate',
                  beatgrid_source='audio', beatgrid_status='verified', phrase_unit=16,
                  native_phrase_analysis=snapshot, phrase_grid=phrase_grid_from_phrases(snapshot['phrases']))
    assert _auf_gitter(track, 30., 'in')
    assert _auf_gitter(track, 30., 'out')
    assert not _auf_gitter(track, 30.1, 'in')
    snapshot['contract'] = 7
    assert not _auf_gitter(track, 30., 'in')


@pytest.mark.parametrize('field', ['contract', 'executable_sha256'])
@pytest.mark.parametrize('bad', [None, '', 'ein-anderer-text', '0' * 64])
def test_ok_phrases_need_the_complete_historical_provenance(field, bad):
    value = native_snapshot()
    adapter.validate_snapshot(value, duration=120., grid_verified=True, usage_blocked=False)
    value[field] = bad
    with pytest.raises(ValueError):
        adapter.validate_snapshot(value, duration=120., grid_verified=True, usage_blocked=False)


def test_ok_phrases_without_provenance_never_reach_the_grid_or_the_cache():
    from hpg_core import caching
    from hpg_core.dj_brain import _verified_native_phrase_grid
    from hpg_core.models import Track
    from hpg_core.pair_candidates import _auf_gitter
    snapshot = native_snapshot()
    snapshot['phrases'][0]['end_s'] = 30.
    snapshot['phrases'][1]['start_s'] = 30.
    track = Track(filePath='unused.wav', fileName='unused.wav', duration=120., bpm=120.,
                  first_downbeat=0., downbeat_confidence=.9, bar_position_status='audio_estimate',
                  beatgrid_source='audio', beatgrid_status='verified', phrase_unit=16,
                  native_phrase_analysis=snapshot, phrase_grid=phrase_grid_from_phrases(snapshot['phrases']))
    assert _auf_gitter(track, 30., 'in')
    snapshot['contract'] = snapshot['executable_sha256'] = None
    assert not _auf_gitter(track, 30., 'in')       # wie abgeschaltet, kein Absturz
    assert not _verified_native_phrase_grid(track)
    record = caching.track_to_dict(track)
    with pytest.raises(caching.CacheValidationError):
        caching.validate_track_dict(record)
