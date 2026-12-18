"""Verträge der beiden Signatur- und Messwerkzeug-Verbraucher."""
from unittest.mock import Mock

import pytest

from hpg_core import candidate_preferences, tolerances
from tools import paar_kandidaten_messen, playlist_kandidaten_messen


@pytest.mark.parametrize("module", [candidate_preferences, tolerances])
def test_signature_for_missing_and_present_text(module, tmp_path):
    path = tmp_path / "test.txt"
    assert module._dateisignatur(path) == (str(path.resolve()), False)
    path.write_bytes(b"text")
    stat = path.stat()
    assert module._dateisignatur(path) == (
        str(path.resolve()), True, 4, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino,
    )


@pytest.mark.parametrize("module", [paar_kandidaten_messen, playlist_kandidaten_messen])
@pytest.mark.parametrize("broken", [True, False])
def test_measurement_rows_without_database(module, tmp_path, monkeypatch, broken):
    import sqlite3
    from hpg_core import caching

    placeholder = tmp_path / "placeholder.txt"
    placeholder.touch()
    monkeypatch.setattr(caching, "CACHE_FILE", str(placeholder))
    monkeypatch.setattr(caching, "dict_to_track", lambda data: data["name"])
    conn = Mock()
    if broken:
        conn.execute.side_effect = sqlite3.OperationalError("synthetic")
    else:
        conn.execute.return_value = [('{"name":"A"}',), ('{"name":"B"}',)]
    monkeypatch.setattr(sqlite3, "connect", lambda path: conn)
    assert module._lade_tracks() == ([] if broken else ["A", "B"])
    conn.close.assert_called_once_with()
