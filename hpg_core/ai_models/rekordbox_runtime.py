"""Gemeinsamer Installationspfad fuer die Rekordbox-Laufzeit und Modellartefakte."""
import hashlib
import logging
import os
from pathlib import Path
import re
import threading


DEFAULT_REKORDBOX_ROOT = Path(r'C:\Program Files\rekordbox\rekordbox 7.2.19')
REKORDBOX_INSTALL_BASE = Path(r'C:\Program Files\rekordbox')
_VERSION_PATTERN = re.compile(r'rekordbox\s+(\d+(?:\.\d+)*)$', re.IGNORECASE)
_EXE_HASH_LOCK = threading.Lock()
_EXE_HASH_CACHE: dict[tuple[str, int, int, int], str] = {}


def _version_key(path: Path) -> tuple[int, ...]:
    match = _VERSION_PATTERN.match(path.name)
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split('.'))


def discover_rekordbox_root(install_base: Path = REKORDBOX_INSTALL_BASE,
                            default_root: Path = DEFAULT_REKORDBOX_ROOT) -> Path:
    """Findet die konfigurierte, gepinnte oder neueste installierte Rekordbox-Version."""
    configured = os.environ.get('HPG_REKORDBOX_ROOT', '').strip()
    if configured:
        return Path(configured)
    if (default_root / 'rekordbox.exe').is_file():
        return default_root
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


def pinned_native_exe_available(exe_path: Path, expected_sha256: str) -> bool:
    """Prueft gecacht, ob die gepinnte Rekordbox-EXE exakt zum Binary-Adapter passt."""
    try:
        resolved = Path(exe_path).resolve(strict=True)
        stat = resolved.stat()
        key = (os.path.normcase(str(resolved)), stat.st_size, stat.st_mtime_ns,
               getattr(stat, 'st_ino', 0))
    except OSError:
        return False
    with _EXE_HASH_LOCK:
        digest = _EXE_HASH_CACHE.get(key)
    if digest is None:
        try:
            with resolved.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        except OSError:
            return False
        with _EXE_HASH_LOCK:
            _EXE_HASH_CACHE[key] = digest
    return digest == expected_sha256


REKORDBOX_ROOT = discover_rekordbox_root()
REKORDBOX_EXE = REKORDBOX_ROOT / 'rekordbox.exe'

_MODEL_KEYS = ('beat_model7', 'beat_model8', 'cue')
_PROBLEM_STATES = ('abweichend', 'fehlt', 'unbekannt')
_MODEL_SCOPE = 'fuer Cue-/Beat-Modelldienst'
_NATIVE_WORKER_NOTE = 'nativer Worker laedt Beatmodelle separat aus dem Rekordbox-Ordner'
_ADAPTER_ENV = {'Beat': 'HPG_NATIVE_BEAT', 'Phrase': 'HPG_NATIVE_PHRASE'}
_PIN_REASON = {
    'abweichend': 'EXE weicht von der gepinnten Version ab',
    'fehlt': 'rekordbox.exe fehlt',
    'unbekannt': 'Pruefung fehlgeschlagen',
}
_FORCED_WARNING = {
    'abweichend': 'nativer EXE-Weg erzwungen, EXE passt nicht zur gepinnten Version',
    'fehlt': 'nativer EXE-Weg erzwungen, rekordbox.exe fehlt',
    'unbekannt': 'nativer EXE-Weg erzwungen, EXE-Pruefung fehlgeschlagen',
}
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

    env_name = 'HPG_CUE_MODEL_DIR' if unit == 'cue' else 'HPG_BEAT_MODEL_DIR'
    if os.environ.get(env_name) is not None:
        return 'Umgebung'
    store = model_store.store_root()
    if store is not None and _is_within(directory, Path(store) / model_store._unit_subdir(unit)):
        return 'HPG-Kopie'
    return 'Rekordbox'


def _model_states() -> tuple[dict[str, str], dict[str, str]]:
    """Zustand und Herkunft je Modelleinheit. Pfade kommen aus cue_service.model_config()."""
    from . import cue_service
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


def _exe_pin_state(path: Path, expected_sha256: str) -> str:
    """gepinnt, abweichend, fehlt oder unbekannt. Ein Lesefehler ist unbekannt, nicht abweichend."""
    try:
        if not path.is_file():
            return 'fehlt'
        return 'gepinnt' if _sha256_of(path) == expected_sha256 else 'abweichend'
    except Exception:
        return 'unbekannt'


def _adapter_state(label: str, enabled_fn, pin_state: str) -> dict:
    """Echter Schalter eines Adapters (enabled()). erzwungen heisst: per Env auf an gesetzt."""
    env_name = _ADAPTER_ENV[label]
    configured = os.environ.get(env_name)
    try:
        on = bool(enabled_fn())
    except Exception:
        return {'zustand': 'unbekannt', 'grund': 'Schalter nicht auswertbar', 'erzwungen': False}
    if configured is not None:
        return {'zustand': 'an' if on else 'aus', 'grund': f'Env {env_name}={configured}', 'erzwungen': on}
    if pin_state == 'unbekannt':
        return {'zustand': 'unbekannt', 'grund': _PIN_REASON['unbekannt'], 'erzwungen': False}
    if on:
        return {'zustand': 'an', 'grund': '', 'erzwungen': False}
    return {'zustand': 'aus', 'grund': _PIN_REASON.get(pin_state, 'Schalter ist aus'), 'erzwungen': False}


def _native_exe() -> dict:
    """Gepinnte EXE plus echter Schalter beider nativen Adapter."""
    from . import native_phrase_adapter, native_track_beats
    from .native_phrase_worker import EXE, SHA256

    path = Path(EXE)
    pin_state = _exe_pin_state(path, SHA256)
    return {
        'pfad': str(path),
        'zustand': pin_state,
        'beat': _adapter_state('Beat', native_track_beats.enabled, pin_state),
        'phrase': _adapter_state('Phrase', native_phrase_adapter.enabled, pin_state),
    }


def _unknown_exe() -> dict:
    unknown = {'zustand': 'unbekannt', 'grund': 'Statusermittlung fehlgeschlagen', 'erzwungen': False}
    return {'pfad': None, 'zustand': 'unbekannt', 'beat': dict(unknown), 'phrase': dict(unknown)}


def _adapter_word(adapter: dict) -> str:
    if adapter['zustand'] == 'an':
        return 'an'
    return f"{adapter['zustand']} ({adapter['grund']})"


def _exe_text(exe: dict) -> str:
    beat, phrase = exe['beat'], exe['phrase']
    adapters = (('Beat', beat), ('Phrase', phrase))
    pin = exe['zustand']
    if pin != 'gepinnt' and any(adapter['zustand'] == 'an' for _, adapter in adapters):
        # Ein Adapter laeuft nur, weil Env ihn erzwingt, obwohl die EXE nicht geprueft oder abweichend ist.
        others = [f'{label} {_adapter_word(adapter)}' for label, adapter in adapters if adapter['zustand'] != 'an']
        return '; '.join([_FORCED_WARNING[pin], *others])
    if beat['zustand'] == 'an' and phrase['zustand'] == 'an':
        return 'nativer EXE-Weg an'
    if beat['zustand'] == phrase['zustand'] and beat['grund'] == phrase['grund']:
        return f"nativer EXE-Weg {_adapter_word(beat)}"
    return f"nativer EXE-Weg Beat {_adapter_word(beat)}, Phrase {_adapter_word(phrase)}"


def _model_text(models: dict[str, str], sources: dict[str, str], exe: dict) -> str:
    """Modellaussage mit Geltungsbereich: gilt fuer den Cue-/Beat-Modelldienst, nicht fuer den nativen Worker."""
    if all(state == 'ok' for state in models.values()):
        origins = set(sources.values())
        if len(origins) == 1:
            body = f"Modelle ok ({origins.pop()})"
        else:
            body = 'Modelle ok (' + ', '.join(f'{key}: {sources[key]}' for key in _MODEL_KEYS) + ')'
    else:
        parts = []
        for state in _PROBLEM_STATES:
            names = [key for key in _MODEL_KEYS if models[key] == state]
            if names:
                parts.append(f"{state} ({', '.join(names)})")
        body = 'Modelle ' + '; '.join(parts)
    text = f'{body} {_MODEL_SCOPE}'
    if any(exe[key]['zustand'] == 'an' for key in ('beat', 'phrase')):
        text += f' ({_NATIVE_WORKER_NOTE})'
    return text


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
        exe = _native_exe()
    except Exception:
        exe = _unknown_exe()
    try:
        version = chosen['version'] if chosen else None
        head = f'Rekordbox {version}' if version else 'Rekordbox unbekannt'
        summary = f'{head}: {_model_text(models, sources, exe)}, {_exe_text(exe)}'
    except Exception:
        summary = 'Rekordbox-Status unbekannt'
    return {
        'installationen': installations,
        'gewaehlt': chosen,
        'modelle': models,
        'modell_quellen': sources,
        'exe': exe,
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
    # INFO nur, wenn Modelle und beide Adapter ohne Erzwingung gesund sind: EXE gepinnt, beide an.
    healthy = (status['gewaehlt'] is not None
               and all(state == 'ok' for state in status['modelle'].values())
               and status['exe']['zustand'] == 'gepinnt'
               and status['exe']['beat']['zustand'] == 'an'
               and status['exe']['phrase']['zustand'] == 'an')
    if healthy:
        logger.info('Rekordbox-Laufzeit: %s', status['summary'])
    else:
        logger.warning('Rekordbox-Laufzeit: %s', status['summary'])
    return status


def log_runtime_status(logger: logging.Logger) -> dict | None:
    """Loggt den Status einmal pro Prozess: INFO wenn alles passt, sonst WARNING.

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
