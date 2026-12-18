"""Tests fuer update-sichere Rekordbox-Pfaderkennung und gepinnte EXE-Pruefung."""
import hashlib
import logging
from pathlib import Path

from hpg_core.ai_models import (
    beat_predictor,
    cue_predictor,
    cue_service,
    model_store,
    native_phrase_adapter,
    native_phrase_worker,
    native_track_beats,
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


def test_pinned_native_exe_available_checks_sha256(tmp_path):
    exe = tmp_path / 'rekordbox.exe'
    payload = b'rekordbox-7.2.20-binary'
    exe.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()

    assert rekordbox_runtime.pinned_native_exe_available(exe, digest) is True
    assert rekordbox_runtime.pinned_native_exe_available(exe, '0' * 64) is False
    assert rekordbox_runtime.pinned_native_exe_available(tmp_path / 'missing.exe', digest) is False


def test_native_adapters_auto_disable_on_unpinned_exe_and_respect_env_override(monkeypatch, tmp_path):
    newer_exe = tmp_path / 'rekordbox.exe'
    newer_exe.write_bytes(b'newer-rekordbox-version')
    monkeypatch.setattr(native_phrase_adapter, 'EXE', newer_exe)
    monkeypatch.setattr('hpg_core.ai_models.native_phrase_worker.EXE', newer_exe)
    monkeypatch.delenv('HPG_NATIVE_BEAT', raising=False)
    monkeypatch.delenv('HPG_NATIVE_PHRASE', raising=False)

    assert native_track_beats.enabled() is False
    assert native_phrase_adapter.enabled() is False

    monkeypatch.setenv('HPG_NATIVE_BEAT', '1')
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '1')
    assert native_track_beats.enabled() is True
    assert native_phrase_adapter.enabled() is True


EXE_PAYLOAD = b'rekordbox-7.2.20-binary'
BEAT_CONTENT = {'model7': b'beat-model7-pb', 'model8': b'beat-model8-pb'}
CUE_CONTENT = {
    'samplecnn': ('samplecnn.onnx', b'samplecnn-onnx'),
    'cue': ('cue_prediction_model_no_abs_position.onnx', b'cue-onnx'),
}
LOGGER_NAME = 'test.rekordbox_runtime'
MODEL_SCOPE = 'fuer Cue-/Beat-Modelldienst'
NATIVE_NOTE = 'nativer Worker laedt Beatmodelle separat aus dem Rekordbox-Ordner'
FORCED_PIN_TEXT = 'nativer EXE-Weg erzwungen, EXE passt nicht zur gepinnten Version'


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


def _patch_sources(monkeypatch, install_base, rekordbox_root, exe, pinned_payload,
                   beat_hashes, cue_hashes):
    """Biegt alle Quellen auf tmp_path um. Keine echte Rekordbox-Installation wird gelesen."""
    monkeypatch.setattr(rekordbox_runtime, 'REKORDBOX_INSTALL_BASE', install_base)
    monkeypatch.setattr(rekordbox_runtime, 'DEFAULT_REKORDBOX_ROOT', install_base / 'missing')
    monkeypatch.setattr(cue_service, 'REKORDBOX_ROOT', rekordbox_root)
    monkeypatch.setattr(beat_predictor, 'MODEL_HASHES', beat_hashes)
    monkeypatch.setattr(cue_predictor, 'MODEL_HASHES', cue_hashes)
    for module in (native_phrase_worker, native_phrase_adapter):
        monkeypatch.setattr(module, 'EXE', exe)
        monkeypatch.setattr(module, 'SHA256', _sha(pinned_payload))
    monkeypatch.setattr(native_track_beats, 'SHA256', _sha(pinned_payload))
    for name in ('HPG_REKORDBOX_ROOT', 'HPG_NATIVE_BEAT', 'HPG_NATIVE_PHRASE',
                 'HPG_CUE_MODEL_DIR', 'HPG_BEAT_MODEL_DIR'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('HPG_MODEL_STORE_DIR', 'off')
    monkeypatch.setattr(rekordbox_runtime, '_STATUS_LOGGED_PID', None)
    model_store.reset_state()


def _fake_rekordbox(monkeypatch, tmp_path, pinned_payload=EXE_PAYLOAD):
    """Fake-Rekordbox 7.2.20 mit Modellen unter models/ und gepinnter EXE, alles in tmp_path."""
    base = tmp_path / 'install'
    root = base / 'rekordbox 7.2.20'
    exe = root / 'rekordbox.exe'
    root.mkdir(parents=True)
    exe.write_bytes(EXE_PAYLOAD)
    cue_dir = root / 'models' / 'detect_cue_model'
    beat_dir = root / 'models' / 'detect_beat'
    beat_hashes, cue_hashes = _expected_hashes()
    _write_models(cue_dir, {model_id: beat_dir / model_id for model_id in BEAT_CONTENT})
    _patch_sources(monkeypatch, base, root, exe, pinned_payload, beat_hashes, cue_hashes)
    return {'base': base, 'root': root, 'exe': exe, 'cue_dir': cue_dir, 'beat_dir': beat_dir}


def test_runtime_status_reports_ok_models_and_pinned_exe(monkeypatch, tmp_path):
    paths = _fake_rekordbox(monkeypatch, tmp_path)

    status = rekordbox_runtime.runtime_status()

    assert status['installationen'] == [
        {'version': '7.2.20', 'pfad': str(paths['root']), 'rekordbox_exe': True},
    ]
    assert status['gewaehlt'] == {'pfad': str(paths['root']), 'version': '7.2.20', 'rekordbox_exe': True}
    assert status['modelle'] == {'beat_model7': 'ok', 'beat_model8': 'ok', 'cue': 'ok'}
    assert status['modell_quellen'] == {'beat_model7': 'Rekordbox', 'beat_model8': 'Rekordbox', 'cue': 'Rekordbox'}
    assert status['exe'] == {
        'pfad': str(paths['exe']),
        'zustand': 'gepinnt',
        'beat': {'zustand': 'an', 'grund': '', 'erzwungen': False},
        'phrase': {'zustand': 'an', 'grund': '', 'erzwungen': False},
    }
    assert status['summary'] == (
        f'Rekordbox 7.2.20: Modelle ok (Rekordbox) {MODEL_SCOPE} ({NATIVE_NOTE}), nativer EXE-Weg an'
    )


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


def test_runtime_status_flags_mismatched_models_and_unpinned_exe(monkeypatch, tmp_path):
    paths = _fake_rekordbox(monkeypatch, tmp_path, pinned_payload=b'other-version')
    (paths['beat_dir'] / 'model8' / 'saved_model.pb').write_bytes(b'tampered')
    (paths['cue_dir'] / 'samplecnn.onnx').unlink()

    status = rekordbox_runtime.runtime_status()

    assert status['modelle'] == {'beat_model7': 'ok', 'beat_model8': 'abweichend', 'cue': 'fehlt'}
    assert status['exe']['zustand'] == 'abweichend'
    assert status['exe']['beat'] == {
        'zustand': 'aus', 'grund': 'EXE weicht von der gepinnten Version ab', 'erzwungen': False,
    }
    assert status['summary'] == (
        f'Rekordbox 7.2.20: Modelle abweichend (beat_model8); fehlt (cue) {MODEL_SCOPE}, '
        'nativer EXE-Weg aus (EXE weicht von der gepinnten Version ab)'
    )


def test_runtime_status_reports_missing_exe_and_unknown_version(monkeypatch, tmp_path):
    paths = _fake_rekordbox(monkeypatch, tmp_path)
    paths['exe'].unlink()

    status = rekordbox_runtime.runtime_status()

    assert status['exe']['zustand'] == 'fehlt'
    assert status['gewaehlt']['version'] is None
    assert status['summary'] == (
        f'Rekordbox unbekannt: Modelle ok (Rekordbox) {MODEL_SCOPE}, nativer EXE-Weg aus (rekordbox.exe fehlt)'
    )


def test_runtime_status_marks_unknown_fields_instead_of_raising(monkeypatch, tmp_path):
    _fake_rekordbox(monkeypatch, tmp_path)

    def broken(*_args, **_kwargs):
        raise OSError('simulierter Lesefehler')

    monkeypatch.setattr(rekordbox_runtime, '_installations', broken)
    monkeypatch.setattr(rekordbox_runtime, '_sha256_of', broken)
    monkeypatch.setattr(rekordbox_runtime, '_native_exe', broken)

    status = rekordbox_runtime.runtime_status()

    assert status['installationen'] is None
    assert status['modelle'] == {'beat_model7': 'unbekannt', 'beat_model8': 'unbekannt', 'cue': 'unbekannt'}
    assert status['exe']['zustand'] == 'unbekannt'
    assert status['summary'] == (
        f'Rekordbox 7.2.20: Modelle unbekannt (beat_model7, beat_model8, cue) {MODEL_SCOPE}, '
        'nativer EXE-Weg unbekannt (Statusermittlung fehlgeschlagen)'
    )


def test_runtime_status_uses_valid_hpg_copy_when_rekordbox_models_are_missing(monkeypatch, tmp_path):
    """Punkt 1: Rekordbox fehlt, gueltige HPG-Kopie vorhanden -> Modelle ok (HPG-Kopie)."""
    beat_hashes, cue_hashes = _expected_hashes()
    no_rekordbox = tmp_path / 'no-rekordbox'
    _patch_sources(monkeypatch, tmp_path / 'empty-install', no_rekordbox,
                   no_rekordbox / 'rekordbox.exe', EXE_PAYLOAD, beat_hashes, cue_hashes)
    store = tmp_path / 'store'
    expected = model_store.default_expected()
    # Layout der HPG-Kopie: <store>/<cue|beat/modelN>/<manifest-id>/
    _write_models(
        store / 'cue' / model_store.manifest_id(expected['cue']),
        {model_id: store / 'beat' / model_id / model_store.manifest_id(expected[model_id])
         for model_id in BEAT_CONTENT},
    )
    monkeypatch.setenv('HPG_MODEL_STORE_DIR', str(store))

    status = rekordbox_runtime.runtime_status()

    assert status['modelle'] == {'beat_model7': 'ok', 'beat_model8': 'ok', 'cue': 'ok'}
    assert status['modell_quellen'] == {'beat_model7': 'HPG-Kopie', 'beat_model8': 'HPG-Kopie', 'cue': 'HPG-Kopie'}
    assert status['summary'] == (
        f'Rekordbox unbekannt: Modelle ok (HPG-Kopie) {MODEL_SCOPE}, nativer EXE-Weg aus (rekordbox.exe fehlt)'
    )


def test_runtime_status_names_environment_override_as_model_source(monkeypatch, tmp_path):
    """Punkt 1: Modelle aus Umgebungsvariablen werden als Umgebung ausgewiesen, nicht als Rekordbox."""
    paths = _fake_rekordbox(monkeypatch, tmp_path)
    monkeypatch.setenv('HPG_CUE_MODEL_DIR', str(paths['cue_dir']))
    monkeypatch.setenv('HPG_BEAT_MODEL_DIR', str(paths['beat_dir']))

    status = rekordbox_runtime.runtime_status()

    assert status['modell_quellen'] == {'beat_model7': 'Umgebung', 'beat_model8': 'Umgebung', 'cue': 'Umgebung'}
    assert status['summary'] == f'Rekordbox 7.2.20: Modelle ok (Umgebung) {MODEL_SCOPE} ({NATIVE_NOTE}), nativer EXE-Weg an'


def test_runtime_status_reports_env_switch_not_hash_match(monkeypatch, tmp_path):
    """Punkt 2: gepinnte EXE, aber per Env ausgeschaltet -> Meldung nennt den Schalter, nicht 'an'."""
    _fake_rekordbox(monkeypatch, tmp_path)
    monkeypatch.setenv('HPG_NATIVE_BEAT', '0')
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '0')

    status = rekordbox_runtime.runtime_status()

    assert status['exe']['zustand'] == 'gepinnt'
    assert status['exe']['beat'] == {'zustand': 'aus', 'grund': 'Env HPG_NATIVE_BEAT=0', 'erzwungen': False}
    assert status['exe']['phrase'] == {'zustand': 'aus', 'grund': 'Env HPG_NATIVE_PHRASE=0', 'erzwungen': False}
    assert status['summary'] == (
        f'Rekordbox 7.2.20: Modelle ok (Rekordbox) {MODEL_SCOPE}, nativer EXE-Weg Beat aus (Env HPG_NATIVE_BEAT=0), '
        'Phrase aus (Env HPG_NATIVE_PHRASE=0)'
    )


def test_runtime_status_reports_hash_read_error_as_unknown_not_mismatch(monkeypatch, tmp_path):
    """Punkt 2: Lesefehler beim Hashen der EXE heisst unbekannt, nicht abweichend."""
    _fake_rekordbox(monkeypatch, tmp_path)
    real_sha256_of = rekordbox_runtime._sha256_of

    def flaky(path):
        if Path(path).name == 'rekordbox.exe':
            raise OSError('gesperrt')
        return real_sha256_of(path)

    monkeypatch.setattr(rekordbox_runtime, '_sha256_of', flaky)

    status = rekordbox_runtime.runtime_status()

    assert status['exe']['zustand'] == 'unbekannt'
    assert status['exe']['beat']['zustand'] == 'unbekannt'
    assert status['exe']['phrase']['zustand'] == 'unbekannt'
    assert status['summary'] == (
        f'Rekordbox 7.2.20: Modelle ok (Rekordbox) {MODEL_SCOPE}, nativer EXE-Weg unbekannt (Pruefung fehlgeschlagen)'
    )
    assert 'abweichend' not in status['summary']


def test_log_runtime_status_logs_info_once_when_everything_passes(monkeypatch, tmp_path, caplog):
    _fake_rekordbox(monkeypatch, tmp_path)
    logger = logging.getLogger(LOGGER_NAME)

    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        first = rekordbox_runtime.log_runtime_status(logger)
        second = rekordbox_runtime.log_runtime_status(logger)

    assert first is not None
    assert second is None
    assert [(record.levelno, record.getMessage()) for record in caplog.records] == [
        (logging.INFO, (
            f'Rekordbox-Laufzeit: Rekordbox 7.2.20: Modelle ok (Rekordbox) {MODEL_SCOPE} ({NATIVE_NOTE}), '
            'nativer EXE-Weg an'
        )),
    ]


def test_log_runtime_status_warns_when_native_path_is_off(monkeypatch, tmp_path, caplog):
    _fake_rekordbox(monkeypatch, tmp_path, pinned_payload=b'other-version')
    logger = logging.getLogger(LOGGER_NAME)

    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        rekordbox_runtime.log_runtime_status(logger)

    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert 'nativer EXE-Weg aus' in caplog.records[0].getMessage()


def test_log_runtime_status_never_raises_even_if_handler_or_logger_fails(monkeypatch, tmp_path):
    """Punkt 3: wirft ein Handler in emit() oder fehlt der Logger, wirft log_runtime_status nicht."""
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


def test_forced_native_path_with_mismatched_exe_warns_not_info(monkeypatch, tmp_path, caplog):
    """Review 2: Env erzwingt beide Adapter, EXE weicht vom Pin ab -> WARNING mit Klartext, nie INFO."""
    _fake_rekordbox(monkeypatch, tmp_path, pinned_payload=b'other-version')
    monkeypatch.setenv('HPG_NATIVE_BEAT', '1')
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '1')
    logger = logging.getLogger(LOGGER_NAME)

    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        status = rekordbox_runtime.log_runtime_status(logger)

    assert status['exe']['beat'] == {'zustand': 'an', 'grund': 'Env HPG_NATIVE_BEAT=1', 'erzwungen': True}
    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert FORCED_PIN_TEXT in caplog.records[0].getMessage()
    assert status['summary'] == f'Rekordbox 7.2.20: Modelle ok (Rekordbox) {MODEL_SCOPE} ({NATIVE_NOTE}), {FORCED_PIN_TEXT}'


def test_forced_native_path_with_unchecked_exe_warns(monkeypatch, tmp_path, caplog):
    """Review 2: Env erzwingt, EXE-Pruefung schlaegt fehl (ungeprueft) -> WARNING, nicht gruen."""
    _fake_rekordbox(monkeypatch, tmp_path)
    monkeypatch.setenv('HPG_NATIVE_BEAT', '1')
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '1')
    real_sha256_of = rekordbox_runtime._sha256_of

    def flaky(path):
        if Path(path).name == 'rekordbox.exe':
            raise OSError('gesperrt')
        return real_sha256_of(path)

    monkeypatch.setattr(rekordbox_runtime, '_sha256_of', flaky)
    logger = logging.getLogger(LOGGER_NAME)

    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        rekordbox_runtime.log_runtime_status(logger)

    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert 'nativer EXE-Weg erzwungen, EXE-Pruefung fehlgeschlagen' in caplog.records[0].getMessage()


def test_forced_native_path_with_missing_exe_warns(monkeypatch, tmp_path, caplog):
    """Review 2: Env erzwingt, rekordbox.exe fehlt -> WARNING mit Klartext."""
    paths = _fake_rekordbox(monkeypatch, tmp_path)
    paths['exe'].unlink()
    monkeypatch.setenv('HPG_NATIVE_BEAT', '1')
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '1')
    logger = logging.getLogger(LOGGER_NAME)

    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        rekordbox_runtime.log_runtime_status(logger)

    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert 'nativer EXE-Weg erzwungen, rekordbox.exe fehlt' in caplog.records[0].getMessage()


def test_forced_native_path_with_pinned_exe_logs_info(monkeypatch, tmp_path, caplog):
    """Review 2: Erzwingung bei gepinnter EXE ist gesund -> INFO, kein Fehlalarm."""
    _fake_rekordbox(monkeypatch, tmp_path)
    monkeypatch.setenv('HPG_NATIVE_BEAT', '1')
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '1')
    logger = logging.getLogger(LOGGER_NAME)

    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        rekordbox_runtime.log_runtime_status(logger)

    assert [record.levelno for record in caplog.records] == [logging.INFO]
    assert 'nativer EXE-Weg an' in caplog.records[0].getMessage()
    assert 'erzwungen' not in caplog.records[0].getMessage()


def test_forced_warning_names_the_switch_that_stays_off(monkeypatch, tmp_path):
    """Review 2: Ein Adapter erzwungen, der andere per Env aus -> Warnung nennt den aus-Schalter."""
    _fake_rekordbox(monkeypatch, tmp_path, pinned_payload=b'other-version')
    monkeypatch.setenv('HPG_NATIVE_BEAT', '1')
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '0')

    status = rekordbox_runtime.runtime_status()

    assert status['summary'] == (
        f'Rekordbox 7.2.20: Modelle ok (Rekordbox) {MODEL_SCOPE} ({NATIVE_NOTE}), '
        f'{FORCED_PIN_TEXT}; Phrase aus (Env HPG_NATIVE_PHRASE=0)'
    )


def test_model_statement_names_cue_and_beat_service_and_native_worker_scope(monkeypatch, tmp_path):
    """Review 2: Die Modellaussage gilt fuer den Cue-/Beat-Modelldienst; der native Worker laedt separat."""
    _fake_rekordbox(monkeypatch, tmp_path)

    status = rekordbox_runtime.runtime_status()

    assert status['summary'].startswith(
        f'Rekordbox 7.2.20: Modelle ok (Rekordbox) {MODEL_SCOPE} ({NATIVE_NOTE})'
    )
    monkeypatch.setenv('HPG_NATIVE_BEAT', '0')
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '0')
    off_status = rekordbox_runtime.runtime_status()
    assert f'Modelle ok (Rekordbox) {MODEL_SCOPE}, ' in off_status['summary']
    assert NATIVE_NOTE not in off_status['summary']


def test_unforced_warning_text_absent_when_switches_are_off(monkeypatch, tmp_path):
    """Review 2: Ohne Erzwingung gibt es keine Erzwungen-Meldung, auch bei abweichender EXE."""
    _fake_rekordbox(monkeypatch, tmp_path, pinned_payload=b'other-version')
    monkeypatch.setenv('HPG_NATIVE_BEAT', '0')
    monkeypatch.setenv('HPG_NATIVE_PHRASE', '0')

    status = rekordbox_runtime.runtime_status()

    assert 'erzwungen' not in status['summary']
    assert status['exe']['beat']['erzwungen'] is False
    assert status['exe']['phrase']['erzwungen'] is False
