"""Fingerprint nutzt die vollständige Poolkonfiguration, ohne model_config() erneut auszuwerten."""
from types import SimpleNamespace

import pytest

from hpg_core.ai_models import cue_service as cs


@pytest.fixture(autouse=True)
def _no_store(monkeypatch):
    monkeypatch.setenv('HPG_MODEL_STORE_DIR', 'off')


@pytest.fixture
def complete_config(tmp_path):
    return dict(samplecnn_path=str(tmp_path / 'a.onnx'), cue_model_path=str(tmp_path / 'b.onnx'),
                prefer_directml=True, beat_model7_path=str(tmp_path / 'm7'), beat_model8_path=str(tmp_path / 'm8'))


@pytest.fixture
def counter(monkeypatch):
    calls = []
    real = cs.model_config
    monkeypatch.setattr(cs, 'model_config', lambda: (calls.append(1), real())[1])
    return calls


def _pool(monkeypatch, config):
    monkeypatch.setattr(cs, '_pool_client', SimpleNamespace(config=config))


def test_complete_pool_config_skips_model_config(monkeypatch, complete_config, counter):
    _pool(monkeypatch, complete_config)
    pooled = cs.core_fingerprint()
    full = cs.fingerprint()
    assert counter == []
    monkeypatch.setattr(cs, '_pool_client', None)
    assert cs.core_fingerprint(dict(complete_config)) == pooled  # gleicher Wert wie über den Merge-Pfad
    assert full == cs.fingerprint(dict(complete_config))


def test_fingerprint_equals_old_merge_result(monkeypatch, complete_config, counter):
    _pool(monkeypatch, complete_config)
    new = cs.core_fingerprint()
    monkeypatch.setattr(cs, '_pool_client', None)
    old_style = cs.core_fingerprint(dict(cs.model_config(), **complete_config))  # bisheriges Ergebnis
    assert new == old_style


def test_partial_override_still_merges_with_model_config(monkeypatch, tmp_path, complete_config, counter):
    partial = {'samplecnn_path': complete_config['samplecnn_path']}
    _pool(monkeypatch, partial)
    merged = cs.core_fingerprint()
    assert counter == [1]
    expected = dict(cs.model_config(), **partial)
    monkeypatch.setattr(cs, '_pool_client', None)
    assert cs.core_fingerprint(expected) == merged


def test_without_pool_or_config_model_config_is_used(monkeypatch, counter):
    monkeypatch.setattr(cs, '_pool_client', None)
    cs.core_fingerprint()
    assert counter == [1]
    _pool(monkeypatch, {})  # leere Poolkonfiguration
    cs.core_fingerprint()
    assert counter == [1, 1]


def test_model_bytes_are_still_hashed_fresh(monkeypatch, tmp_path, complete_config):
    _pool(monkeypatch, complete_config)
    first = cs.core_fingerprint()
    sample = tmp_path / 'a.onnx'
    sample.write_bytes(b'x' * 10)
    second = cs.core_fingerprint()
    sample.write_bytes(b'y' * 10)  # gleiche Größe, andere Bytes
    assert len({first, second, cs.core_fingerprint()}) == 3


def test_old_native_switches_and_program_files_do_not_change_the_cache_identity(
        monkeypatch, complete_config):
    """Der entfernte EXE-Weg darf den Cache-Schluessel weder erzeugen noch aendern."""
    names = ('HPG_NATIVE_BEAT', 'HPG_NATIVE_PHRASE', 'HPG_NATIVE_PHRASE_FLAGS', 'HPG_NATIVE_BEAT_MODE')
    for name in names:
        monkeypatch.delenv(name, raising=False)
    clean = cs.core_fingerprint(dict(complete_config))
    for value, flags, mode in (('0', '000', '3'), ('1', '011', '4')):
        monkeypatch.setenv('HPG_NATIVE_BEAT', value)
        monkeypatch.setenv('HPG_NATIVE_PHRASE', value)
        monkeypatch.setenv('HPG_NATIVE_PHRASE_FLAGS', flags)
        monkeypatch.setenv('HPG_NATIVE_BEAT_MODE', mode)
        assert cs.core_fingerprint(dict(complete_config)) == clean


def test_reader_contract_change_invalidates_core_and_full_fingerprint(monkeypatch, complete_config):
    from hpg_core.ai_models import native_audio_reader
    core, full = cs.core_fingerprint(dict(complete_config)), cs.fingerprint(dict(complete_config))
    monkeypatch.setattr(native_audio_reader, 'CONTRACT', native_audio_reader.CONTRACT + '-next')
    assert cs.core_fingerprint(dict(complete_config)) != core
    assert cs.fingerprint(dict(complete_config)) != full


def test_fingerprint_is_stable_and_has_no_native_exe_identity(complete_config):
    components = cs._fingerprint_components(dict(complete_config))
    assert 'native_phrase' not in components and 'native_beat' not in components
    assert components['reader'] and 'rb-7.2.19' not in str(components['reader'])
    assert cs.core_fingerprint(dict(complete_config)) == cs.core_fingerprint(dict(complete_config))
    assert cs.fingerprint(dict(complete_config)) == cs.fingerprint(dict(complete_config))
    assert cs.core_fingerprint(dict(complete_config)) != cs.fingerprint(dict(complete_config))
