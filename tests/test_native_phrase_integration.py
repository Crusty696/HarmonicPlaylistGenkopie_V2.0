"""Native Verträge ohne Ausführung des proprietären Generators."""
from copy import deepcopy
from contextlib import contextmanager
from types import SimpleNamespace

import numpy as np
import pytest

from hpg_core.ai_models import native_phrase_adapter as adapter
from hpg_core.ai_models import native_phrase_worker as worker
from hpg_core.rekordbox_phrases import phrase_grid_from_phrases


def native_snapshot():
    return dict(version=7, status='ok', reason=None,
        source='rekordbox_native_phrase_generator', contract=adapter.CONTRACT_VERSION,
        executable_sha256=adapter.SHA256, terminal_boundary_source='native_terminal_beat',
        key_source='native_unknown_fallback_zero',
        native_flags=[0, 1, 1],
        input_grid=dict(bpm_hundredths=12000, offset_ms=0, bar_position=1, key_index=0,
                        basis='hpg_verified_constant_grid', beat_count=240,
                        first_tick_s=0., last_tick_s=119.5, terminal_beat=240,
                        origin_extension_beats=0, source_beat_count=240),
        reader_backend='hpg-libsndfile',
        phrases=[dict(start_s=0., end_s=32., label='Intro', kind=1, mood=1, fill=0),
                 dict(start_s=32., end_s=119.5, label='Outro', kind=6, mood=1, fill=0)])


def native_call(flags=(0, 1, 1), first_downbeat=1):
    return dict(frames=12000, sample_rate=100, bpm_hundredths=12000,
                offset_ms=0, first_downbeat=first_downbeat, key_index=0,
                flags=list(flags))


@pytest.mark.parametrize('drift,expected_offset', [(.0059, 447), (.014, None)])
def test_native_integer_offset_checks_entire_source_grid(tmp_path, drift, expected_offset):
    path = tmp_path / 'identity.bin'
    path.write_bytes(b'identity only')
    requests = []

    def transport(request, **kwargs):
        requests.append(request)
        return dict(status='unavailable', reason='transport_probe')

    times = [.44617 + i * 60 / 134 + drift * i / 972 for i in range(973)]
    result = adapter.generate_phrases(
        path, beat_times=times, beat_positions=[(i + 1) % 4 + 1 for i in range(973)],
        bpm=134., duration=436., verified_grid=True, key_index=0,
        native_flags=[0, 1, 1], transport=transport)
    if expected_offset is None:
        assert requests == []
        assert result['reason'] == 'native_grid_precision_mismatch'
    else:
        assert requests[0]['offset_ms'] == expected_offset
        assert requests[0]['bar_position'] == 2
        assert max(abs(expected_offset / 1000 + i * 60 / 134 - stamp)
                   for i, stamp in enumerate(times)) <= .006
        assert result['reason'] == 'transport_probe'


def test_disabled_and_existing_pssi_never_start_service(monkeypatch):
    from hpg_core.ai_models import cue_service
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '0')
    monkeypatch.setattr(cue_service, 'session', lambda: pytest.fail('Unexpected native service'))
    parameters = dict(bpm=120., duration=120., first_downbeat=0., grid_usable=True,
                      usage_blocked=False, reference_grid=[], grid_source='librosa')
    assert adapter.analyze_track_phrases('unused', imported_phrases=[], **parameters)['status'] == 'disabled'
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '1')
    result = adapter.analyze_track_phrases('unused', imported_phrases=[{}], **parameters)
    assert result['reason'] == 'imported_phrases_preferred'
    parameters['usage_blocked'] = True
    assert adapter.analyze_track_phrases('unused', imported_phrases=[], **parameters)['phrases'] == []


@pytest.mark.parametrize('damage', [
    'hash', 'phase', 'interval', 'terminal', 'flags', 'blocked', 'unverified'])
def test_native_snapshot_rejects_provenance_and_grid_corruption(damage):
    value = native_snapshot()
    if damage == 'hash':
        value['executable_sha256'] = '0'*64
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


def test_worker_grid_changes_are_rejected_before_adoption(tmp_path):
    path = tmp_path/'identity.bin'
    path.write_bytes(b'identity only, no audio')
    def transport(request, **kwargs):
        return dict(status='ok', contract=adapter.CONTRACT_VERSION, executable_sha256=adapter.SHA256,
                    input_grid={key: request[key] for key in ('bpm_hundredths', 'offset_ms', 'bar_position', 'key_index')},
                    native_call=native_call(request['native_flags']),
                    header=[2, 10, 1, 1, 0, 0, 0], arrays={}, frames=12000, sample_rate=100,
                    reader_backend='hpg-libsndfile')
    result = adapter.generate_phrases(path, beat_times=[i*.5 for i in range(240)],
        beat_positions=[i%4+1 for i in range(240)], bpm=120., duration=120.,
        verified_grid=True, key_index=0, transport=transport)
    assert result['reason'] == 'invalid_native_header_or_grid_change'


@pytest.mark.parametrize('terminal,expected', [(201, 100.), (65, None), (241, 120.), (242, None)])
def test_native_terminal_boundary_is_not_extended_to_file_end(tmp_path, terminal, expected):
    path = tmp_path/'identity.bin'
    path.write_bytes(b'identity only')
    def transport(request, **kwargs):
        return dict(status='ok', contract=adapter.CONTRACT_VERSION, executable_sha256=adapter.SHA256,
            input_grid={key: request[key] for key in ('bpm_hundredths', 'offset_ms', 'bar_position', 'key_index')},
            native_call=native_call(request['native_flags']),
            header=[2, 0, 1, 1, 0, 0, terminal],
            arrays=dict(beat_positions=[1, 65], kind=[1, 6], fill_in=[0, 0]),
            frames=12000, sample_rate=100, reader_backend='hpg-libsndfile')
    result = adapter.generate_phrases(path, beat_times=[i*.5 for i in range(240)],
        beat_positions=[i%4+1 for i in range(240)], bpm=120., duration=120.,
        verified_grid=True, key_index=0, transport=transport)
    if expected is None:
        assert result['status'] == 'unavailable'
        assert result['phrases'] == []
    else:
        assert result['status'] == 'ok'
        assert result['phrases'][-1]['end_s'] == expected
        assert result['terminal_boundary_source'] == 'native_terminal_beat'


@pytest.mark.parametrize('native_downbeat', [1, 2, 3, 4])
@pytest.mark.parametrize('first_position', [1, 2, 3, 4])
def test_native_downbeat_ordinal_matches_hpg_bar_position(
        tmp_path, native_downbeat, first_position):
    path = tmp_path / 'identity.bin'
    path.write_bytes(b'identity only')

    def transport(request, **kwargs):
        return dict(
            status='ok', contract=adapter.CONTRACT_VERSION,
            executable_sha256=adapter.SHA256,
            input_grid={key: request[key] for key in
                        ('bpm_hundredths', 'offset_ms', 'bar_position', 'key_index')},
            native_call=native_call(request['native_flags'], positions.index(1) + 1),
            header=[2, 0, 1, native_downbeat, 0, 0, 200 + native_downbeat],
            arrays=dict(beat_positions=[native_downbeat, 64 + native_downbeat],
                        kind=[1, 6], fill_in=[0, 0]),
            frames=12000, sample_rate=100, reader_backend='hpg-libsndfile')

    positions = [(index + first_position - 1) % 4 + 1 for index in range(240)]
    result = adapter.generate_phrases(
        path, beat_times=[index * .5 for index in range(240)],
        beat_positions=positions, bpm=120., duration=120., verified_grid=True,
        key_index=0, native_flags=[0, 1, 1], transport=transport)
    # Unabhängige Erwartung: Der bezeichnete Beat muss die musikalische 1 sein.
    if positions[native_downbeat - 1] == 1:
        assert result['status'] == 'ok'
    else:
        assert result['reason'] == 'invalid_native_header_or_grid_change'


@pytest.mark.parametrize('source', ['audio', 'rekordbox'])
@pytest.mark.parametrize('note,mode,index,key_source', [
    ('', '', 0, 'native_unknown_fallback_zero'),
    ('A', 'Major', 0, 'hpg_key_native_table'),
    ('A#', 'Major', 1, 'hpg_key_native_table'),
    ('F#', 'Minor', 21, 'hpg_key_native_table'),
])
def test_active_native_path_preserves_input_grid_and_separate_snapshot(monkeypatch, source, note, mode, index, key_source):
    from hpg_core.ai_models import cue_service
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '1')
    monkeypatch.setattr(adapter, 'identity', lambda: {'actual_sha256': adapter.SHA256})
    @contextmanager
    def session():
        yield SimpleNamespace(native_phrases=lambda *a, **kw: None)
    monkeypatch.setattr(cue_service, 'session', session)
    def generate(path, **kwargs):
        assert kwargs['beat_times'] == [i*.5 for i in range(240)]
        assert kwargs['beat_positions'] == [i%4+1 for i in range(240)]
        assert kwargs['verified_grid'] is True
        assert kwargs['key_index'] == index
        return dict(status='ok', reason=None, phrases=native_snapshot()['phrases'], terminal_beat=240,
            reader_backend='hpg-libsndfile',
            raw_result=dict(input_grid=dict(bpm_hundredths=12000, offset_ms=0, bar_position=1, key_index=index)))
    monkeypatch.setattr(adapter, 'generate_phrases', generate)
    reference = [dict(time=i*.5, beat=i%4+1) for i in range(240)] if source == 'rekordbox' else []
    result = adapter.analyze_track_phrases('unused', bpm=120., duration=120., first_downbeat=0.,
        grid_usable=True, usage_blocked=False, imported_phrases=[], reference_grid=reference, grid_source=source,
        key_note=note, key_mode=mode)
    assert result['status'] == 'ok'
    assert result['key_source'] == key_source
    assert result['input_grid']['basis'] == ('verified_rekordbox_grid' if source == 'rekordbox' else 'hpg_verified_constant_grid')


def test_worker_rejects_sample_rate_in_downbeat_argument(tmp_path):
    path = tmp_path/'identity.bin'
    path.write_bytes(b'identity only, no audio')

    def transport(request, **kwargs):
        call = native_call(request['native_flags'])
        call['first_downbeat'] = 100
        return dict(status='ok', contract=adapter.CONTRACT_VERSION,
            executable_sha256=adapter.SHA256,
            input_grid={key: request[key] for key in
                        ('bpm_hundredths', 'offset_ms', 'bar_position', 'key_index')},
            native_call=call, header=[2, 0, 1, 1, 0, 0, 201],
            arrays=dict(beat_positions=[1, 65], kind=[1, 6], fill_in=[0, 0]),
            frames=12000, sample_rate=100, reader_backend='hpg-libsndfile')

    result = adapter.generate_phrases(path, beat_times=[i*.5 for i in range(240)],
        beat_positions=[i%4+1 for i in range(240)], bpm=120., duration=120.,
        verified_grid=True, key_index=0, transport=transport)
    assert result['reason'] == 'native_argument_mismatch'


def test_native_phrase_flags_are_explicit_in_the_request_and_result(tmp_path, monkeypatch):
    monkeypatch.setenv('HPG_NATIVE_PHRASE_FLAGS', '000')
    path = tmp_path/'identity.bin'
    path.write_bytes(b'identity only')
    seen = {}

    def transport(request, **kwargs):
        seen.update(request)
        return dict(status='ok', contract=adapter.CONTRACT_VERSION,
            executable_sha256=adapter.SHA256,
            input_grid={key: request[key] for key in
                        ('bpm_hundredths', 'offset_ms', 'bar_position', 'key_index')},
            native_call=native_call(request['native_flags']),
            header=[2, 0, 1, 1, 0, 0, 201],
            arrays=dict(beat_positions=[1, 65], kind=[1, 6], fill_in=[0, 0]),
            frames=12000, sample_rate=100, reader_backend='hpg-libsndfile')

    result = adapter.generate_phrases(path, beat_times=[i*.5 for i in range(240)],
        beat_positions=[i%4+1 for i in range(240)], bpm=120., duration=120.,
        verified_grid=True, key_index=0, transport=transport)
    assert result['status'] == 'ok'
    assert seen['native_flags'] == [0, 0, 0]
    assert result['raw_result']['native_call']['flags'] == [0, 0, 0]


@pytest.mark.parametrize('flags', [(1, 0, 0), (1, 1, 1)])
def test_disabled_native_phrase_flag_never_starts_audio(flags):
    result = adapter.generate_phrases(
        'unused', beat_times=[], beat_positions=[], bpm=120., duration=120.,
        verified_grid=True, key_index=0, native_flags=flags,
        transport=lambda *args, **kwargs: pytest.fail('Unexpected native audio run'))
    assert result['reason'] == 'native_phrase_generation_disabled'


def test_phrase_flags_match_native_callsite_coupling(monkeypatch):
    monkeypatch.setenv('HPG_NATIVE_PHRASE_FLAGS', '101')
    assert worker.configured_native_flags() is None
    monkeypatch.setenv('HPG_NATIVE_PHRASE_FLAGS', '110')
    assert worker.configured_native_flags() is None
    monkeypatch.setenv('HPG_NATIVE_PHRASE_FLAGS', '011')
    assert worker.configured_native_flags() == (0, 1, 1)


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
    snapshot['executable_sha256'] = '0'*64
    assert not _auf_gitter(track, 30., 'in')


def test_invalid_ok_snapshot_fallback_resets_reader_backend_and_passes_validation(monkeypatch):
    from contextlib import nullcontext
    from hpg_core.ai_models import cue_service, native_phrase_adapter as npa

    class DummyClient:
        native_phrases = object()

    monkeypatch.setattr(npa, 'enabled', lambda: True)
    monkeypatch.setattr(npa, 'identity', lambda: dict(actual_sha256=npa.SHA256))
    monkeypatch.setattr(cue_service, 'session', lambda: nullcontext(DummyClient()))
    monkeypatch.setattr(npa, 'generate_phrases', lambda *a, **k: dict(
        status='ok',
        reason=None,
        phrases=[dict(start_s=0., end_s=10., kind=1, mood=2, label='Intro')],
        terminal_beat=16,
        reader_backend='hpg-libsndfile',
        raw_result=dict(input_grid=dict(
            bpm_hundredths=12000, offset_ms=0, bar_position=1, key_index=0,
        )),
    ))

    result = npa._analyze_track_phrases(
        'track.wav',
        bpm=120.0,
        duration=120.0,
        first_downbeat=0.0,
        grid_usable=True,
        usage_blocked=False,
        imported_phrases=[],
        reference_grid=[],
        grid_source='audio',
    )
    assert result['status'] == 'unavailable'
    assert result['reason'] == 'invalid_native_snapshot'
    assert result['reader_backend'] is None
    npa.validate_snapshot(result, duration=120.0, grid_verified=True, usage_blocked=False)
