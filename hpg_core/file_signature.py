from pathlib import Path


def file_signature(pfad: Path) -> tuple:
    try:
        stat = pfad.stat()
    except FileNotFoundError:
        return (str(pfad.resolve()), False)
    return (
        str(pfad.resolve()), True, stat.st_size, stat.st_mtime_ns,
        stat.st_ctime_ns, stat.st_ino,
    )
