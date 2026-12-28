"""Regressionen zu den Befunden 1, 2, 8 und 9 der Gegenpruefung vom 24.12.2026."""
import os
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import numpy as np
import pytest

from hpg_core import analysis, caching, downbeat, measurement_contract
from hpg_core import rekordbox_importer as rb
from hpg_core.ai_models import cue_service
from hpg_core.models import Track

PRODUCER = "a" * 64
RB_HASH = "b" * 64


@pytest.mark.parametrize("starts", [(0.0, 1.0, 2.0), (0.0, 2.0, 4.0)])
def test_ueberlappende_fenster_ergeben_gueltige_diagnose(monkeypatch, starts):
    """Befund 1: Kurze Titel haben ueberlappende Standardfenster."""
    monkeypatch.setattr(downbeat, "_beat_phase_from_fold", lambda *_: (0.0, 0.9))
    result = downbeat.validate_beatgrid_windows(
        [(start, np.ones(16000)) for start in starts], 8000, 120, anchor=0,
        collect_diagnostics=True)
    assert result.status == "verified" and result.windows_checked == 3
    snapshot = measurement_contract.measurement_snapshot({}, result)
    assert [w["reason"] for w in snapshot["grid"]["window_diagnostics"]] == ["measured"] * 3


@pytest.fixture
def quelle(tmp_path, monkeypatch):
    """Isolierter Cache, eigene Sammlungs-DB und ein Titel ohne echtes Audio."""
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "cache.db"))
    monkeypatch.setattr(caching, "LOCK_FILE", str(tmp_path / "cache.lock"))
    external = tmp_path / "extern.db"
    monkeypatch.setenv("HPG_MIX_ANALYSER_DB", str(external))
    monkeypatch.setattr(cue_service, "core_fingerprint", lambda: PRODUCER)
    caching.init_cache()
    audio = tmp_path / "titel.wav"
    audio.write_bytes(b"kein Audio, Nur-Cache decodiert nicht")
    stat = audio.stat()
    with closing(sqlite3.connect(external)) as db, db:
        db.execute("CREATE TABLE tracks (file_path TEXT PRIMARY KEY, artist TEXT, title TEXT, bpm REAL, key TEXT)")
        db.execute("CREATE TABLE audio_locations (path TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER)")
        db.execute("INSERT INTO tracks VALUES (?,?,?,?,?)", (str(audio), "A", "B", 128.0, "Amin"))
        db.execute("INSERT INTO audio_locations VALUES (?,?,?)", (str(audio), stat.st_size, stat.st_mtime_ns))

    def extern(sql):
        with closing(sqlite3.connect(external)) as db, db:
            db.execute(sql)

    def rekordbox(record):
        importer = SimpleNamespace(get_track_data=lambda _: record,
                                   get_track_signature=lambda _: RB_HASH if record else "")
        monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: importer)
        monkeypatch.setattr(rb, "get_rekordbox_importer", lambda: importer)

    return SimpleNamespace(ordner=str(tmp_path), pfad=str(audio), extern=extern, rekordbox=rekordbox)


def _speichern(quelle, monkeypatch, **felder):
    """Legt die Zeile unter genau dem Schluessel ab, den analyze_track verlangt."""
    keys = []
    original = caching.generate_cache_key
    with monkeypatch.context() as patch:
        patch.setattr(analysis, "generate_cache_key",
                      lambda path, signature="": keys.append((original(path, signature), signature)) or keys[-1][0])
        assert analysis.analyze_track(quelle.pfad, cache_policy="only") is None
    key, signature = keys[0]
    track = Track(filePath=quelle.pfad, fileName=os.path.basename(quelle.pfad), duration=10.0,
                  genre="Techno", rekordbox_signature=signature,
                  **{"bpm": 128.0, "analysis_mode": "librosa_full_or_tail", **felder})
    assert caching.cache_track(key, track)


def _urteile(quelle):
    """(Ordnervorschau, Nur-Cache-Analyse) als gueltig oder ungueltig."""
    return (bool(caching.cached_folder_tracks(quelle.ordner)),
            analysis.analyze_track(quelle.pfad, cache_policy="only") is not None)


def test_ueberlappende_alte_fenster_loesen_keine_neuanalyse_aus(quelle, monkeypatch):
    """Befund 2: Gleiche Analyse, also bleiben gespeicherte Ergebnisse gueltig."""
    quelle.rekordbox(None)
    monkeypatch.setattr(downbeat, "_beat_phase_from_fold", lambda *_: (0.0, 0.9))
    grid = downbeat.validate_beatgrid_windows(
        [(start, np.ones(16000)) for start in (0.0, 1.0, 2.0)], 8000, 120, anchor=0,
        collect_diagnostics=True)
    _speichern(quelle, monkeypatch, beatgrid_source="audio", beatgrid_status=grid.status,
               beatgrid_windows_checked=grid.windows_checked,
               beatgrid_max_phase_error_ms=grid.max_phase_error_ms,
               measurement_diagnostics=measurement_contract.measurement_snapshot({}, grid))
    assert _urteile(quelle) == (True, True)


@pytest.mark.parametrize("record", [
    None,
    rb.RekordboxTrackData(bpm=None),
    rb.RekordboxTrackData(bpm=None, artist="RB", title="RB"),
    rb.RekordboxTrackData(bpm=None, title="RB"),
])
@pytest.mark.parametrize("aenderung,mit_namen", [
    ("UPDATE tracks SET bpm=142.0", False),
    ("UPDATE tracks SET key='Cmaj'", False),
    ("DELETE FROM tracks", False),
    ("UPDATE tracks SET artist='Neu'", True),
])
def test_vorschau_und_nur_cache_urteilen_gleich(quelle, monkeypatch, record, aenderung, mit_namen):
    """Befund 8: Externe Werte zaehlen auch bei Rekordbox-Datensatz ohne BPM."""
    quelle.rekordbox(record)
    _speichern(quelle, monkeypatch)
    assert _urteile(quelle) == (True, True)
    quelle.extern(aenderung)
    assert _urteile(quelle) == (mit_namen, mit_namen)
    if mit_namen:
        expected = getattr(record, "artist", None) or "Neu"
        assert analysis.analyze_track(quelle.pfad, cache_policy="only").artist == expected
        assert caching.cached_folder_tracks(quelle.ordner)[0].artist == "Neu"


def test_rekordbox_tempo_macht_externe_werte_belanglos(quelle, monkeypatch):
    quelle.rekordbox(rb.RekordboxTrackData(bpm=128.0, artist="RB", title="RB"))
    _speichern(quelle, monkeypatch, analysis_mode="rekordbox_fast_tail")
    quelle.extern("UPDATE tracks SET bpm=142.0, key='Cmaj', artist='Neu'")
    assert _urteile(quelle) == (True, True)


def test_externe_namen_binden_auch_mit_rekordbox_tempo(quelle, monkeypatch):
    quelle.rekordbox(rb.RekordboxTrackData(bpm=128.0))
    _speichern(quelle, monkeypatch, analysis_mode="rekordbox_fast_tail")
    assert _urteile(quelle) == (True, True)
    quelle.extern("UPDATE tracks SET artist='Neu'")
    assert _urteile(quelle) == (True, True)
    assert analysis.analyze_track(quelle.pfad, cache_policy="only").artist == "Neu"
    assert caching.cached_folder_tracks(quelle.ordner)[0].artist == "Neu"


def _importer(monkeypatch, path, record, tags):
    importer = rb.RekordboxImporter.__new__(rb.RekordboxImporter)
    importer.db, importer._ambiguous_paths = object(), set()
    importer.track_cache = {os.path.normcase(os.path.normpath(str(path))): record}
    monkeypatch.setattr(rb, "_duration_conflicts", lambda *_: False)
    monkeypatch.setattr(rb.mutagen, "File", lambda *_a, **_k: SimpleNamespace(
        info=SimpleNamespace(length=300.0), tags=tags))
    return importer


@pytest.mark.parametrize("tags,gueltig", [
    ({"TIT2": "NEW", "TPE1": "NEW"}, False),                       # ISRC fehlt, Namen widersprechen
    ({"TIT2": "NEW"}, False),                                      # nur ein Teilbeleg
    ({"TSRC": "XX1", "TIT2": "Old Song", "TPE1": "Old Artist"}, False),
    ({"TSRC": "gb-kqu-15-72232"}, True),                           # gleiche ISRC, andere Schreibweise
    ({}, True),
    ({"TIT2": "Old Song", "TPE1": "Old Artist"}, True),
    ({"TIT2": "OLD_SONG (Original Mix)", "TPE1": "old artist feat. Guest"}, True),
    ({"TIT2": "Cm - 136.00 - Old Artist - Old Song"}, True),
    ({"TIT2": "Öld Song", "TPE1": "OldArtist"}, True),
])
def test_teilbelege_zeigen_widerspruch_ohne_isrc(tmp_path, monkeypatch, tags, gueltig):
    """Befund 9: Fehlende ISRC verdeckt keine widersprechenden Namen."""
    audio = tmp_path / "titel.mp3"
    audio.write_bytes(b"x" * 100)
    record = rb.RekordboxTrackData(bpm=128.0, title="Old Song", artist="Old Artist",
                                   isrc="GBKQU1572232", duration=300.0, file_size=100)
    found = _importer(monkeypatch, audio, record, tags).get_track_data(str(audio))
    assert (found is record) is gueltig


@pytest.mark.parametrize("groesse,tags,gueltig", [
    (100 + 58, {}, True),                                          # kleine Tagaenderung
    (100 + 500_000, {"TIT2": "Old Song", "TPE1": "Old Artist"}, True),  # neues Cover
    (100 + 500_000, {}, False),                                    # ohne Beleg eine andere Datei
])
def test_abweichende_dateigroesse_braucht_einen_widerspruch(tmp_path, monkeypatch, groesse, tags, gueltig):
    """Tags aendern die Groesse; allein deshalb faellt der Datensatz nicht weg."""
    audio = tmp_path / "titel.mp3"
    audio.write_bytes(b"x" * 100)
    record = rb.RekordboxTrackData(bpm=128.0, title="Old Song", artist="Old Artist",
                                   duration=300.0, file_size=groesse)
    found = _importer(monkeypatch, audio, record, tags).get_track_data(str(audio))
    assert (found is record) is gueltig


@pytest.mark.parametrize("tags,gueltig", [
    ({"TIT2": "Old Song", "TPE1": "Old Artist", "TCON": "Techno"}, True),
    ({"TIT2": "Other", "TPE1": "Someone"}, False),
    ({}, False),
])
def test_geaenderte_datei_wird_neu_mit_rekordbox_abgeglichen(tmp_path, monkeypatch, tags, gueltig):
    audio = tmp_path / "titel.mp3"
    audio.write_bytes(b"x" * 100)
    record = rb.RekordboxTrackData(bpm=128.0, title="Old Song", artist="Old Artist",
                                   duration=300.0, file_size=100)
    importer = _importer(monkeypatch, audio, record, {"TIT2": "Old Song", "TPE1": "Old Artist"})
    assert importer.get_track_data(str(audio)) is record
    audio.write_bytes(b"y" * 120)
    monkeypatch.setattr(rb.mutagen, "File", lambda *_a, **_k: SimpleNamespace(
        info=SimpleNamespace(length=300.0), tags=tags))
    assert (importer.get_track_data(str(audio)) is record) is gueltig
