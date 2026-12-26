"""Explizite Zusatzdateien für Ordnerscan und Genre-Vorschau."""
import logging
import os
from pathlib import Path

from .config import LIBRARY_EXTRA_LIST_NAME, SUPPORTED_AUDIO_EXTENSIONS


def inside_scan_root(root: str, resolved: str) -> bool:
    """Beide Pfade sind bereits aufgelöst, auch bei Windows-Junctions."""
    root = os.path.normpath(root)
    # commonpath braucht bei einer nackten UNC-Freigabe den Root-Trenner.
    if root.startswith("\\\\"):
        if not os.path.splitdrive(root)[1]:
            root += os.sep
        if not os.path.splitdrive(resolved)[1]:
            resolved = os.fspath(resolved) + os.sep
    try:
        return os.path.commonpath([root, resolved]) == root
    except ValueError:  # Verschiedene Laufwerke
        return False


def listed_audio_files(folder, formats=SUPPORTED_AUDIO_EXTENSIONS):
    source = Path(folder) / LIBRARY_EXTRA_LIST_NAME
    if not source.is_file():
        return
    with source.open(encoding="utf-8-sig") as handle:
        for line in handle:
            entry = line.strip()
            if not entry or entry.startswith("#"):
                continue
            if os.path.isabs(entry) and entry.lower().endswith(formats) and os.path.isfile(entry):
                yield os.path.abspath(entry)
            else:
                logging.getLogger(__name__).warning("Zusatztrack nicht lesbar, uebersprungen: %s", entry)
