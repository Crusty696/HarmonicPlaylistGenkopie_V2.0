"""Eigene, geprüfte Kopie der Rekordbox-KI-Modelle.

HPG lädt die Modelle nur, wenn ihre Prüfsummen exakt zu den gepinnten Werten
passen. Ein Rekordbox-Update kann die Dateien ersetzen oder entfernen. Darum
übernimmt dieses Modul passende Dateien einmalig in einen HPG-eigenen Ordner
(`%LOCALAPPDATA%\\HPG\\rekordbox_models`, umlenkbar oder abschaltbar über
`HPG_MODEL_STORE_DIR`) und bevorzugt danach die Kopie.

Regeln:
- Eine Kopie gilt nur, wenn alle Dateien ihrer Einheit exakt zu den Prüfsummen passen.
  Die Prüfung liest bei jeder Auswahl den Dateiinhalt frisch (kein Cache).
- Zielordner sind inhaltsadressiert: `<einheit>/<manifest-id>[-n]/`. Neue Kopien entstehen in einem
  eigenen Staging-Ordner und werden per Umbenennen auf einen noch nicht vorhandenen Namen gesetzt.
- HPG löscht oder verschiebt nie etwas, das es nicht im selben Aufruf selbst angelegt hat. Ein vorhandenes
  ungültiges Ziel bleibt liegen; die neue Kopie bekommt den nächsten freien Namen.
- Jeder Fehler (Platz, Rechte, Rennen mit anderen Prozessen) fällt auf den Rekordbox-Pfad zurück.
"""
from dataclasses import dataclass
import hashlib
import logging
import os
from pathlib import Path
import re
import shutil
import threading
import uuid

logger = logging.getLogger(__name__)

STORE_ENV = 'HPG_MODEL_STORE_DIR'
_OFF_VALUES = frozenset({'', '0', 'off', 'none', 'false', 'disabled', 'aus'})
_VERSION_PATTERN = re.compile(r'rekordbox\s+(\d+(?:\.\d+)*)$', re.IGNORECASE)
_CHUNK = 1024 * 1024
_MAX_VARIANTS = 64

CUE_FILES = {'samplecnn.onnx': 'samplecnn',
             'cue_prediction_model_no_abs_position.onnx': 'cue'}

# Rekordbox 7.3.0, SHA-256 der fünf von HPG verwendeten ONNX-Dateien.
EMBED_MODEL_HASHES = {
    'cnn_embedding.onnx': '27d9ad6e13c077f0c0a20cd786b0c746312aebfc1063f56011defdc10e574c4e',
    'model_energy.onnx': 'c6818a83050beecbb4e701e5092a9670ac74ca787f505bf79797b2eba6f5b69b',
    'norm_before_umap.onnx': '9c5b7c9866e77da5d68725d6244cb5c41004f9e7849c5edd404128aabd237bb2',
    'umap_embedder.onnx': 'ba50cc71849ffef6c1eb6d7fb4e46b56094c4e7e3f092b74c831741acc583323',
    'norm_after_umap.onnx': '4fe1a26467ce24eb144ad6acb4307abfd6f64143f40d781b03a8496236e25aa2',
}

_lock = threading.RLock()
_ingest_failed: set[tuple[str, str, str]] = set()
_source_checked: set[tuple[str, str, str]] = set()
_warned: set[tuple[str, ...]] = set()


@dataclass(frozen=True)
class ModelDirs:
    cue: Path
    model7: Path
    model8: Path


def reset_state():
    """Prozessweite Merker (Fehlschläge, einmalige Warnungen) zurücksetzen."""
    with _lock:
        _ingest_failed.clear()
        _source_checked.clear()
        _warned.clear()


def default_expected():
    """Erwartete Prüfsummen je Einheit und relativem Dateinamen."""
    from .beat_predictor import MODEL_HASHES as beat_hashes
    from .cue_predictor import MODEL_HASHES as cue_hashes
    expected = {'cue': {name: cue_hashes[key] for name, key in CUE_FILES.items()}}
    for model_id in ('model7', 'model8'):
        expected[model_id] = dict(beat_hashes[model_id])
    expected['embed_model'] = dict(EMBED_MODEL_HASHES)
    return expected


def store_root(environ=None):
    """Ordner der HPG-Kopie oder None, wenn sie abgeschaltet ist."""
    environ = os.environ if environ is None else environ
    configured = environ.get(STORE_ENV)
    if configured is not None:
        configured = configured.strip()
        return None if configured.lower() in _OFF_VALUES else Path(configured)
    base = environ.get('LOCALAPPDATA', '').strip()
    return Path(base) / 'HPG' / 'rekordbox_models' if base else None


def _unit_subdir(unit):
    return Path(unit) if unit in ('cue', 'embed_model') else Path('beat') / unit


def _file(directory, name):
    return Path(directory).joinpath(*name.split('/'))


def _digest(path):
    """SHA-256 des aktuellen Dateiinhalts; bewusst ohne Cache."""
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(_CHUNK), b''):
            digest.update(chunk)
    return digest.hexdigest()


def check_unit(directory, expected):
    """(True, '') wenn alle Dateien vorhanden sind und exakt passen, sonst (False, Grund)."""
    problems = []
    for name, sha in expected.items():
        try:
            actual = _digest(_file(directory, name))
        except OSError:
            problems.append(f'fehlt: {name}')
            continue
        if actual != sha:
            problems.append(f'Pruefsumme weicht ab: {name}')
    return (not problems, '; '.join(problems))


def _warn_once(*key_and_text):
    *key, text = key_and_text
    key = tuple(key)
    with _lock:
        if key in _warned:
            return
        _warned.add(key)
    logger.warning(text)


def _rekordbox_version(root):
    name = Path(root).name
    match = _VERSION_PATTERN.match(name)
    return match.group(1) if match else (name or 'unbekannt')


def _remove_tree(path):
    shutil.rmtree(path, ignore_errors=True)


def _copy_verified(source, target, expected_sha):
    """Kopiert und hasht dieselben Bytes; Abweichung ist ein Fehler."""
    digest = hashlib.sha256()
    target.parent.mkdir(parents=True, exist_ok=True)
    with source.open('rb') as src, target.open('wb') as dst:
        for chunk in iter(lambda: src.read(_CHUNK), b''):
            digest.update(chunk)
            dst.write(chunk)
        dst.flush()
        os.fsync(dst.fileno())
    if digest.hexdigest() != expected_sha:
        raise ValueError(f'Pruefsumme der Kopie weicht ab: {target.name}')


def manifest_id(expected):
    """Kurze ID der erwarteten Dateiliste samt Prüfsummen (Name des Zielordners)."""
    lines = '\n'.join(f'{name}:{sha}' for name, sha in sorted(expected.items()))
    return hashlib.sha256(lines.encode('utf8')).hexdigest()[:16]


def _candidate(unit_base, manifest, index):
    return Path(unit_base) / (manifest if index == 1 else f'{manifest}-{index}')


def find_valid(unit_base, expected):
    """Erste gültige Kopie der Einheit und der Grund der ersten ungültigen (oder '')."""
    manifest = manifest_id(expected)
    pattern = re.compile(re.escape(manifest) + r'(?:-(\d+))?$')
    try:
        names = os.listdir(unit_base)
    except (FileNotFoundError, NotADirectoryError):
        return None, ''
    variants = []
    for name in names:
        match = pattern.match(name)
        if match:
            variants.append((int(match.group(1) or 1), name))
    first_reason = ''
    for _, name in sorted(variants):  # numerisch, Lücken und Nicht-Ordner stören nicht
        candidate = Path(unit_base) / name
        if not candidate.is_dir():
            continue
        ok, reason = check_unit(candidate, expected)
        if ok:
            return candidate, ''
        first_reason = first_reason or reason
    return None, first_reason


def _ingest(source_dir, unit_base, expected):
    """Neue Kopie anlegen und ihren Pfad liefern. Entfernt höchstens den eigenen Staging-Ordner."""
    unit_base = Path(unit_base)
    manifest = manifest_id(expected)
    unit_base.mkdir(parents=True, exist_ok=True)
    staging = unit_base / f'.staging-{os.getpid()}-{uuid.uuid4().hex}'
    staging.mkdir()
    try:
        for name, sha in expected.items():
            _copy_verified(_file(source_dir, name), _file(staging, name), sha)
        ok, reason = check_unit(staging, expected)
        if not ok:
            raise ValueError(reason)
        for index in range(1, _MAX_VARIANTS + 1):
            target = _candidate(unit_base, manifest, index)
            if not target.exists():
                try:
                    os.rename(staging, target)  # scheitert unter Windows, wenn das Ziel existiert
                    return target
                except OSError:
                    if not target.exists():
                        raise
            if check_unit(target, expected)[0]:
                return target  # anderer Prozess war schneller; seine Kopie bleibt unangetastet
        raise OSError('kein freier Zielname fuer die Modellkopie')
    finally:
        _remove_tree(staging)


def resolve_unit(unit, source_dir, expected, root, rekordbox_root=None):
    """Pfad für eine Einheit wählen: gültige Kopie, sonst Rekordbox (mit Übernahme)."""
    source_dir = Path(source_dir)
    version = _rekordbox_version(rekordbox_root if rekordbox_root is not None else source_dir)
    if root is None:
        if unit == 'embed_model':
            ok, reason = check_unit(source_dir, expected)
            if not ok:
                _warn_once('unusable', unit, str(source_dir), reason,
                           f'Embeddings nicht verfügbar: {source_dir} ({reason}). HPG-Kopie deaktiviert.')
        return source_dir
    unit_base = Path(root) / _unit_subdir(unit)
    token = (os.path.normcase(str(root)), os.path.normcase(str(source_dir)), unit)
    try:
        store_dir, store_reason = find_valid(unit_base, expected)
    except OSError as exc:
        store_dir, store_reason = None, f'{type(exc).__name__}: {exc}'
    if store_dir is not None:
        with _lock:
            first = token not in _source_checked
            _source_checked.add(token)
        if first and source_dir.exists():
            src_ok, src_reason = check_unit(source_dir, expected)
            if not src_ok:
                _warn_once('changed', unit, str(source_dir), src_reason,
                           f'Rekordbox {version}: Modelle {unit} weichen von den gepinnten Pruefsummen ab '
                           f'({src_reason}). HPG nutzt weiter die gepruefte Kopie {store_dir}; '
                           f'sie wird nicht ueberschrieben.')
        return store_dir
    src_ok, src_reason = check_unit(source_dir, expected)
    if src_ok:
        with _lock:
            failed = token in _ingest_failed
        if not failed:
            try:
                return _ingest(source_dir, unit_base, expected)
            except Exception as exc:
                with _lock:
                    _ingest_failed.add(token)
                logger.warning('Rekordbox-Modelle %s konnten nicht in die HPG-Kopie unter %s uebernommen werden '
                               '(%s: %s); nutze weiter den Rekordbox-Pfad.',
                               unit, unit_base, type(exc).__name__, exc)
        return source_dir
    if source_dir.exists() or unit == 'embed_model':
        extra = f' HPG-Kopie ungueltig ({store_reason}).' if store_reason else ''
        _warn_once('unusable', unit, str(source_dir), src_reason,
                   f'Rekordbox {version}: Modelle {unit} passen nicht zu den gepinnten Pruefsummen '
                   f'({src_reason}); keine gepruefte Kopie vorhanden.{extra}')
    return source_dir


def resolve_embedding_model(rekordbox_root=None, environ=None, expected=None):
    """Separat auflösen, damit die Kernanalyse keine Zusatzmodelle lesen muss."""
    environ = os.environ if environ is None else environ
    hashes = EMBED_MODEL_HASHES if expected is None else expected
    override = environ.get('HPG_EMBEDDING_MODEL')
    if override:
        path = Path(override)
        files = {path.name if name == 'cnn_embedding.onnx' else name: sha
                 for name, sha in hashes.items()}
        ok, reason = check_unit(path.parent, files)
        if not ok:
            _warn_once('override', str(path), reason,
                       f'Embeddings nicht verfügbar: HPG_EMBEDDING_MODEL={path} ({reason}).')
        return path
    if rekordbox_root is None:
        rekordbox_root = environ.get('HPG_REKORDBOX_ROOT', '').strip()
        if not rekordbox_root:
            from .rekordbox_runtime import REKORDBOX_ROOT
            rekordbox_root = REKORDBOX_ROOT
    source = Path(rekordbox_root) / 'models' / 'embed_model'
    directory = resolve_unit('embed_model', source, hashes, store_root(environ), rekordbox_root)
    return directory / 'cnn_embedding.onnx'


def resolve_model_dirs(rekordbox_root, environ=None, expected=None):
    """Modellordner wählen. Gesetzte Umgebungsvariablen gewinnen unverändert."""
    environ = os.environ if environ is None else environ
    rekordbox_root = Path(rekordbox_root)
    cue_source = rekordbox_root / 'models' / 'detect_cue_model'
    beat_source = rekordbox_root / 'models' / 'detect_beat'
    cue_env, beat_env = environ.get('HPG_CUE_MODEL_DIR'), environ.get('HPG_BEAT_MODEL_DIR')
    root = None
    if cue_env is None or beat_env is None:
        root = store_root(environ)
        expected = expected if expected is not None else default_expected()
    if cue_env is not None:
        cue = Path(cue_env)
    else:
        cue = resolve_unit('cue', cue_source, expected['cue'], root, rekordbox_root)
    if beat_env is not None:
        beat_root = Path(beat_env)
        return ModelDirs(cue, beat_root / 'model7', beat_root / 'model8')
    return ModelDirs(cue,
                     resolve_unit('model7', beat_source / 'model7', expected['model7'], root, rekordbox_root),
                     resolve_unit('model8', beat_source / 'model8', expected['model8'], root, rekordbox_root))
