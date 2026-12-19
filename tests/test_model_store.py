"""Tests der HPG-eigenen Modellkopie; nur Fake-Dateien unter tmp_path."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import logging
import os
import shutil
import time

import pytest

from hpg_core.ai_models import model_store as ms
from hpg_core.ai_models import cue_service as cs


def _sha(data):
    return hashlib.sha256(data).hexdigest()


FILES = {
    'cue': {'samplecnn.onnx': b'sample', 'cue_prediction_model_no_abs_position.onnx': b'cue'},
    'model7': {'saved_model.pb': b'm7-pb', 'variables/variables.index': b'm7-idx'},
    'model8': {'saved_model.pb': b'm8-pb', 'variables/variables.index': b'm8-idx'},
}
EXPECTED = {unit: {name: _sha(data) for name, data in files.items()} for unit, files in FILES.items()}


def sd(store, unit, index=1):
    """Erwarteter Pfad der Kopie einer Einheit (inhaltsadressiert)."""
    return ms._candidate(store / ms._unit_subdir(unit), ms.manifest_id(EXPECTED[unit]), index)


def _write_unit(directory, unit, overrides=None):
    for name, data in FILES[unit].items():
        target = ms._file(directory, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((overrides or {}).get(name, data))


def _rekordbox(tmp_path, version='7.3.0', overrides=None):
    root = tmp_path / 'rb' / f'rekordbox {version}'
    _write_unit(root / 'models' / 'detect_cue_model', 'cue', overrides)
    _write_unit(root / 'models' / 'detect_beat' / 'model7', 'model7', overrides)
    _write_unit(root / 'models' / 'detect_beat' / 'model8', 'model8', overrides)
    return root


def _no_staging_left(store):
    return not [p for p in store.rglob('*') if p.name.startswith('.staging-')]


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    ms.reset_state()
    for name in ('HPG_CUE_MODEL_DIR', 'HPG_BEAT_MODEL_DIR', 'HPG_EMBEDDING_MODEL', ms.STORE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'no-real-appdata'))
    yield
    ms.reset_state()


def _resolve(root, store, **kwargs):
    environ = {ms.STORE_ENV: str(store)}
    environ.update(kwargs)
    return ms.resolve_model_dirs(root, environ=environ, expected=EXPECTED)


def _assert_valid(path, unit):
    assert ms.check_unit(path, EXPECTED[unit])[0], path


def test_env_wins_unchanged(tmp_path):
    root = _rekordbox(tmp_path)
    store = tmp_path / 'store'
    dirs = _resolve(root, store, HPG_CUE_MODEL_DIR=str(tmp_path / 'cue-env'),
                    HPG_BEAT_MODEL_DIR=str(tmp_path / 'beat-env'))
    assert dirs == ms.ModelDirs(tmp_path / 'cue-env', tmp_path / 'beat-env' / 'model7',
                                tmp_path / 'beat-env' / 'model8')
    assert not store.exists()


def test_env_only_for_one_group_leaves_other_to_store(tmp_path):
    root = _rekordbox(tmp_path)
    store = tmp_path / 'store'
    dirs = _resolve(root, store, HPG_CUE_MODEL_DIR=str(tmp_path / 'cue-env'))
    assert dirs.cue == tmp_path / 'cue-env'
    assert dirs.model7 == sd(store, 'model7')
    assert not (store / 'cue').exists()


def test_first_use_copies_and_then_uses_copy(tmp_path):
    root = _rekordbox(tmp_path)
    store = tmp_path / 'store'
    dirs = _resolve(root, store)
    assert dirs == ms.ModelDirs(sd(store, 'cue'), sd(store, 'model7'), sd(store, 'model8'))
    for unit, files in FILES.items():
        for name, data in files.items():
            assert ms._file(sd(store, unit), name).read_bytes() == data
    assert _no_staging_left(store)
    # Rekordbox verschwindet: Kopie bleibt die Quelle
    ms.reset_state()
    shutil.rmtree(tmp_path / 'rb')
    assert _resolve(root, store) == dirs


def test_valid_copy_wins_over_installation(tmp_path):
    root = _rekordbox(tmp_path)
    store = tmp_path / 'store'
    for unit in FILES:
        _write_unit(sd(store, unit), unit)
    dirs = _resolve(root, store)
    assert dirs.cue == sd(store, 'cue')
    assert dirs.model8 == sd(store, 'model8')


def test_changed_rekordbox_keeps_copy_and_warns_once(tmp_path, caplog):
    store = tmp_path / 'store'
    _resolve(_rekordbox(tmp_path), store)
    ms.reset_state()
    new_root = _rekordbox(tmp_path, '8.0.0', overrides={'saved_model.pb': b'neu', 'samplecnn.onnx': b'neu'})
    with caplog.at_level(logging.WARNING, logger=ms.logger.name):
        first = _resolve(new_root, store)
        second = _resolve(new_root, store)
    assert first == second == ms.ModelDirs(sd(store, 'cue'), sd(store, 'model7'), sd(store, 'model8'))
    assert (sd(store, 'cue') / 'samplecnn.onnx').read_bytes() == b'sample'
    assert (sd(store, 'model7') / 'saved_model.pb').read_bytes() == b'm7-pb'
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 3  # cue, model7, model8 je genau einmal
    assert all('8.0.0' in text and 'Pruefsumme weicht ab' in text for text in warnings)


def test_changed_rekordbox_without_copy_is_not_copied(tmp_path, caplog):
    root = _rekordbox(tmp_path, overrides={'samplecnn.onnx': b'neu'})
    store = tmp_path / 'store'
    with caplog.at_level(logging.WARNING, logger=ms.logger.name):
        dirs = _resolve(root, store)
    assert dirs.cue == root / 'models' / 'detect_cue_model'
    assert not (store / 'cue').exists()
    assert dirs.model7 == sd(store, 'model7')  # unveränderte Einheiten werden übernommen
    assert any('samplecnn.onnx' in r.getMessage() for r in caplog.records)


def test_broken_copy_is_never_valid_and_gets_a_new_name(tmp_path):
    root = _rekordbox(tmp_path)
    store = tmp_path / 'store'
    _write_unit(sd(store, 'cue'), 'cue')
    (sd(store, 'cue') / 'samplecnn.onnx').write_bytes(b'halb')  # kaputt
    sd(store, 'model7').mkdir(parents=True)
    (sd(store, 'model7') / 'saved_model.pb').write_bytes(b'm7-pb')  # halb: Index fehlt
    dirs = _resolve(root, store)
    assert dirs.cue == sd(store, 'cue', 2) and dirs.model7 == sd(store, 'model7', 2)
    _assert_valid(dirs.cue, 'cue')
    _assert_valid(dirs.model7, 'model7')
    # die ungültigen Altordner bleiben unangetastet liegen
    assert (sd(store, 'cue') / 'samplecnn.onnx').read_bytes() == b'halb'
    assert sorted(p.name for p in sd(store, 'model7').iterdir()) == ['saved_model.pb']
    assert _no_staging_left(store)


def test_broken_copy_without_rekordbox_falls_back_to_installation_path(tmp_path):
    root = tmp_path / 'rb' / 'rekordbox 9.9.9'  # nicht vorhanden
    store = tmp_path / 'store'
    _write_unit(sd(store, 'cue'), 'cue')
    (sd(store, 'cue') / 'samplecnn.onnx').write_bytes(b'halb')
    dirs = _resolve(root, store)
    assert dirs.cue == root / 'models' / 'detect_cue_model'
    assert (sd(store, 'cue') / 'samplecnn.onnx').read_bytes() == b'halb'  # nichts angefasst


def test_copy_error_falls_back_without_crash_and_leaves_no_partial_copy(tmp_path, monkeypatch, caplog):
    root = _rekordbox(tmp_path)
    store = tmp_path / 'store'

    def full_disk(source, target, sha):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b'ha')
        raise OSError(28, 'No space left on device')
    monkeypatch.setattr(ms, '_copy_verified', full_disk)
    with caplog.at_level(logging.WARNING, logger=ms.logger.name):
        dirs = _resolve(root, store)
        _resolve(root, store)
    assert dirs == ms.ModelDirs(root / 'models' / 'detect_cue_model',
                                root / 'models' / 'detect_beat' / 'model7',
                                root / 'models' / 'detect_beat' / 'model8')
    assert not [p for p in store.rglob('*') if p.is_file()]
    assert sum('konnten nicht' in r.getMessage() for r in caplog.records) == 3  # kein Retry je Aufruf


def test_unwritable_store_location_does_not_crash(tmp_path):
    root = _rekordbox(tmp_path)
    blocker = tmp_path / 'blocker'
    blocker.write_text('datei statt ordner')
    dirs = _resolve(root, blocker / 'store')
    assert dirs.cue == root / 'models' / 'detect_cue_model'


def test_source_changing_during_copy_is_rejected(tmp_path):
    source = tmp_path / 'src'
    _write_unit(source, 'model7', overrides={'saved_model.pb': b'anders'})
    with pytest.raises(ValueError):
        ms._ingest(source, tmp_path / 'store' / 'model7', EXPECTED['model7'])
    assert list((tmp_path / 'store' / 'model7').iterdir()) == []


def test_store_root_switches(tmp_path):
    assert ms.store_root({'LOCALAPPDATA': str(tmp_path)}) == tmp_path / 'HPG' / 'rekordbox_models'
    assert ms.store_root({}) is None
    assert ms.store_root({'LOCALAPPDATA': str(tmp_path), ms.STORE_ENV: str(tmp_path / 'x')}) == tmp_path / 'x'
    for value in ('off', 'OFF', '0', ''):
        assert ms.store_root({'LOCALAPPDATA': str(tmp_path), ms.STORE_ENV: value}) is None


def test_disabled_store_uses_installation(tmp_path):
    root = _rekordbox(tmp_path)
    dirs = ms.resolve_model_dirs(root, environ={ms.STORE_ENV: 'off'}, expected=EXPECTED)
    assert dirs.cue == root / 'models' / 'detect_cue_model'


def test_default_expected_matches_predictor_hashes():
    from hpg_core.ai_models import beat_predictor, cue_predictor
    expected = ms.default_expected()
    assert expected['cue']['samplecnn.onnx'] == cue_predictor.MODEL_HASHES['samplecnn']
    assert expected['cue']['cue_prediction_model_no_abs_position.onnx'] == cue_predictor.MODEL_HASHES['cue']
    assert expected['model7'] == beat_predictor.MODEL_HASHES['model7']
    assert len(expected['model8']) == 4
    assert expected['embed_model'] == ms.EMBED_MODEL_HASHES


@pytest.fixture
def embedding_source(tmp_path):
    root = tmp_path / 'rekordbox 7.3.0'
    source = root / 'models' / 'embed_model'
    source.mkdir(parents=True)
    expected = {}
    for name in ms.EMBED_MODEL_HASHES:
        data = name.encode('ascii')
        (source / name).write_bytes(data)
        expected[name] = _sha(data)
    return root, {ms.STORE_ENV: str(tmp_path / 'store')}, expected


def test_embedding_ingest_and_reuse_without_installation(embedding_source, tmp_path, monkeypatch):
    root, env, expected = embedding_source
    path = ms.resolve_embedding_model(root, env, expected)
    assert path == tmp_path / 'store' / 'embed_model' / ms.manifest_id(expected) / 'cnn_embedding.onnx'
    assert ms.check_unit(path.parent, expected)[0]
    monkeypatch.setattr(ms, '_ingest', lambda *args: pytest.fail('duplicate ingest'))
    ms.reset_state()
    assert ms.resolve_embedding_model(tmp_path / 'missing', env, expected) == path
    (root / 'models' / 'embed_model' / 'model_energy.onnx').write_bytes(b'update')
    assert ms.resolve_embedding_model(root, env, expected) == path
    assert ms.check_unit(path.parent, expected)[0]
    override = tmp_path / 'custom' / 'embedding.onnx'
    env['HPG_EMBEDDING_MODEL'] = str(override)
    assert ms.resolve_embedding_model(root, env, expected) == override


def test_deep_config_keeps_all_five_paths_after_update(embedding_source, tmp_path, monkeypatch):
    from hpg_core.ai_models import deep_features
    root, env, expected = embedding_source
    monkeypatch.setattr(ms, 'EMBED_MODEL_HASHES', expected)
    monkeypatch.setenv(ms.STORE_ENV, env[ms.STORE_ENV])
    monkeypatch.setenv('HPG_REKORDBOX_ROOT', str(root))
    monkeypatch.setenv('HPG_EMBEDDINGS', '1')
    settings = deep_features.config()
    directory = tmp_path / 'store' / 'embed_model' / ms.manifest_id(expected)
    assert {settings[key] for key in ('embedding_model', 'energy_model', *deep_features.UMAP_HASHES)} == {
        str(directory / name) for name in expected}
    before = deep_features.config_fingerprint(settings)
    ms.reset_state()
    monkeypatch.setenv('HPG_REKORDBOX_ROOT', str(tmp_path / 'missing'))
    assert deep_features.config() == settings
    assert deep_features.config_fingerprint() == before


@pytest.mark.parametrize('filename', list(ms.EMBED_MODEL_HASHES))
def test_embedding_wrong_hash_never_published(embedding_source, tmp_path, caplog, filename):
    root, env, expected = embedding_source
    source = root / 'models' / 'embed_model'
    (source / filename).write_bytes(b'changed')
    for _ in range(2):
        path = ms.resolve_embedding_model(root, env, expected)
        assert not ms.check_unit(path.parent, expected)[0]
    assert not (tmp_path / 'store' / 'embed_model').exists()
    assert len([r for r in caplog.records if filename in r.message]) == 1


def test_model_config_uses_store_and_survives_store_errors(tmp_path, monkeypatch):
    root = _rekordbox(tmp_path)
    store = tmp_path / 'store'
    monkeypatch.setattr(cs, 'REKORDBOX_ROOT', root)
    monkeypatch.setenv(ms.STORE_ENV, str(store))
    monkeypatch.setattr(ms, 'default_expected', lambda: EXPECTED)
    config = cs.model_config()
    assert config['samplecnn_path'] == str(sd(store, 'cue') / 'samplecnn.onnx')
    assert config['beat_model7_path'] == str(sd(store, 'model7'))
    assert cs.model_config() == config

    def boom(*args, **kwargs):
        raise RuntimeError('kaputt')
    monkeypatch.setattr(ms, 'resolve_model_dirs', boom)
    fallback = cs.model_config()
    assert fallback['samplecnn_path'] == str(root / 'models' / 'detect_cue_model' / 'samplecnn.onnx')
    assert fallback['beat_model8_path'] == str(root / 'models' / 'detect_beat' / 'model8')


def test_model_config_env_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv('HPG_CUE_MODEL_DIR', str(tmp_path / 'c'))
    monkeypatch.setenv('HPG_BEAT_MODEL_DIR', str(tmp_path / 'b'))
    monkeypatch.setenv(ms.STORE_ENV, str(tmp_path / 'store'))
    config = cs.model_config()
    assert config['cue_model_path'] == str(tmp_path / 'c' / 'cue_prediction_model_no_abs_position.onnx')
    assert config['beat_model7_path'] == str(tmp_path / 'b' / 'model7')
    assert not (tmp_path / 'store').exists()


# --- Review-Fixes -----------------------------------------------------------------

def _tree(path):
    return {str(p.relative_to(path)): (p.read_bytes() if p.is_file() else None) for p in path.rglob('*')}


def test_review1_foreign_and_invalid_content_is_never_moved_or_deleted(tmp_path, monkeypatch):
    """Vorhandene fremde/ungültige Ordner bleiben byteidentisch; HPG bewegt nur Eigenes."""
    root = _rekordbox(tmp_path)
    store = tmp_path / 'store'
    for sub in ('cue', 'beat/model7', 'beat/model8'):
        foreign = store / sub
        (foreign / 'sub').mkdir(parents=True)
        (foreign / 'meine_datei.txt').write_bytes(b'fremd')
        (foreign / 'sub' / 'x.bin').write_bytes(b'fremd2')
    before = _tree(store)
    touched = []
    real_rename, real_replace, real_rmtree = os.rename, os.replace, shutil.rmtree
    monkeypatch.setattr(os, 'rename', lambda src, dst, *a, **k: (touched.append(('move', str(src))), real_rename(src, dst, *a, **k))[1])
    monkeypatch.setattr(os, 'replace', lambda src, dst, *a, **k: (touched.append(('move', str(src))), real_replace(src, dst, *a, **k))[1])
    monkeypatch.setattr(shutil, 'rmtree', lambda path, *a, **k: (touched.append(('rm', str(path))), real_rmtree(path, *a, **k))[1])
    dirs = _resolve(root, store)
    for unit, path in (('cue', dirs.cue), ('model7', dirs.model7), ('model8', dirs.model8)):
        _assert_valid(path, unit)
    after = _tree(store)
    assert all(after[key] == value for key, value in before.items())  # nichts verändert oder entfernt
    assert touched and all('.staging-' in item for _, item in touched), touched
    assert _no_staging_left(store)


def test_review2_vanished_copy_is_repaired_or_source_returned(tmp_path, monkeypatch):
    """Kein klebriger Erfolg: verschwindet die Kopie im selben Prozess, wird repariert."""
    root = _rekordbox(tmp_path)
    store = tmp_path / 'store'
    first = _resolve(root, store)
    shutil.rmtree(store)
    second = _resolve(root, store)
    assert second == first
    _assert_valid(second.cue, 'cue')
    # Kopie beschädigt UND Reparatur schlägt fehl: Quelle statt unbrauchbarem Store-Pfad
    (second.cue / 'samplecnn.onnx').write_bytes(b'kaputt')
    monkeypatch.setattr(ms, '_ingest', lambda *a, **k: (_ for _ in ()).throw(OSError('kein Platz')))
    third = _resolve(root, store)
    assert third.cue == root / 'models' / 'detect_cue_model'
    _assert_valid(third.cue, 'cue')


def test_review3_parallel_repair_never_loses_a_valid_copy(tmp_path):
    root = _rekordbox(tmp_path)
    store = tmp_path / 'store'
    sd(store, 'cue').mkdir(parents=True)
    (sd(store, 'cue') / 'samplecnn.onnx').write_bytes(b'halb')  # defekte Kopie, alle reparieren gleichzeitig
    results, errors = [], []

    def worker(_):
        try:
            for _ in range(5):
                path = _resolve(root, store).cue
                _assert_valid(path, 'cue')  # jeder gelieferte Pfad ist sofort gültig
                results.append(path)
        except BaseException as exc:  # noqa: BLE001 - im Test sammeln
            errors.append(repr(exc))
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(worker, range(8)))
    assert not errors, errors
    valid_dirs = [p for p in (store / 'cue').iterdir()
                  if not p.name.startswith('.') and ms.check_unit(p, EXPECTED['cue'])[0]]
    assert valid_dirs and set(results) <= set(valid_dirs)  # alle gelieferten Kopien existieren weiter
    assert _no_staging_left(store)
    assert (sd(store, 'cue') / 'samplecnn.onnx').read_bytes() == b'halb'  # fremdes Altziel unangetastet


def test_review3_simulated_race_other_process_wins_target(tmp_path, monkeypatch):
    """Anderer Prozess legt das Ziel zwischen Kopie und Umbenennen gültig an: seine Kopie bleibt."""
    source = tmp_path / 'src'
    _write_unit(source, 'cue', None)
    base = tmp_path / 'store' / 'cue'
    real = ms._copy_verified
    state = {'done': False}

    def copy_and_race(src, dst, sha):
        real(src, dst, sha)
        if not state['done']:
            state['done'] = True
            _write_unit(ms._candidate(base, ms.manifest_id(EXPECTED['cue']), 1), 'cue')
    monkeypatch.setattr(ms, '_copy_verified', copy_and_race)
    result = ms._ingest(source, base, EXPECTED['cue'])
    assert result == sd(tmp_path / 'store', 'cue')
    _assert_valid(result, 'cue')
    assert _no_staging_left(tmp_path / 'store')


def test_review4_same_size_same_mtime_corruption_is_detected(tmp_path):
    root = _rekordbox(tmp_path)
    store = tmp_path / 'store'
    first = _resolve(root, store)
    target = first.cue / 'samplecnn.onnx'
    stat = target.stat()
    target.write_bytes(b'X' * stat.st_size)  # gleiche Größe, andere Bytes
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))  # gleicher Zeitstempel
    assert target.stat().st_size == stat.st_size and target.stat().st_mtime_ns == stat.st_mtime_ns
    second = _resolve(root, store)
    assert second.cue != first.cue
    _assert_valid(second.cue, 'cue')
    assert target.read_bytes() == b'X' * stat.st_size  # beschädigte Kopie bleibt liegen, nur nicht gewählt


def test_review4_fresh_check_time_for_real_sized_files(tmp_path, capsys):
    data = os.urandom(7_500_000)
    unit = {'big1.bin': _sha(data), 'big2.bin': _sha(data)}
    directory = tmp_path / 'u'
    directory.mkdir()
    (directory / 'big1.bin').write_bytes(data)
    (directory / 'big2.bin').write_bytes(data)
    start = time.perf_counter()
    assert ms.check_unit(directory, unit)[0]
    elapsed = time.perf_counter() - start
    with capsys.disabled():
        print(f'\nfrische Pruefung 15 MB: {elapsed * 1000:.0f} ms')
    assert elapsed < 2.0


# --- Review-Fixes 2 ---------------------------------------------------------------

def test_find_valid_sees_valid_variant_behind_gaps_and_non_directories(tmp_path):
    """Basis defekt, -2 ist eine Datei, -3 gültig, Quelle fehlt: -3 wird geliefert."""
    store = tmp_path / 'store'
    missing_root = tmp_path / 'rb' / 'rekordbox 9.9.9'  # Quelle fehlt
    _write_unit(sd(store, 'cue'), 'cue')
    (sd(store, 'cue') / 'samplecnn.onnx').write_bytes(b'halb')
    sd(store, 'cue', 2).write_bytes(b'ich bin eine Datei')
    _write_unit(sd(store, 'cue', 3), 'cue')
    assert ms.find_valid(store / 'cue', EXPECTED['cue'])[0] == sd(store, 'cue', 3)
    assert _resolve(missing_root, store).cue == sd(store, 'cue', 3)
    assert sd(store, 'cue', 2).read_bytes() == b'ich bin eine Datei'  # unangetastet


def test_find_valid_gap_variants_and_numeric_order(tmp_path):
    base = tmp_path / 'store' / 'cue'
    for index in (2, 10):
        _write_unit(ms._candidate(base, ms.manifest_id(EXPECTED['cue']), index), 'cue')
    (ms._candidate(base, ms.manifest_id(EXPECTED['cue']), 1)).write_bytes(b'datei')
    (base / 'fremd').mkdir()
    found, _ = ms.find_valid(base, EXPECTED['cue'])
    assert found.name.endswith('-2')  # numerisch 2 vor 10
    assert ms.find_valid(tmp_path / 'gibt-es-nicht', EXPECTED['cue']) == (None, '')
