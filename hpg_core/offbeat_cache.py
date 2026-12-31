"""Separater Cache für drei lokal gemessene Bassmuster je Psytrance-Titel."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from . import caching

_SCHEMA = 1
_APP_ID = 0x4850474F  # HPGO
_DETECTOR = 1  # Bei Änderungen an Fensterwahl, Messung oder Auswertung erhöhen.
_GRID_FIELDS = (
    "duration", "bpm", "first_downbeat", "downbeat_confidence", "bar_position_status",
    "beatgrid_source", "beatgrid_status", "beatgrid_windows_checked",
    "beatgrid_max_phase_error_ms", "grid_phase_method", "grid_time_offset_ms",
)
_DIGEST = re.compile("[0-9a-f]{64}")
_BITS = re.compile("[01]{3}")


def _checksum(key: str, bits: str) -> str:
    return hashlib.sha256((key + bits).encode("ascii")).hexdigest()


class OffbeatCache:
    """Eine Verbindung je Worker. Ohne Kontext wird keine Datenbank geöffnet."""

    def __init__(self, path=None):
        base = Path(caching.CACHE_FILE)
        self.path = Path(path) if path is not None else base.with_suffix(f".offbeat_v{_SCHEMA}.db")
        self._db = None

    def __enter__(self):
        if self._db is not None:
            raise RuntimeError("Offbeat-Cache bereits geöffnet")
        base = Path(caching.CACHE_FILE)
        if self.path.resolve() == base.resolve() or (
            self.path.exists() and base.exists() and self.path.samefile(base)
        ):
            raise ValueError("Die Analysedatenbank ist kein Offbeat-Cache")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=2.0)
        try:
            # Auch bei parallelem Erststart niemals eine fremde DB initialisieren.
            with db:
                db.execute("BEGIN IMMEDIATE")
                app_id = db.execute("PRAGMA application_id").fetchone()[0]
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if not app_id and not version and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    db.execute("CREATE TABLE results (key TEXT PRIMARY KEY, bits TEXT NOT NULL, digest TEXT NOT NULL)")
                    db.execute(f"PRAGMA application_id = {_APP_ID}")
                    db.execute(f"PRAGMA user_version = {_SCHEMA}")
                elif (app_id, version) != (_APP_ID, _SCHEMA):
                    raise ValueError("Unbekanntes Datenbankformat im Offbeat-Cache")
        except BaseException:
            db.close()
            raise
        self._db = db
        return self

    def __exit__(self, *_):
        self._db.close()
        self._db = None

    @staticmethod
    def key(track) -> str | None:
        """Der aktuelle Fensterplan prüft die Rasterfreigabe auch bei einem Cachetreffer."""
        from .offbeat_dsp import window_starts
        from .offbeat_model import MODEL_HASH

        try:
            windows = window_starts(track)
            if len(windows) != 3:
                return None
            path = os.fspath(track.filePath)
            with open(path, "rb") as handle:
                snapshot = caching._file_snapshot(handle)
            values = [_DETECTOR, MODEL_HASH, caching.cache_path_identity(path), snapshot,
                      getattr(track, "_pcm_identity", None), windows,
                      *(getattr(track, field, None) for field in _GRID_FIELDS)]
            data = json.dumps(values, allow_nan=False, separators=(",", ":"))
        except (OSError, AttributeError, TypeError, ValueError, OverflowError):
            return None
        return hashlib.sha256(data.encode("ascii")).hexdigest()

    def get(self, key: str | None) -> tuple[str, tuple[str, ...]] | None:
        from .offbeat_dsp import classify_patterns

        if not isinstance(key, str) or not _DIGEST.fullmatch(key):
            return None
        row = self._db.execute("SELECT bits, digest FROM results WHERE key=?", (key,)).fetchone()
        if row is None:
            return None
        bits, digest = row
        if not isinstance(bits, str) or not re.fullmatch("[01]{9}", bits) or digest != _checksum(key, bits):
            return None
        # Nur die Messung speichern. Eine separat gespeicherte Klasse könnte
        # nach einer beschädigten Zeile fälschlich eine Freigabe vortäuschen.
        patterns = (bits[:3], bits[3:6], bits[6:])
        return classify_patterns(patterns), patterns

    def put(self, key: str | None, result: tuple[str, tuple[str, ...]]) -> None:
        from .offbeat_dsp import classify_patterns

        if key is None or result == ("unknown", ()):
            # Nicht lesbare Quellen und abgebrochene Messungen erneut versuchen.
            return
        if not isinstance(key, str) or not _DIGEST.fullmatch(key):
            raise ValueError("Ungültiger Offbeat-Schlüssel")
        status, patterns = result
        if (not isinstance(patterns, tuple) or len(patterns) != 3
                or not all(isinstance(p, str) and _BITS.fullmatch(p) for p in patterns)
                or classify_patterns(patterns) != status):
            raise ValueError("Ungültiger Offbeat-Befund")
        bits = "".join(patterns)
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO results (key, bits, digest) VALUES (?, ?, ?)",
                (key, bits, _checksum(key, bits)),
            )
