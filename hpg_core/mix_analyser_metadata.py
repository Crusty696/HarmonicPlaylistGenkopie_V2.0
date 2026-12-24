"""Read optional DJ Mix Analyser metadata for an unchanged local audio file."""
import hashlib
import json
import logging
import math
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

logger = logging.getLogger(__name__)


def read_collection_metadata(file_path):
    source = Path(os.environ.get("HPG_MIX_ANALYSER_DB") or (
        Path.home() / "Documents" / "DJ-Mix-Analyser-Mix-2-Tracklist" / "collections.db"
    ))
    if not source.is_file():
        return {}
    try:
        audio = Path(file_path).resolve()
        stat = audio.stat()
        if os.name == "nt":
            from .caching import _windows_change_ns
            with audio.open("rb") as handle:
                native_change = _windows_change_ns(handle)
            if native_change is not None and native_change > max(stat.st_mtime_ns, stat.st_ctime_ns):
                # The optional DB only records byte length and mtime. A newer
                # native change timestamp may mean the file was replaced while
                # its old mtime was restored. It cannot authorize old metadata.
                return {}
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("""
                SELECT t.artist, t.title, t.bpm, t.key FROM tracks t
                JOIN audio_locations l ON l.path=t.file_path
                WHERE t.file_path=? AND l.size=? AND l.mtime_ns=?
            """, (str(audio), stat.st_size, stat.st_mtime_ns)).fetchone()
    except (OSError, sqlite3.Error, ValueError) as exc:
        logger.debug("DJ Mix Analyser metadata unavailable: %s", exc)
        return {}
    if row is None:
        return {}
    artist, title, bpm, key = row
    return dict(artist=artist, title=title, key=key,
                bpm=bpm if isinstance(bpm, (float, int)) and math.isfinite(bpm) and 20 < bpm < 300 else None)

def collection_key(value):
    """Normalize musical key notation while leaving unknown input unresolved."""
    match = re.fullmatch(r"([A-G])([#b]?)(maj|min)", str(value).strip())
    if not match:
        return None
    note, accidental, mode = match.groups()
    note += accidental
    note = {"Db":"C#", "Eb":"D#", "Gb":"F#", "Ab":"G#", "Bb":"A#"}.get(note, note)
    return note, {"min":"Minor", "maj":"Major"}[mode]


def metadata_signature(metadata, *, consumed_names=None):
    """Bind BPM/key plus names only if they actually supplied the result."""
    metadata = metadata or {}
    bpm = metadata.get("bpm")
    if not isinstance(bpm, (int, float)) or not math.isfinite(bpm) or not 20 < bpm < 300:
        bpm = None
    key = collection_key(metadata.get("key"))
    signature = ""
    if bpm is not None or key is not None:
        payload = json.dumps({"bpm": float(bpm) if bpm is not None else None, "key": key},
                             sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        signature = "|mixdb:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()
    names = {name: value for name, value in (consumed_names or {}).items()
             if name in ("artist", "title") and isinstance(value, str)
             and value.strip() not in ("", "Unknown")}
    if names:
        payload = json.dumps(names, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        signature += "|mixnames:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return signature
