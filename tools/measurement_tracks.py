import json
import os
import sqlite3
import sys


def load_tracks() -> list:
    from hpg_core import caching
    pfad = caching.CACHE_FILE
    if not os.path.exists(pfad):
        print(f"Cache-Datei nicht gefunden: {pfad}", file=sys.stderr)
        return []
    tracks = []
    conn = sqlite3.connect(pfad)
    try:
        for (row,) in conn.execute("SELECT data FROM cache WHERE key <> 'version'"):
            tracks.append(caching.dict_to_track(json.loads(row)))
    except sqlite3.OperationalError as exc:
        print(f"Cache nicht lesbar: {exc}", file=sys.stderr)
    finally:
        conn.close()
    return tracks
