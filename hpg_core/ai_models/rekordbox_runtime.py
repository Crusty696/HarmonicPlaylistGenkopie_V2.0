"""Gemeinsamer Installationspfad fuer die Rekordbox-Laufzeit und Modellartefakte."""
import hashlib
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
