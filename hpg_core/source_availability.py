"""Prueft Quellpfade, ohne Originale zu decodieren oder zu aendern."""
import os


def source_is_available(path):
    """Lesbare Datei, deren Pfad in einer Playlistzeile stehen darf."""
    if not path or not isinstance(path, str) or "\r" in path or "\n" in path:
        return False
    try:
        if not os.path.isfile(path):
            return False
        with open(path, "rb"):
            return True
    except (OSError, ValueError):
        return False
