"""Cachepfade der Kernanalyse: Wiederverwendung, Neuanalyse und Nur-Lesen."""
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
    from hpg_core.ai_models import native_track_beats

    source = tmp_path / 'cached.wav'
    source.write_bytes(b'identity-only fixture')
    monkeypatch.setattr(analysis, '_get_file_duration', lambda *args: 300.)
    monkeypatch.setattr(analysis, 'get_rekordbox_importer', lambda: SimpleNamespace(
        get_track_data=lambda *args: None, get_track_signature=lambda *args: 'rb'))
    monkeypatch.setattr(cue_service, 'core_fingerprint', lambda: 'a' * 64)
    track = Track(filePath=str(source), fileName=source.name,
                  analysis_mode='librosa_full_or_tail')
    track.embedding_analysis = deep_features._empty(
        'embedding', track.duration, 'c' * 64, 'unavailable', 'service_error:TimeoutError')
    monkeypatch.setattr(analysis, 'get_cached_track', Mock(return_value=track))
    monkeypatch.setattr(native_track_beats, 'needs_refiner_repair', lambda *args: False)
    needs_refresh = Mock(return_value=True)
    attach = Mock()
    analyze_audio = Mock(side_effect=AssertionError('cached track decoded again'))
    monkeypatch.setattr(deep_features, 'needs_refresh', needs_refresh)
    monkeypatch.setattr(deep_features, 'attach', attach)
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
        assert track.embedding_analysis['reason'] == 'service_error:TimeoutError'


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
    fresh = Mock(return_value=track)
    monkeypatch.setattr(analysis, 'get_cached_track', read)
    monkeypatch.setattr(analysis, '_analyze_audio_path', fresh)
    monkeypatch.setattr(native_track_beats, 'needs_refiner_repair', lambda *args: False)
    monkeypatch.setattr(deep_features, 'needs_refresh', lambda *args: False)

    assert analysis.analyze_track(str(source)) is track
    read.assert_called_once()
    if cached:
        fresh.assert_not_called()
        assert track.analysis_origin == 'cache'
    else:
        fresh.assert_called_once()


def test_fresh_policy_never_reads_the_cache(tmp_path, monkeypatch):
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
    write = Mock(return_value=True)
    fresh = Mock(return_value=track)
    monkeypatch.setattr(analysis, 'get_cached_track', read)
    monkeypatch.setattr(analysis, 'cache_track', write)
    monkeypatch.setattr(analysis, '_analyze_audio_path', fresh)

    assert analysis.analyze_track(str(source), cache_policy='fresh') is track
    read.assert_not_called()
    write.assert_not_called()
    fresh.assert_called_once()
    assert fresh.call_args.kwargs['cache_policy'] == 'fresh'


@pytest.mark.parametrize('state', ['hit', 'miss', 'repair', 'invalid_mode', 'corrupt', 'foreign_path'])
def test_only_reads_without_decode_inference_or_writes(tmp_path, monkeypatch, state):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from hpg_core import analysis
    from hpg_core.ai_models import native_track_beats
    source = tmp_path / 'source.wav'
    source.write_bytes(b'identity-only fixture')
    dbpath = tmp_path / 'readonly.db'
    monkeypatch.setattr(caching, 'CACHE_FILE', str(dbpath))
    monkeypatch.setattr(cue_service, 'core_fingerprint', lambda: 'a' * 64)
    monkeypatch.setattr(analysis, 'get_rekordbox_importer', lambda: SimpleNamespace(
        get_track_data=lambda *a: None, get_track_signature=lambda *a: 'rb'))
    track = Track(filePath=str(source), fileName=source.name,
                  analysis_mode='unknown' if state == 'invalid_mode' else 'librosa_full_or_tail')
    if state == 'foreign_path':
        track.filePath = str(tmp_path / 'other.wav')
    track.rekordbox_signature = 'rb|neural:' + 'a' * 64
    key = caching.generate_cache_key(str(source), track.rekordbox_signature)
    with sqlite3.connect(dbpath) as db:
        db.execute('CREATE TABLE cache (key TEXT, version INTEGER, filepath TEXT, data TEXT)')
        db.execute("INSERT INTO cache VALUES ('version', ?, 'system', 'metadata')",
                   (caching.CACHE_VERSION,))
        if state != 'miss':
            db.execute('INSERT INTO cache VALUES (?, ?, ?, ?)',
                       (key, caching.CACHE_VERSION, str(source),
                        '{broken' if state == 'corrupt' else '{}'))
    before = dbpath.read_bytes()
    monkeypatch.setattr(caching, 'dict_to_track', lambda data: track)
    monkeypatch.setattr(native_track_beats, 'needs_refiner_repair', lambda *a: state == 'repair')
    forbidden = Mock(side_effect=AssertionError('cache-only performed work'))
    for name in ('_get_file_duration', '_analyze_audio_path', '_analyze_rekordbox_path',
                 'get_cached_track', 'cache_track'):
        monkeypatch.setattr(analysis, name, forbidden)
    monkeypatch.setattr(deep_features, 'attach', forbidden)
    result = analysis.analyze_track(str(source), cache_policy='only', refresh_cached_features=True)
    assert result is (track if state == 'hit' else None)
    if result is not None:
        assert result.analysis_origin == 'cache'
    forbidden.assert_not_called()
    assert dbpath.read_bytes() == before


def test_regular_lookup_quarantines_payload_for_a_different_source(tmp_path, monkeypatch):
    source = tmp_path / 'source.wav'
    track = Track(filePath=str(source), fileName=source.name, bpm=120., duration=100.,
                  analysis_mode='librosa_full_or_tail',
                  analysis_coverage=[{"start": 0.0, "end": 100.0}], outro_covered=True)
    dbpath = tmp_path / 'cache.db'
    monkeypatch.setattr(caching, 'CACHE_FILE', str(dbpath))
    monkeypatch.setattr(caching, 'LOCK_FILE', str(tmp_path / 'cache.lock'))
    key = caching.generate_cache_key(str(source))
    assert caching.cache_track(key, track)
    assert caching.get_cached_track(key, str(source)) is not None
    with sqlite3.connect(dbpath) as db:
        db.execute("UPDATE cache SET filepath = ? WHERE key = ?", (str(tmp_path / 'other.wav'), key))
    assert caching.get_cached_track(key, str(source)) is None
    with sqlite3.connect(dbpath) as db:
        assert db.execute("SELECT count(*) FROM cache_quarantine").fetchone() == (1,)


def test_parallel_accepts_only_policy():
    from hpg_core.parallel_analyzer import ParallelAnalyzer
    assert ParallelAnalyzer().analyze_files([], cache_policy='only') == []
