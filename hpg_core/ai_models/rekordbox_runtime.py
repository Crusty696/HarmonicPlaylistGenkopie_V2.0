"""Rekordbox-Installation und Modellstatus, ohne Rekordbox-Binaerdateien zu laden.

HPG nutzt von Rekordbox nur die Modelldateien (Pruefsumme und Quelle werden
hier berichtet) und die Datenbank. Die Programmdateien selbst werden nie
geladen oder ausgefuehrt; die EXE dient nur als Marke fuer einen
Installationsordner.
"""
import hashlib
import logging
import os
from pathlib import Path
import re
import threading


REKORDBOX_INSTALL_BASE = Path(r'C:\Program Files\rekordbox')
# Platzhalter ohne Version fuer "nichts installiert"; er wird nie bevorzugt.
DEFAULT_REKORDBOX_ROOT = REKORDBOX_INSTALL_BASE / 'rekordbox'
_VERSION_PATTERN = re.compile(r'rekordbox\s+(\d+(?:\.\d+)*)$', re.IGNORECASE)


def _version_key(path: Path) -> tuple[int, ...]:
    match = _VERSION_PATTERN.match(path.name)
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split('.'))


def discover_rekordbox_root(install_base: Path = REKORDBOX_INSTALL_BASE,
                            default_root: Path = DEFAULT_REKORDBOX_ROOT) -> Path:
    """HPG_REKORDBOX_ROOT, sonst die numerisch hoechste installierte Version, sonst default_root."""
    configured = os.environ.get('HPG_REKORDBOX_ROOT', '').strip()
    if configured:
        return Path(configured)
    try:
        candidates = [
            entry for entry in install_base.iterdir()
            if entry.is_dir() and _version_key(entry) and (entry / 'rekordbox.exe').is_file()
        ]
    except OSError:
        candidates = []
    if candidates:
        return max(candidates, key=_version_key)
    return default_root


REKORDBOX_ROOT = discover_rekordbox_root()

_MODEL_KEYS = ('beat_model7', 'beat_model8', 'cue', 'embed_model')
_OFF = 'aus'
_PROBLEM_STATES = ('abweichend', 'fehlt', 'unbekannt')
# Fruehere Schalter des entfernten EXE-Wegs: gesetzt wirkungslos, aber nie ein Fehler.
_IGNORED_ENV = ('HPG_NATIVE_BEAT', 'HPG_NATIVE_PHRASE', 'HPG_NATIVE_PHRASE_FLAGS',
                'HPG_NATIVE_BEAT_MODE')
_STATUS_LOG_LOCK = threading.Lock()
_STATUS_LOGGED_PID: int | None = None


def _version_text(path: Path) -> str | None:
    match = _VERSION_PATTERN.match(Path(path).name)
    return match.group(1) if match else None


def _sha256_of(path: Path) -> str:
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _model_state(files: dict[str, Path], expected: dict[str, str]) -> str:
    """ok: alle Dateien da und Pruefsummen exakt. Sonst fehlt, abweichend oder unbekannt."""
    try:
        if any(not path.is_file() for path in files.values()):
            return 'fehlt'
        actual = {name: _sha256_of(path) for name, path in files.items()}
    except Exception:
        return 'unbekannt'
    return 'ok' if actual == expected else 'abweichend'


def _is_within(path, base) -> bool:
    """True, wenn path gleich base ist oder darunter liegt (Pfade ohne Gross-/Kleinschreibung)."""
    norm_path = Path(os.path.normcase(os.path.abspath(str(path))))
    norm_base = Path(os.path.normcase(os.path.abspath(str(base))))
    return norm_path == norm_base or norm_path.is_relative_to(norm_base)


def _model_source(directory: Path, unit: str) -> str:
    """Herkunft eines Modellordners: Umgebungsvariable, HPG-Kopie oder Rekordbox.

    unit ist 'cue' oder 'model7' bzw. 'model8'. Spiegelt die Reihenfolge von model_store.
    """
    from . import model_store

    env_name = {'cue': 'HPG_CUE_MODEL_DIR', 'embed_model': 'HPG_EMBEDDING_MODEL'}.get(
        unit, 'HPG_BEAT_MODEL_DIR')
    if os.environ.get(env_name) is not None:
        return 'Umgebung'
    store = model_store.store_root()
    if store is not None and _is_within(directory, Path(store) / model_store._unit_subdir(unit)):
        return 'HPG-Kopie'
    return 'Rekordbox'


def _model_states() -> tuple[dict[str, str], dict[str, str]]:
    """Zustand und Herkunft je Modelleinheit. Pfade kommen aus cue_service.model_config()."""
    from . import cue_service, model_store
    from .beat_predictor import MODEL_HASHES as beat_hashes
    from .cue_predictor import MODEL_HASHES as cue_hashes

    cfg = cue_service.model_config()
    cue_files = {'samplecnn': Path(cfg['samplecnn_path']), 'cue': Path(cfg['cue_model_path'])}
    states = {'cue': _model_state(cue_files, cue_hashes)}
    sources = {'cue': _model_source(Path(cfg['samplecnn_path']).parent, 'cue')}
    for model_id, cfg_key in (('model7', 'beat_model7_path'), ('model8', 'beat_model8_path')):
        directory = Path(cfg[cfg_key])
        expected = beat_hashes[model_id]
        key = f'beat_{model_id}'
        states[key] = _model_state({name: directory / name for name in expected}, expected)
        sources[key] = _model_source(directory, model_id)
    if os.environ.get('HPG_EMBEDDINGS', '0') != '1':
        # Opt-in-Zusatzmodell: nichts aufloesen, nichts in die HPG-Kopie uebernehmen.
        states['embed_model'] = _OFF
        sources['embed_model'] = _OFF
        return states, sources
    try:
        cnn = model_store.resolve_embedding_model()
        expected = model_store.EMBED_MODEL_HASHES
        files = {name: cnn if name == 'cnn_embedding.onnx' else cnn.parent / name for name in expected}
        states['embed_model'] = _model_state(files, expected)
        sources['embed_model'] = _model_source(cnn.parent, 'embed_model')
    except Exception:
        states['embed_model'] = 'unbekannt'
        sources['embed_model'] = 'unbekannt'
    return states, sources


def _installations(base: Path) -> list[dict]:
    """Alle Versionsordner unter base, neueste zuerst. Ohne Ordner ist die Liste leer."""
    if not base.is_dir():
        return []
    found = [(_version_key(entry), entry) for entry in base.iterdir()
             if entry.is_dir() and _version_key(entry)]
    found.sort(key=lambda item: item[0], reverse=True)
    return [{'version': _version_text(entry), 'pfad': str(entry),
             'rekordbox_exe': (entry / 'rekordbox.exe').is_file()}
            for _, entry in found]


def _models_healthy(models: dict[str, str]) -> bool:
    """Alle aktiven Modelle ok; ein abgeschaltetes Zusatzmodell zaehlt nicht."""
    return all(state in ('ok', _OFF) for state in models.values())


def _model_text(models: dict[str, str], sources: dict[str, str]) -> str:
    active = [key for key in _MODEL_KEYS if models[key] != _OFF]
    suffix = '; Embeddings aus' if models.get('embed_model') == _OFF else ''
    if _models_healthy(models):
        origins = {sources[key] for key in active}
        if len(origins) == 1:
            return f"Modelle ok ({origins.pop()}){suffix}"
        return 'Modelle ok (' + ', '.join(f'{key}: {sources[key]}' for key in active) + ')' + suffix
    parts = []
    for state in _PROBLEM_STATES:
        names = [key for key in active if models[key] == state]
        if names:
            parts.append(f"{state} ({', '.join(names)})")
    return 'Modelle ' + '; '.join(parts) + suffix


def _ignored_env() -> list[str]:
    return [name for name in _IGNORED_ENV if os.environ.get(name) is not None]


def runtime_status() -> dict:
    """Status der Rekordbox-Laufzeit ohne GPU und ohne Start von Rekordbox. Wirft nie.

    None bei installationen oder gewaehlt heisst: nicht ermittelbar.
    """
    try:
        installations = _installations(REKORDBOX_INSTALL_BASE)
    except Exception:
        installations = None
    try:
        root = discover_rekordbox_root(REKORDBOX_INSTALL_BASE, DEFAULT_REKORDBOX_ROOT)
        chosen = {'pfad': str(root), 'version': _version_text(root),
                  'rekordbox_exe': (root / 'rekordbox.exe').is_file()}
    except Exception:
        chosen = None
    try:
        models, sources = _model_states()
    except Exception:
        models = {key: 'unbekannt' for key in _MODEL_KEYS}
        sources = {key: 'unbekannt' for key in _MODEL_KEYS}
    try:
        if chosen is None:
            head = 'Rekordbox unbekannt'
        elif not chosen['rekordbox_exe']:
            head = 'Rekordbox nicht gefunden'
        elif chosen['version']:
            head = f"Rekordbox {chosen['version']}"
        else:
            head = 'Rekordbox unbekannt'
        summary = f'{head}: {_model_text(models, sources)}'
    except Exception:
        summary = 'Rekordbox-Status unbekannt'
    try:
        ignored = _ignored_env()
    except Exception:
        ignored = []
    return {
        'installationen': installations,
        'gewaehlt': chosen,
        'modelle': models,
        'modell_quellen': sources,
        'ignorierte_umgebung': ignored,
        'summary': summary,
    }


def _log_runtime_status_once(logger: logging.Logger) -> dict | None:
    global _STATUS_LOGGED_PID
    pid = os.getpid()
    with _STATUS_LOG_LOCK:
        if _STATUS_LOGGED_PID == pid:
            return None
        _STATUS_LOGGED_PID = pid
    status = runtime_status()
    # INFO nur, wenn alle Modelle gepruefte Pruefsummen haben. Die Rekordbox-
    # Installation selbst ist nicht noetig, solange eine HPG-Kopie die Modelle liefert.
    healthy = (status['gewaehlt'] is not None
               and _models_healthy(status['modelle']))
    if healthy:
        logger.info('Rekordbox-Laufzeit: %s', status['summary'])
    else:
        logger.warning('Rekordbox-Laufzeit: %s', status['summary'])
    if status['ignorierte_umgebung']:
        logger.warning(
            'Rekordbox-Laufzeit: %s gesetzt, ohne Wirkung. Der native EXE-Weg ist entfernt.',
            ', '.join(status['ignorierte_umgebung']))
    return status


def log_runtime_status(logger: logging.Logger) -> dict | None:
    """Loggt den Status einmal pro Prozess: INFO wenn alle Modelle passen, sonst WARNING.

    Gibt den Status zurueck. None heisst: schon einmal geloggt oder Logging schlug fehl.
    Wirft unter keinen Umstaenden, auch nicht wenn ein Handler in emit() Ausnahmen wirft.
    """
    try:
        return _log_runtime_status_once(logger)
    except Exception:
        try:
            logger.warning('Rekordbox-Laufzeit: Statusermittlung fehlgeschlagen')
        except Exception:
            pass
        return None
