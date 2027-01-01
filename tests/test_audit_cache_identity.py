"""Regression evidence for source changes and safe cache recovery."""
import os
import sqlite3
import time
from hpg_core import caching
from hpg_core.mix_analyser_metadata import metadata_signature
from hpg_core.models import Track


def isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "cache.db"))
    monkeypatch.setattr(caching, "LOCK_FILE", str(tmp_path / "cache.lock"))
    monkeypatch.setenv("HPG_MIX_ANALYSER_DB", str(tmp_path / "absent.db"))
    caching.init_cache()


def make_track(path, signature=""):
    return Track(filePath=str(path), fileName=path.name, bpm=128.0, duration=10.0,
                 genre="Techno", analysis_mode="librosa_full_or_tail",
                 rekordbox_signature=signature)


def test_bad_phrase_value_cannot_hide_other_tracks(tmp_path, monkeypatch):
    isolate(tmp_path, monkeypatch)
    good, bad = tmp_path / "good.wav", tmp_path / "bad.wav"
    for path in (good, bad):
        path.write_bytes(b"data")
        assert caching.cache_track(caching.generate_cache_key(str(path)), make_track(path))
    with sqlite3.connect(caching.CACHE_FILE) as db:
        db.execute("UPDATE cache SET data=json_set(data, '$.phrases', 'not JSON') "
                   "WHERE filepath=?", (str(bad),))
    tracks = caching.cached_folder_tracks(str(tmp_path))
    assert tracks is not None
    assert [track.filePath for track in tracks] == [str(good)]


def test_restored_mtime_does_not_reuse_old_audio(tmp_path, monkeypatch):
    isolate(tmp_path, monkeypatch)
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"old data")
    stat = audio.stat()
    old = caching.generate_cache_key(str(audio))
    assert caching.cache_track(old, make_track(audio))
    assert caching.get_cached_track(old, str(audio)) is not None
    time.sleep(.02)
    audio.write_bytes(b"new data")
    os.utime(audio, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert audio.stat().st_size == stat.st_size
    assert audio.stat().st_mtime_ns == stat.st_mtime_ns
    assert caching.generate_cache_key(str(audio)) != old
    assert caching.get_cached_track(old, str(audio)) is None
    assert not caching.cache_track(old, make_track(audio))
    assert caching.cached_folder_tracks(str(tmp_path)) == []


def test_drive_without_change_time_uses_timestamps_and_never_reads_the_music(tmp_path, monkeypatch):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"data")
    monkeypatch.setattr(caching, "_windows_change_ns", lambda handle: None)
    monkeypatch.setattr(caching.hashlib, "file_digest", lambda *_: (_ for _ in ()).throw(AssertionError("gelesen")))
    before = caching.generate_cache_key(str(audio))
    assert before is not None and before == caching.generate_cache_key(str(audio))
    audio.write_bytes(b"longer data")
    assert caching.generate_cache_key(str(audio)) != before


def test_exact_copy_identity_distinguishes_bytes_not_paths(tmp_path):
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    a.write_bytes(b"music")
    b.write_bytes(b"music")
    assert caching.audio_content_identity(str(a)) == caching.audio_content_identity(str(b))
    b.write_bytes(b"other")
    assert caching.audio_content_identity(str(a)) != caching.audio_content_identity(str(b))
    assert caching.audio_content_identity(str(tmp_path / "absent.wav")) is None


def test_marker_recovery_preserves_valid_current_row_and_archives_invalid(tmp_path, monkeypatch):
    isolate(tmp_path, monkeypatch)
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"data")
    key = caching.generate_cache_key(str(audio))
    assert caching.cache_track(key, make_track(audio))
    with sqlite3.connect(caching.CACHE_FILE) as db:
        original = db.execute("SELECT key,filepath,version,data FROM cache WHERE key=?", (key,)).fetchone()
        db.execute("INSERT INTO cache VALUES (?, ?, ?, ?)",
                   ("bad", "wrong_path", caching.CACHE_VERSION, "not-json"))
        bad = db.execute("SELECT key,filepath,version,data FROM cache WHERE key='bad'").fetchone()
        db.execute("DELETE FROM cache WHERE key='version'")
    assert caching.get_cached_track(key, str(audio)) is None
    caching.init_cache()
    with sqlite3.connect(caching.CACHE_FILE) as db:
        recovered = db.execute("SELECT key,filepath,version,data FROM cache WHERE key=?", (key,)).fetchone()
        archive = db.execute("SELECT key,filepath,version,data FROM cache_history WHERE key='bad'").fetchone()
    assert recovered == original
    assert archive == bad
    assert caching.get_cached_track(key, str(audio)) is not None


def test_metadata_signature_invalidates_current_fallback_key(tmp_path):
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"data")
    old = metadata_signature(dict(bpm=128.0, key="Amin"))
    new = metadata_signature(dict(key="Cmaj", bpm=142.0))
    assert old != new
    assert old == metadata_signature(dict(key="Amin", bpm=128.0))
    assert caching.generate_cache_key(str(audio), old) != caching.generate_cache_key(str(audio), new)


def test_alias_merge_preserves_stored_source_path(tmp_path, monkeypatch):
    isolate(tmp_path, monkeypatch)
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"data")
    key = caching.generate_cache_key(str(audio))
    assert caching.cache_track(key, make_track(audio))
    alias = str(audio.parent) + os.sep + "." + os.sep + audio.name
    assert caching.merge_cached_ai_metadata(key, alias, {}, expected_source_key=key)
    assert caching.get_cached_track(key, str(audio)).filePath == str(audio)



def test_optional_external_metadata_change_invalidates_analysis_cache(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from hpg_core import analysis
    from hpg_core.ai_models import cue_service
    from hpg_core.mix_analyser_metadata import read_collection_metadata

    isolate(tmp_path, monkeypatch)
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"mock audio, cache-only never decodes")
    external = tmp_path / "external.db"
    monkeypatch.setenv("HPG_MIX_ANALYSER_DB", str(external))
    stat = audio.stat()
    with sqlite3.connect(external) as db:
        db.execute("CREATE TABLE tracks (file_path TEXT PRIMARY KEY, artist TEXT, title TEXT,bpm REAL,key TEXT)")
        db.execute("CREATE TABLE audio_locations (path TEXT PRIMARY KEY,size INTEGER,mtime_ns INTEGER)")
        db.execute("INSERT INTO tracks VALUES(?,?,?,?,?)", (str(audio), "A", "B", 128., "Amin"))
        db.execute("INSERT INTO audio_locations VALUES(?,?,?)", (str(audio), stat.st_size, stat.st_mtime_ns))
    monkeypatch.setattr(analysis, "get_rekordbox_importer",
                        lambda: SimpleNamespace(get_track_data=lambda _: None,
                                                get_track_signature=lambda _: ""))
    monkeypatch.setattr(cue_service, "core_fingerprint", lambda: "a" * 64)
    # Ohne Tags liefert die Sammlung auch die Namen; sie gehoeren zur Signatur.
    sig = metadata_signature(read_collection_metadata(str(audio)),
                             consumed_names={"artist": "A", "title": "B"}) + "|neural:" + "a" * 64
    key = caching.generate_cache_key(str(audio), sig)
    assert caching.cache_track(key, make_track(audio, sig))
    assert analysis.analyze_track(str(audio), cache_policy="only").bpm == 128.
    assert [track.bpm for track in caching.cached_folder_tracks(str(tmp_path))] == [128.]
    with sqlite3.connect(external) as db:
        db.execute("UPDATE tracks SET bpm=142., key='Cmaj'")
    assert analysis.analyze_track(str(audio), cache_policy="only") is None
    assert caching.cached_folder_tracks(str(tmp_path)) == []


    # A source replacement with restored file timestamps must not borrow
    # the old external collection row either (Windows ChangeTime).
    if os.name == "nt":
        time.sleep(.02)
        audio.write_bytes(b"other audio, cache-only never decodes")  # same length below if necessary
        if audio.stat().st_size != stat.st_size:
            audio.write_bytes(b"x" * stat.st_size)
        os.utime(audio, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        assert audio.stat().st_size == stat.st_size
        assert read_collection_metadata(str(audio)) == {}



def test_exact_rekordbox_path_rejects_source_replaced_during_snapshot(tmp_path, monkeypatch):
    import ntpath
    import struct
    import wave
    from hpg_core import rekordbox_importer as rb

    isolate(tmp_path, monkeypatch)
    audio = tmp_path / "same_duration.wav"

    def write_wave(value):
        with wave.open(str(audio), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(8000)
            handle.writeframes(struct.pack("<h", value) * 24000)

    write_wave(13)
    importer = rb.RekordboxImporter()
    importer.db = object()
    importer.track_cache[ntpath.normcase(ntpath.normpath(str(audio)))] = rb.RekordboxTrackData(
        bpm=128, key="Am", title="old title", duration=3., file_size=audio.stat().st_size)
    assert importer.get_track_data(str(audio)) is not None
    assert importer.get_track_data(str(audio)) is not None
    time.sleep(.02)
    stat = audio.stat()
    write_wave(413)
    os.utime(audio, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert audio.stat().st_size == stat.st_size
    assert importer.get_track_data(str(audio)) is None



def test_bound_external_row_does_not_resurrect_unbound_fallback(tmp_path, monkeypatch):
    isolate(tmp_path, monkeypatch)
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"data")
    old = "|neural:" + "a" * 64
    bound = metadata_signature({"bpm": 142., "key": "Cmaj"}) + old
    old_key = caching.generate_cache_key(str(audio), old)
    new_key = caching.generate_cache_key(str(audio), bound)
    assert caching.cache_track(old_key, make_track(audio, old))
    assert caching.cache_track(new_key, make_track(audio, bound))
    assert caching.get_cached_track(new_key, str(audio)) is not None
    assert caching.get_cached_track(old_key, str(audio)) is None
    with sqlite3.connect(caching.CACHE_FILE) as db:
        archived = db.execute("SELECT key FROM cache_history WHERE reason=?",
                              ("external_provenance_unbound",)).fetchone()
    assert archived == (old_key,)
