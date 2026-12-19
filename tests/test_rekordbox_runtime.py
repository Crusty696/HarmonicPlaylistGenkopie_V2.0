"""Tests fuer update-sichere Rekordbox-Pfaderkennung und Modellstatus ohne Programmdateien."""
import hashlib
import logging
from pathlib import Path

import pytest

from hpg_core.ai_models import (
    beat_predictor,
    cue_predictor,
    cue_service,
    model_store,
    rekordbox_runtime,
)


def test_discover_rekordbox_root_picks_highest_installed_version(monkeypatch, tmp_path):
    monkeypatch.delenv('HPG_REKORDBOX_ROOT', raising=False)
    for version in ('rekordbox 7.2.20', 'rekordbox 7.2.9', 'rekordbox 7.3.1'):
        folder = tmp_path / version
        folder.mkdir()
        (folder / 'rekordbox.exe').write_bytes(b'exe')
    missing_default = tmp_path / 'rekordbox 7.2.19'

    found = rekordbox_runtime.discover_rekordbox_root(
        install_base=tmp_path,
        default_root=missing_default,
    )

    assert found == tmp_path / 'rekordbox 7.3.1'


def test_discover_rekordbox_root_uses_environment_before_any_scan(monkeypatch, tmp_path):
    monkeypatch.setenv('HPG_REKORDBOX_ROOT', str(tmp_path / 'custom'))

    found = rekordbox_runtime.discover_rekordbox_root(install_base=tmp_path, default_root=tmp_path / 'x')

    assert found == tmp_path / 'custom'


def test_runtime_has_no_binary_pin_or_exe_helpers():
    for name in ('pinned_native_exe_available', 'REKORDBOX_EXE', '_EXE_HASH_CACHE', '_native_exe',
                 '_exe_pin_state'):
        assert not hasattr(rekordbox_runtime, name)


EXE_PAYLOAD = b'rekordbox-7.2.20-binary'
BEAT_CONTENT = {'model7': b'beat-model7-pb', 'model8': b'beat-model8-pb'}
CUE_CONTENT = {
    'samplecnn': ('samplecnn.onnx', b'samplecnn-onnx'),
    'cue': ('cue_prediction_model_no_abs_position.onnx', b'cue-onnx'),
}
LOGGER_NAME = 'test.rekordbox_runtime'
OLD_SWITCHES = ('HPG_NATIVE_BEAT', 'HPG_NATIVE_PHRASE', 'HPG_NATIVE_PHRASE_FLAGS', 'HPG_NATIVE_BEAT_MODE')


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _expected_hashes():
    """Pruefsummen der Fake-Modelle, ohne Dateien zu schreiben."""
    beat_hashes = {model_id: {'saved_model.pb': _sha(payload)} for model_id, payload in BEAT_CONTENT.items()}
    cue_hashes = {key: _sha(payload) for key, (_, payload) in CUE_CONTENT.items()}
    return beat_hashes, cue_hashes


def _write_models(cue_dir: Path, beat_dirs: dict[str, Path]):
    """Schreibt gueltige Fake-Modelldateien in die angegebenen Ordner."""
    for model_id, payload in BEAT_CONTENT.items():
        beat_dirs[model_id].mkdir(parents=True, exist_ok=True)
        (beat_dirs[model_id] / 'saved_model.pb').write_bytes(payload)
    cue_dir.mkdir(parents=True, exist_ok=True)
    for name, payload in CUE_CONTENT.values():
        (cue_dir / name).write_bytes(payload)


def _install_fake_embed(monkeypatch, directory, content=b'cnn'):
    """Fake-Embeddingmodell (eine Datei) und passender Aufloeser, ohne echten Store."""
    from hpg_core.ai_models import deep_features  # noqa: F401  (bindet die echten Pruefsummen vor dem Patch)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'cnn_embedding.onnx').write_bytes(content)
    monkeypatch.setattr(model_store, 'EMBED_MODEL_HASHES', {'cnn_embedding.onnx': _sha(b'cnn')})
    monkeypatch.setattr(model_store, 'resolve_embedding_model',
                        lambda *a, **k: directory / 'cnn_embedding.onnx')


def _patch_sources(monkeypatch, install_base, rekordbox_root, beat_hashes, cue_hashes):
    """Biegt alle Quellen auf tmp_path um. Keine echte Rekordbox-Installation wird gelesen."""
    monkeypatch.setattr(rekordbox_runtime, 'REKORDBOX_INSTALL_BASE', install_base)
    monkeypatch.setattr(rekordbox_runtime, 'DEFAULT_REKORDBOX_ROOT', install_base / 'missing')
    monkeypatch.setattr(cue_service, 'REKORDBOX_ROOT', rekordbox_root)
    monkeypatch.setattr(beat_predictor, 'MODEL_HASHES', beat_hashes)
    monkeypatch.setattr(cue_predictor, 'MODEL_HASHES', cue_hashes)
    _install_fake_embed(monkeypatch, install_base.parent / 'embed-fake')
    for name in ('HPG_REKORDBOX_ROOT', 'HPG_CUE_MODEL_DIR', 'HPG_BEAT_MODEL_DIR', 'HPG_EMBEDDING_MODEL',
                 *OLD_SWITCHES):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('HPG_MODEL_STORE_DIR', 'off')
    monkeypatch.setenv('HPG_EMBEDDINGS', '1')
    monkeypatch.setattr(rekordbox_runtime, '_STATUS_LOGGED_PID', None)
    model_store.reset_state()


def _fake_rekordbox(monkeypatch, tmp_path):
    """Fake-Rekordbox 7.2.20 mit Modellen unter models/ und Programmdateien, alles in tmp_path."""
    base = tmp_path / 'install'
    root = base / 'rekordbox 7.2.20'
    exe = root / 'rekordbox.exe'
    root.mkdir(parents=True)
    exe.write_bytes(EXE_PAYLOAD)
    (root / 'tensorflow_cc.dll').write_bytes(b'tensorflow-dll')
    (root / 'libmpg123.dll').write_bytes(b'mpg123-dll')
    cue_dir = root / 'models' / 'detect_cue_model'
    beat_dir = root / 'models' / 'detect_beat'
    beat_hashes, cue_hashes = _expected_hashes()
    _write_models(cue_dir, {model_id: beat_dir / model_id for model_id in BEAT_CONTENT})
    _patch_sources(monkeypatch, base, root, beat_hashes, cue_hashes)
    return {'base': base, 'root': root, 'exe': exe, 'cue_dir': cue_dir, 'beat_dir': beat_dir}


def test_runtime_status_reports_ok_models_and_has_no_native_exe_part(monkeypatch, tmp_path):
    paths = _fake_rekordbox(monkeypatch, tmp_path)

    status = rekordbox_runtime.runtime_status()

    assert status['installationen'] == [
        {'version': '7.2.20', 'pfad': str(paths['root']), 'rekordbox_exe': True},
    ]
    assert status['gewaehlt'] == {'pfad': str(paths['root']), 'version': '7.2.20', 'rekordbox_exe': True}
    assert status['modelle'] == {'beat_model7': 'ok', 'beat_model8': 'ok', 'cue': 'ok', 'embed_model': 'ok'}
    assert status['modell_quellen'] == {'beat_model7': 'Rekordbox', 'beat_model8': 'Rekordbox', 'cue': 'Rekordbox', 'embed_model': 'Rekordbox'}
    assert status['ignorierte_umgebung'] == []
    assert 'exe' not in status
    assert status['summary'] == 'Rekordbox 7.2.20: Modelle ok (Rekordbox)'


def test_runtime_status_lists_all_versions_and_chooses_highest_with_exe(monkeypatch, tmp_path):
    paths = _fake_rekordbox(monkeypatch, tmp_path)
    base = paths['base']
    (base / 'rekordbox 7.3.1').mkdir()
    (base / 'rekordbox 7.2.9').mkdir()
    (base / 'rekordbox 7.2.9' / 'rekordbox.exe').write_bytes(b'exe-7.2.9')
    (base / 'Sonstiges').mkdir()

    status = rekordbox_runtime.runtime_status()

    assert [(row['version'], row['rekordbox_exe']) for row in status['installationen']] == [
        ('7.3.1', False),
        ('7.2.20', True),
        ('7.2.9', True),
    ]
    assert status['gewaehlt']['version'] == '7.2.20'


def test_runtime_status_flags_mismatched_and_missing_models(monkeypatch, tmp_path):
    paths = _fake_rekordbox(monkeypatch, tmp_path)
    (paths['beat_dir'] / 'model8' / 'saved_model.pb').write_bytes(b'tampered')
    (paths['cue_dir'] / 'samplecnn.onnx').unlink()

    status = rekordbox_runtime.runtime_status()

    assert status['modelle'] == {'beat_model7': 'ok', 'beat_model8': 'abweichend', 'cue': 'fehlt', 'embed_model': 'ok'}
    assert status['summary'] == 'Rekordbox 7.2.20: Modelle abweichend (beat_model8); fehlt (cue)'


def test_changed_program_files_and_dlls_do_not_change_status_or_cache_identity(monkeypatch, tmp_path):
    paths = _fake_rekordbox(monkeypatch, tmp_path)
    before_status = rekordbox_runtime.runtime_status()
    before_identity = cue_service.core_fingerprint()

    paths['exe'].write_bytes(b'ein ganz anderes Programm')
    (paths['root'] / 'tensorflow_cc.dll').write_bytes(b'veraenderte tensorflow dll')
    (paths['root'] / 'libmpg123.dll').unlink()

    assert rekordbox_runtime.runtime_status() == before_status
    assert cue_service.core_fingerprint() == before_identity


def test_unreadable_exe_does_not_matter(monkeypatch, tmp_path):
    _fake_rekordbox(monkeypatch, tmp_path)
    real_sha256_of = rekordbox_runtime._sha256_of

    def flaky(path):
        if Path(path).name == 'rekordbox.exe':
            raise OSError('gesperrt')
        return real_sha256_of(path)

    monkeypatch.setattr(rekordbox_runtime, '_sha256_of', flaky)

    assert rekordbox_runtime.runtime_status()['summary'] == 'Rekordbox 7.2.20: Modelle ok (Rekordbox)'


def test_missing_exe_in_install_folder_reports_not_found_but_keeps_models(monkeypatch, tmp_path):
    paths = _fake_rekordbox(monkeypatch, tmp_path)
    paths['exe'].unlink()

    status = rekordbox_runtime.runtime_status()

    assert status['gewaehlt']['version'] is None
    assert status['summary'] == 'Rekordbox nicht gefunden: Modelle ok (Rekordbox)'


def test_runtime_status_marks_unknown_fields_instead_of_raising(monkeypatch, tmp_path):
    _fake_rekordbox(monkeypatch, tmp_path)

    def broken(*_args, **_kwargs):
        raise OSError('simulierter Lesefehler')

    monkeypatch.setattr(rekordbox_runtime, '_installations', broken)
    monkeypatch.setattr(rekordbox_runtime, '_sha256_of', broken)

    status = rekordbox_runtime.runtime_status()

    assert status['installationen'] is None
    assert status['modelle'] == {'beat_model7': 'unbekannt', 'beat_model8': 'unbekannt', 'cue': 'unbekannt', 'embed_model': 'unbekannt'}
    assert status['summary'] == 'Rekordbox 7.2.20: Modelle unbekannt (beat_model7, beat_model8, cue, embed_model)'


def _store_without_rekordbox(monkeypatch, tmp_path):
    beat_hashes, cue_hashes = _expected_hashes()
    no_rekordbox = tmp_path / 'no-rekordbox'
    _patch_sources(monkeypatch, tmp_path / 'empty-install', no_rekordbox, beat_hashes, cue_hashes)
    store = tmp_path / 'store'
    expected = model_store.default_expected()
    # Layout der HPG-Kopie: <store>/<cue|beat/modelN>/<manifest-id>/
    _write_models(
        store / 'cue' / model_store.manifest_id(expected['cue']),
        {model_id: store / 'beat' / model_id / model_store.manifest_id(expected[model_id])
         for model_id in BEAT_CONTENT},
    )
    monkeypatch.setenv('HPG_MODEL_STORE_DIR', str(store))
    _install_fake_embed(monkeypatch, store / 'embed_model' / 'copy')


def test_runtime_status_without_any_rekordbox_uses_valid_hpg_copy(monkeypatch, tmp_path):
    """Rekordbox fehlt ganz, gueltige HPG-Kopie vorhanden -> Modelle ok (HPG-Kopie)."""
    _store_without_rekordbox(monkeypatch, tmp_path)

    status = rekordbox_runtime.runtime_status()

    assert status['installationen'] == []
    assert status['modelle'] == {'beat_model7': 'ok', 'beat_model8': 'ok', 'cue': 'ok', 'embed_model': 'ok'}
    assert status['modell_quellen'] == {'beat_model7': 'HPG-Kopie', 'beat_model8': 'HPG-Kopie', 'cue': 'HPG-Kopie', 'embed_model': 'HPG-Kopie'}
    assert status['summary'] == 'Rekordbox nicht gefunden: Modelle ok (HPG-Kopie)'


def test_missing_rekordbox_with_valid_hpg_copy_is_not_a_warning(monkeypatch, tmp_path, caplog):
    _store_without_rekordbox(monkeypatch, tmp_path)
    logger = logging.getLogger(LOGGER_NAME)

    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        rekordbox_runtime.log_runtime_status(logger)

    assert [(record.levelno, record.getMessage()) for record in caplog.records] == [
        (logging.INFO, 'Rekordbox-Laufzeit: Rekordbox nicht gefunden: Modelle ok (HPG-Kopie)'),
    ]


def test_missing_rekordbox_and_missing_models_warns(monkeypatch, tmp_path, caplog):
    beat_hashes, cue_hashes = _expected_hashes()
    _patch_sources(monkeypatch, tmp_path / 'empty-install', tmp_path / 'no-rekordbox', beat_hashes, cue_hashes)
    logger = logging.getLogger(LOGGER_NAME)

    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        rekordbox_runtime.log_runtime_status(logger)

    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert caplog.records[0].getMessage() == (
        'Rekordbox-Laufzeit: Rekordbox nicht gefunden: Modelle fehlt (beat_model7, beat_model8, cue)')


def test_runtime_status_names_environment_override_as_model_source(monkeypatch, tmp_path):
    """Modelle aus Umgebungsvariablen werden als Umgebung ausgewiesen, nicht als Rekordbox."""
    paths = _fake_rekordbox(monkeypatch, tmp_path)
    monkeypatch.setenv('HPG_CUE_MODEL_DIR', str(paths['cue_dir']))
    monkeypatch.setenv('HPG_BEAT_MODEL_DIR', str(paths['beat_dir']))
    monkeypatch.setenv('HPG_EMBEDDING_MODEL', str(tmp_path / 'embed-fake' / 'cnn_embedding.onnx'))

    status = rekordbox_runtime.runtime_status()

    assert status['modell_quellen'] == {'beat_model7': 'Umgebung', 'beat_model8': 'Umgebung', 'cue': 'Umgebung', 'embed_model': 'Umgebung'}
    assert status['summary'] == 'Rekordbox 7.2.20: Modelle ok (Umgebung)'


@pytest.mark.parametrize('value', ['0', '1'])
def test_old_native_switches_have_no_effect_on_status_but_are_reported(monkeypatch, tmp_path, value):
    _fake_rekordbox(monkeypatch, tmp_path)
    clean = rekordbox_runtime.runtime_status()
    for name in OLD_SWITCHES:
        monkeypatch.setenv(name, value)

    status = rekordbox_runtime.runtime_status()

    assert status['ignorierte_umgebung'] == list(OLD_SWITCHES)
    assert {key: status[key] for key in status if key != 'ignorierte_umgebung'} == {
        key: clean[key] for key in clean if key != 'ignorierte_umgebung'}


def test_old_native_switches_log_one_hint_and_never_fail(monkeypatch, tmp_path, caplog):
    _fake_rekordbox(monkeypatch, tmp_path)
    monkeypatch.setenv('HPG_NATIVE_BEAT', '1')
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '1')
    logger = logging.getLogger(LOGGER_NAME)

    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        first = rekordbox_runtime.log_runtime_status(logger)
        second = rekordbox_runtime.log_runtime_status(logger)

    assert first is not None and second is None
    assert [(record.levelno, record.getMessage()) for record in caplog.records] == [
        (logging.INFO, 'Rekordbox-Laufzeit: Rekordbox 7.2.20: Modelle ok (Rekordbox)'),
        (logging.WARNING, 'Rekordbox-Laufzeit: HPG_NATIVE_BEAT, HPG_NATIVE_PHRASE gesetzt, ohne Wirkung. '
                          'Der native EXE-Weg ist entfernt.'),
    ]


def test_log_runtime_status_logs_info_once_when_models_pass(monkeypatch, tmp_path, caplog):
    _fake_rekordbox(monkeypatch, tmp_path)
    logger = logging.getLogger(LOGGER_NAME)

    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        first = rekordbox_runtime.log_runtime_status(logger)
        second = rekordbox_runtime.log_runtime_status(logger)

    assert first is not None
    assert second is None
    assert [(record.levelno, record.getMessage()) for record in caplog.records] == [
        (logging.INFO, 'Rekordbox-Laufzeit: Rekordbox 7.2.20: Modelle ok (Rekordbox)'),
    ]


def test_log_runtime_status_warns_when_a_model_deviates(monkeypatch, tmp_path, caplog):
    paths = _fake_rekordbox(monkeypatch, tmp_path)
    (paths['beat_dir'] / 'model7' / 'saved_model.pb').write_bytes(b'tampered')
    logger = logging.getLogger(LOGGER_NAME)

    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        rekordbox_runtime.log_runtime_status(logger)

    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert 'abweichend (beat_model7)' in caplog.records[0].getMessage()


def test_log_runtime_status_never_raises_even_if_handler_or_logger_fails(monkeypatch, tmp_path):
    """Wirft ein Handler in emit() oder fehlt der Logger, wirft log_runtime_status nicht."""
    _fake_rekordbox(monkeypatch, tmp_path)

    class FailingHandler(logging.Handler):
        def emit(self, record):
            raise OSError('handler failed')

    logger = logging.getLogger('test.rekordbox_runtime.failing')
    logger.propagate = False
    handler = FailingHandler()
    logger.addHandler(handler)
    try:
        assert rekordbox_runtime.log_runtime_status(logger) is None
        monkeypatch.setattr(rekordbox_runtime, '_STATUS_LOGGED_PID', None)
        assert rekordbox_runtime.log_runtime_status(None) is None
        monkeypatch.setattr(rekordbox_runtime, '_STATUS_LOGGED_PID', None)

        def broken_status():
            raise RuntimeError('simuliert')

        monkeypatch.setattr(rekordbox_runtime, 'runtime_status', broken_status)
        assert rekordbox_runtime.log_runtime_status(logger) is None
    finally:
        logger.removeHandler(handler)
        logger.propagate = True


def test_old_native_switches_do_not_extend_the_analysis_timeout(monkeypatch):
    from hpg_core import config
    monkeypatch.delenv('HPG_EMBEDDINGS', raising=False)
    monkeypatch.delenv('HPG_ANALYSIS_TIMEOUT', raising=False)
    for name in OLD_SWITCHES:
        monkeypatch.delenv(name, raising=False)
    clean = config.analysis_timeout_seconds(2)
    monkeypatch.setenv('HPG_NATIVE_BEAT', '1')
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '1')

    assert config.analysis_timeout_seconds(2) == clean == config.PARALLEL_ANALYSIS_TIMEOUT


def _embed_status(monkeypatch, tmp_path, state):
    paths = _fake_rekordbox(monkeypatch, tmp_path)
    directory = tmp_path / 'embed-state'
    _install_fake_embed(monkeypatch, directory, content=b'other' if state == 'abweichend' else b'cnn')
    if state == 'fehlt':
        (directory / 'cnn_embedding.onnx').unlink()
    return paths


@pytest.mark.parametrize('state', ['ok', 'abweichend', 'fehlt'])
def test_runtime_status_reports_the_embedding_model(monkeypatch, tmp_path, state):
    _embed_status(monkeypatch, tmp_path, state)

    status = rekordbox_runtime.runtime_status()

    assert status['modelle']['embed_model'] == state
    assert status['modelle']['cue'] == 'ok'
    if state == 'ok':
        assert status['modell_quellen']['embed_model'] == 'Rekordbox'
        assert status['summary'] == 'Rekordbox 7.2.20: Modelle ok (Rekordbox)'
    else:
        assert status['summary'] == f'Rekordbox 7.2.20: Modelle {state} (embed_model)'


def test_missing_embedding_model_warns_in_the_log(monkeypatch, tmp_path, caplog):
    _embed_status(monkeypatch, tmp_path, 'fehlt')
    logger = logging.getLogger(LOGGER_NAME)

    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        rekordbox_runtime.log_runtime_status(logger)

    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert 'fehlt (embed_model)' in caplog.records[0].getMessage()


def test_embedding_model_source_follows_the_environment_override(monkeypatch, tmp_path):
    _embed_status(monkeypatch, tmp_path, 'ok')
    monkeypatch.setenv('HPG_EMBEDDING_MODEL', str(tmp_path / 'embed' / 'cnn_embedding.onnx'))

    assert rekordbox_runtime.runtime_status()['modell_quellen']['embed_model'] == 'Umgebung'


def test_embedding_check_failure_is_unknown_not_a_crash(monkeypatch, tmp_path):
    _embed_status(monkeypatch, tmp_path, 'ok')

    def broken(*a, **k):
        raise OSError('simuliert')

    monkeypatch.setattr(model_store, 'resolve_embedding_model', broken)

    assert rekordbox_runtime.runtime_status()['modelle']['embed_model'] == 'unbekannt'


def test_discover_rekordbox_root_compares_versions_numerically_without_a_preferred_version(
        monkeypatch, tmp_path):
    monkeypatch.delenv('HPG_REKORDBOX_ROOT', raising=False)
    for version in ('rekordbox 7.2.19', 'rekordbox 7.3.0', 'rekordbox 7.10.0'):
        (tmp_path / version).mkdir()
        (tmp_path / version / 'rekordbox.exe').write_bytes(b'exe')

    found = rekordbox_runtime.discover_rekordbox_root(
        install_base=tmp_path, default_root=tmp_path / 'rekordbox 7.2.19')

    assert found == tmp_path / 'rekordbox 7.10.0'


def test_discover_rekordbox_root_falls_back_to_the_placeholder_without_installation(
        monkeypatch, tmp_path):
    monkeypatch.delenv('HPG_REKORDBOX_ROOT', raising=False)
    placeholder = tmp_path / 'rekordbox'

    assert rekordbox_runtime.discover_rekordbox_root(
        install_base=tmp_path / 'leer', default_root=placeholder) == placeholder
    assert '7.2.19' not in str(rekordbox_runtime.DEFAULT_REKORDBOX_ROOT)


def test_disabled_embeddings_are_reported_off_without_resolving_or_copying(monkeypatch, tmp_path, caplog):
    _fake_rekordbox(monkeypatch, tmp_path)
    monkeypatch.setenv('HPG_EMBEDDINGS', '0')

    def forbidden(*args, **kwargs):
        pytest.fail('Ausgeschaltete Embeddings duerfen nichts aufloesen oder uebernehmen')

    monkeypatch.setattr(model_store, 'resolve_embedding_model', forbidden)
    logger = logging.getLogger(LOGGER_NAME)

    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        status = rekordbox_runtime.log_runtime_status(logger)

    assert status['modelle']['embed_model'] == 'aus'
    assert status['modell_quellen']['embed_model'] == 'aus'
    assert status['summary'] == 'Rekordbox 7.2.20: Modelle ok (Rekordbox); Embeddings aus'
    assert [(record.levelno, record.getMessage()) for record in caplog.records] == [
        (logging.INFO, 'Rekordbox-Laufzeit: Rekordbox 7.2.20: Modelle ok (Rekordbox); Embeddings aus')]


def test_a_real_model_problem_is_still_reported_when_embeddings_are_off(monkeypatch, tmp_path):
    paths = _fake_rekordbox(monkeypatch, tmp_path)
    monkeypatch.setenv('HPG_EMBEDDINGS', '0')
    (paths['cue_dir'] / 'samplecnn.onnx').unlink()

    status = rekordbox_runtime.runtime_status()

    assert status['summary'] == 'Rekordbox 7.2.20: Modelle fehlt (cue); Embeddings aus'
