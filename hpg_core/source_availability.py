"""Check source paths without decoding or modifying original audio."""
import os


def source_is_available(path):
    """A local source must be a readable file and safe in a playlist path."""
    if not path or not isinstance(path, str) or "\r" in path or "\n" in path:
        return False
    try:
        if not os.path.isfile(path):
            return False
        with open(path, "rb"):
            return True
    except (OSError, ValueError):
        return False
