"""Historische Kernanalysen nur bei vollständiger Herkunft wiederverwenden."""
import sqlite3

import pytest

from hpg_core import caching
from hpg_core.ai_models import cue_service, deep_features
from hpg_core.models import Track


@pytest.mark.parametrize('refresh', [False, True])
def test_cached_feature_timeout_needs_explicit_retry(tmp_path, monkeypatch, refresh):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from hpg_core import analysis
    from hpg_core.ai_models import deep_feature_runtime, native_track_beats

    source = tmp_path / 'cached.wav'
    source.write_bytes(b'identity-only fixture')
    monkeypatch.setattr(analysis, '_get_file_duration', lambda *args: 300.)
    monkeypatch.setattr(analysis, 'get_rekordbox_importer', lambda: SimpleNamespace(
        get_track_data=lambda *args: None, get_track_signature=lambda *args: 'rb'))
    monkeypatch.setattr(cue_service, 'core_fingerprint', lambda: 'a' * 64)
    track = Track(filePath=str(source), fileName=source.name,
                  analysis_mode='librosa_full_or_tail')
    track.stem_analysis = deep_features._empty(
        'stems', track.duration, 'b' * 64, 'unavailable', 'service_error:TimeoutError')
    track.embedding_analysis = deep_features._empty(
        'embedding', track.duration, 'c' * 64, 'unavailable', 'service_error:TimeoutError')
    monkeypatch.setattr(analysis, 'get_cached_track', Mock(return_value=track))
    monkeypatch.setattr(native_track_beats, 'needs_refiner_repair', lambda *args: False)
    needs_refresh = Mock(return_value=True)
    attach = Mock()
    analyze_audio = Mock(side_effect=AssertionError('cached track decoded again'))
    monkeypatch.setattr(deep_features, 'needs_refresh', needs_refresh)
    monkeypatch.setattr(deep_feature_runtime, 'attach', attach)
    monkeypatch.setattr(analysis, '_analyze_audio_path', analyze_audio)
    monkeypatch.setattr(analysis, 'cache_track', Mock(return_value=True))

    kwargs = {'refresh_cached_features': True} if refresh else {}
    for _ in range(2):
        assert analysis.analyze_track(str(source), **kwargs) is track
    assert track.analysis_origin == 'cache'
    analyze_audio.assert_not_called()
    if refresh:
        assert attach.call_count == 2
        assert needs_refresh.call_count == 2
    else:
        attach.assert_not_called()
        needs_refresh.assert_not_called()
        assert track.stem_analysis['reason'] == 'service_error:TimeoutError'


@pytest.mark.parametrize('cached', [True, False])
def test_reuse_analyzes_only_tracks_without_cached_analysis(tmp_path, monkeypatch, cached):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from hpg_core import analysis
    from hpg_core.ai_models import native_track_beats

    source = tmp_path / 'source.wav'
    source.write_bytes(b'identity-only fixture')
    monkeypatch.setattr(analysis, '_get_file_duration', lambda *args: 300.)
    monkeypatch.setattr(analysis, 'get_rekordbox_importer', lambda: SimpleNamespace(
        get_track_data=lambda *args: None, get_track_signature=lambda *args: 'rb'))
    monkeypatch.setattr(cue_service, 'core_fingerprint', lambda: 'a' * 64)
    track = Track(filePath=str(source), fileName=source.name,
                  analysis_mode='librosa_full_or_tail')
    read = Mock(return_value=track if cached else None)
    migrate = Mock(return_value=None)
    fresh = Mock(return_value=track)
    monkeypatch.setattr(analysis, 'get_cached_track', read)
    monkeypatch.setattr(analysis, 'get_legacy_cached_core', migrate)
    monkeypatch.setattr(analysis, '_analyze_audio_path', fresh)
    monkeypatch.setattr(native_track_beats, 'needs_refiner_repair', lambda *args: False)
    monkeypatch.setattr(deep_features, 'needs_refresh', lambda *args: False)

    assert analysis.analyze_track(str(source)) is track
    read.assert_called_once()
    if cached:
        fresh.assert_not_called()
        migrate.assert_not_called()
        assert track.analysis_origin == 'cache'
    else:
        fresh.assert_called_once()
        migrate.assert_called_once()


@pytest.mark.parametrize('policy', ['fresh', 'reuse'])
def test_analysis_routes_fresh_and_migrated_core_separately(tmp_path, monkeypatch, policy):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from hpg_core import analysis
    source = tmp_path/'source.wav'
    source.write_bytes(b'identity-only fixture')
    monkeypatch.setattr(analysis, '_get_file_duration', lambda *a: 300.)
    monkeypatch.setattr(analysis, 'get_rekordbox_importer', lambda: SimpleNamespace(
        get_track_data=lambda *a: None, get_track_signature=lambda *a: 'rb'))
    monkeypatch.setattr(cue_service, 'core_fingerprint', lambda: 'a'*64)
    track = Track(filePath=str(source), fileName=source.name, analysis_mode='librosa_full_or_tail')
    read = Mock(return_value=None)
    migrate = Mock(return_value=track)
    write = Mock(return_value=True)
    fresh = Mock(return_value=track)
    monkeypatch.setattr(analysis, 'get_cached_track', read)
    monkeypatch.setattr(analysis, 'get_legacy_cached_core', migrate)
    monkeypatch.setattr(analysis, 'cache_track', write)
    monkeypatch.setattr(analysis, '_analyze_audio_path', fresh)
    monkeypatch.setattr(deep_features, 'needs_refresh', lambda *a: False)
    assert analysis.analyze_track(str(source), cache_policy=policy) is track
    if policy == 'fresh':
        read.assert_not_called()
        migrate.assert_not_called()
        write.assert_not_called()
        fresh.assert_called_once()
        assert fresh.call_args.kwargs['cache_policy'] == 'fresh'
    else:
        migrate.assert_called_once_with(str(source), 'rb', 'a'*64)
        write.assert_called_once()
        fresh.assert_not_called()
        assert track.analysis_origin == 'cache'


@pytest.mark.parametrize('mutation', ['none', 'source', 'rekordbox', 'core', 'schema', 'path_spelling'])
def test_legacy_core_migration_is_bound_and_preserves_old_row(tmp_path, monkeypatch, mutation):
    monkeypatch.setattr(caching, 'CACHE_FILE', str(tmp_path/'cache.db'))
    monkeypatch.setattr(caching, 'LOCK_FILE', str(tmp_path/'cache.lock'))
    caching.init_cache()
    source = tmp_path/'source.wav'
    source.write_bytes(b'identity-only fixture')
    identities = {'stems': 'a'*64, 'embedding': 'b'*64}
    monkeypatch.setattr(deep_features, 'config_fingerprint', lambda: identities)
    old = cue_service.fingerprint()
    core = cue_service.core_fingerprint()
    track = Track(filePath=str(source), fileName=source.name, duration=300., bpm=128.,
                  analysis_mode='librosa_full_or_tail')
    track.rekordbox_signature = 'rb|neural:' + old
    track.neural_analysis = dict(version=2, fingerprint=old, windows=[], beat_windows=[])
    track.stem_analysis = deep_features._empty('stems', 300., identities['stems'], 'unavailable', 'fixture')
    track.embedding_analysis = deep_features._empty('embedding', 300., identities['embedding'], 'unavailable', 'fixture')
    key = caching.generate_cache_key(str(source), track.rekordbox_signature)
    assert caching.cache_track(key, track)
    identities = {'stems': 'c'*64, 'embedding': 'd'*64}
    rb = 'changed' if mutation == 'rekordbox' else 'rb'
    if mutation == 'source':
        source.write_bytes(b'changed source')
    if mutation == 'core':
        monkeypatch.setattr(cue_service, '_runtime_versions', lambda: {'changed': 'runtime'})
        core = cue_service.core_fingerprint()
    if mutation == 'schema':
        with sqlite3.connect(caching.CACHE_FILE) as connection:
            connection.execute('UPDATE cache SET data = ? WHERE key = ?', ('{}', key))
    if mutation == 'path_spelling':
        with sqlite3.connect(caching.CACHE_FILE) as connection:
            connection.execute('UPDATE cache SET filepath = ? WHERE key = ?', (str(source).replace('\\', '/').upper(), key))
    with sqlite3.connect(caching.CACHE_FILE) as connection:
        before = connection.execute('SELECT key, data FROM cache ORDER BY key').fetchall()
    migrated = caching.get_legacy_cached_core(str(source), rb, core)
    if mutation in {'none', 'path_spelling'}:
        assert migrated is not None
        assert migrated.rekordbox_signature == 'rb|neural:' + core
        assert migrated.neural_analysis['fingerprint'] == core
        assert migrated.bpm == track.bpm
    else:
        assert migrated is None
    with sqlite3.connect(caching.CACHE_FILE) as connection:
        assert connection.execute('SELECT key, data FROM cache ORDER BY key').fetchall() == before

@pytest.mark.parametrize('state', ['hit', 'miss', 'repair', 'invalid_mode', 'corrupt'])
def test_only_reads_without_decode_inference_or_writes(tmp_path, monkeypatch, state):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from hpg_core import analysis
    from hpg_core.ai_models import deep_feature_runtime, native_track_beats
    source = tmp_path / 'source.wav'
    source.write_bytes(b'identity-only fixture')
    dbpath = tmp_path / 'readonly.db'
    monkeypatch.setattr(caching, 'CACHE_FILE', str(dbpath))
    monkeypatch.setattr(cue_service, 'core_fingerprint', lambda: 'a' * 64)
    monkeypatch.setattr(analysis, 'get_rekordbox_importer', lambda: SimpleNamespace(
        get_track_data=lambda *a: None, get_track_signature=lambda *a: 'rb'))
    track = Track(filePath=str(source), fileName=source.name,
                  analysis_mode='unknown' if state == 'invalid_mode' else 'librosa_full_or_tail')
    track.rekordbox_signature = 'rb|neural:' + 'a' * 64
    key = caching.generate_cache_key(str(source), track.rekordbox_signature)
    with sqlite3.connect(dbpath) as db:
        db.execute('CREATE TABLE cache (key TEXT, version INTEGER, data TEXT)')
        if state != 'miss':
            db.execute('INSERT INTO cache VALUES (?, ?, ?)',
                       (key, caching.CACHE_VERSION, '{broken' if state == 'corrupt' else '{}'))
    before = dbpath.read_bytes()
    monkeypatch.setattr(caching, 'dict_to_track', lambda data: track)
    monkeypatch.setattr(native_track_beats, 'needs_refiner_repair', lambda *a: state == 'repair')
    forbidden = Mock(side_effect=AssertionError('cache-only performed work'))
    for name in ('_get_file_duration', '_analyze_audio_path', '_analyze_rekordbox_path',
                 'get_cached_track', 'get_legacy_cached_core', 'cache_track'):
        monkeypatch.setattr(analysis, name, forbidden)
    monkeypatch.setattr(deep_feature_runtime, 'attach', forbidden)
    result = analysis.analyze_track(str(source), cache_policy='only', refresh_cached_features=True)
    assert result is (track if state == 'hit' else None)
    if result is not None:
        assert result.analysis_origin == 'cache'
    forbidden.assert_not_called()
    assert dbpath.read_bytes() == before


def test_parallel_accepts_only_policy():
    from hpg_core.parallel_analyzer import ParallelAnalyzer
    assert ParallelAnalyzer().analyze_files([], cache_policy='only') == []
