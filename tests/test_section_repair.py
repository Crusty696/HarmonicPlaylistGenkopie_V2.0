"""Regressionen fuer lokale Sektionsmessung, Quellidentitaet und Cachetreffer."""
import json
import os
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from hpg_core import analysis, caching, rekordbox_importer as rb
from hpg_core.ai_models import cue_service as cs
from hpg_core.models import Track
from hpg_core.structure_analyzer import TrackSection, TrackStructure
from tools import repair_section_features as repair


@pytest.mark.parametrize("head_seconds", [360, 600])
def test_merged_audio_and_cache_cover_both_ends_only(monkeypatch, head_seconds):
    sr = 10
    head = np.ones(head_seconds * sr, dtype=np.float32)
    tail = np.full(180 * sr, 2., dtype=np.float32)
    monkeypatch.setattr(analysis, "_load_analysis_audio", lambda *a, **kw: (tail, sr))
    monkeypatch.setattr(analysis, "analyze_structure", lambda y, *a, **kw: TrackStructure(
        sections=[TrackSection("main", 0., len(y) / sr, 0, 16, 50.)]))
    cache = analysis.FeatureCache(head, sr)
    result, _, covered = analysis.analyze_structure_windows(
        "source.wav", head, sr, 120., "House", head_seconds + 200., feature_cache=cache)
    assert covered
    windows = result._section_audio_windows
    assert windows[0][2] is cache and windows[1][2].y is tail
    segments = [analysis._section_audio_slice(s.to_dict(), windows, sr) for s in result.sections]
    assert [len(seg) for seg, _, _ in segments] == [len(head), 0, len(tail)]
    assert segments[2][1] is windows[1][2] and segments[2][2] == (0, len(tail))
    assert analysis._section_features(segments[1][0], sr, None, (0, 0)) == {}


@pytest.mark.parametrize("length,expected", [(100., True), (102., True), (103., False), (None, True)])
def test_exact_path_uses_clear_duration_conflict_only(tmp_path, monkeypatch, length, expected, caplog):
    path = tmp_path / "track.aiff"
    path.write_bytes(b"new tags")
    importer = object.__new__(rb.RekordboxImporter)
    importer.is_available = lambda: True
    importer._ambiguous_paths = set()
    record = rb.RekordboxTrackData(duration=100., file_size=9999)
    importer.track_cache = {rb.ntpath.normcase(str(path)): record}
    monkeypatch.setattr(rb.mutagen, "File", lambda p: SimpleNamespace(info=SimpleNamespace(length=length)))
    assert (importer.get_track_data(str(path)) is record) is expected
    assert ("Rekordbox-Pfad verworfen" in caplog.text) is (not expected)


def test_unreliable_xing_duration_is_not_a_conflict(tmp_path, monkeypatch):
    path = tmp_path / "track.mp3"
    path.write_bytes(b"x" * 100)
    monkeypatch.setattr(rb.mutagen, "File", lambda p: SimpleNamespace(
        info=SimpleNamespace(length=534., bitrate=320000)))
    assert not rb._duration_conflicts(str(path), 257.)


@pytest.mark.parametrize("hit,seconds", [(True, 30.), (False, 30.), (True, 99999.), (False, 99999.)])
def test_mp3_reuse_defers_count_and_preserves_limit(tmp_path, monkeypatch, hit, seconds):
    source = tmp_path / "example.MP3"
    source.write_bytes(b"identity")
    track = Track(filePath=str(source), fileName=source.name, duration=seconds,
                  analysis_mode="librosa_full_or_tail")
    monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: SimpleNamespace(get_track_data=lambda p: None))
    monkeypatch.setattr(cs, "core_fingerprint", lambda: "a" * 64)
    read = Mock(return_value=track if hit else None)
    monkeypatch.setattr(analysis, "get_cached_track", read)
    def duration(path):
        read.assert_called_once()
        return seconds
    count = Mock(side_effect=duration)
    monkeypatch.setattr(analysis, "_get_file_duration", count)
    fresh = Mock(return_value=track)
    monkeypatch.setattr(analysis, "_analyze_audio_path", fresh)
    assert analysis.analyze_track(str(source)) is (track if seconds == 30. else None)
    assert count.call_count == int(not hit)
    assert fresh.call_count == int(not hit and seconds == 30.)


def test_legacy_short_section_track_averages_are_hidden_only_on_cache_read(tmp_path):
    fields = dict(avg_bass=20., avg_mids=30., avg_highs=50., percussive_ratio=.5, spectral_flatness=.6)
    track = Track(filePath=str(tmp_path / "song.wav"), fileName="song.wav", duration=10., bpm=120.,
                  analysis_mode="rekordbox_fast_tail", **fields)
    track.sections = [
        dict(TrackSection("intro", 0., .5, 0, 1, 20.).to_dict(), **fields),
        dict(TrackSection("main", .5, 9.5, 1, 4, 60.).to_dict(), **fields),
        dict(TrackSection("outro", 9.5, 10., 4, 5, 20.).to_dict(), **fields),
    ]
    track.sections[-1]["percussive_ratio"] = .1
    payload = caching.track_to_dict(track)
    cached = caching.dict_to_track(payload)
    assert fields.keys().isdisjoint(cached.sections[0])
    assert cached.sections[1:] == track.sections[1:]
    assert cached.avg_bass == 20. and payload["sections"][0]["avg_bass"] == 20.
    assert caching.dict_to_track(payload, check_feature_producer=False).sections == track.sections


def test_digest_reuse_and_same_mtime_change(tmp_path, monkeypatch):
    path = tmp_path / "sample"
    path.write_bytes(b"one")
    config = dict(samplecnn_path=str(path), cue_model_path=str(tmp_path / "cue"),
                  beat_model7_path=str(tmp_path / "7"), beat_model8_path=str(tmp_path / "8"),
                  prefer_directml=True)
    digest = Mock(wraps=cs._read_digest)
    monkeypatch.setattr(cs, "_read_digest", digest)
    initial = cs.core_fingerprint(config)
    assert initial == cs.core_fingerprint(config)
    assert digest.call_count == 1
    stat = path.stat()
    path.write_bytes(b"two")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert cs.core_fingerprint(config) != initial
    assert digest.call_count == 2


def test_repair_dry_run_limit_resume_and_untouched_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(cs, "core_fingerprint", lambda: "a" * 64)
    monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: SimpleNamespace(
        get_track_signature=lambda path: "rb"))
    db = tmp_path / "copy.db"
    with sqlite3.connect(db) as conn:
        caching._ensure_cache_schema(conn)
        for index in range(2):
            path = tmp_path / f"{index}.wav"
            path.write_bytes(b"fixture")
            track = Track(filePath=str(path), fileName=path.name, duration=30., bpm=120.,
                          analysis_mode="librosa_full_or_tail", outro_covered=True)
            track.analysis_coverage = [dict(start=0., end=10.), dict(start=20., end=30.)]
            track.sections = [TrackSection(label, start, start + 10., 0, 5, 30.).to_dict()
                              for label, start in zip(["intro", "unanalysed", "outro"], [0., 10., 20.])]
            track.sections[0].update(dict.fromkeys(repair.BANDS | repair.BASS, .5))
            track.sections[-1]["avg_bass"] = 11.
            for signature in ("old|neural:" + "a" * 64, "rb|neural:" + "b" * 64):
                track.rekordbox_signature = signature
                conn.execute("INSERT INTO cache VALUES (?,?,?,?)",
                             (caching.generate_cache_key(str(path), signature), str(path),
                              caching.CACHE_VERSION, json.dumps(caching.track_to_dict(track))))
            track.rekordbox_signature = "rb|neural:" + "a" * 64
            raw = json.dumps(caching.track_to_dict(track))
            conn.execute("INSERT INTO cache VALUES (?,?,?,?)",
                         (caching.generate_cache_key(str(path), track.rekordbox_signature),
                          str(path), caching.CACHE_VERSION, raw))
    conn.close()
    load = Mock(return_value=np.ones(10 * repair.SR, dtype=np.float32))
    monkeypatch.setattr(repair, "_read_window", load)
    monkeypatch.setattr(analysis, "_section_features", lambda *a: dict.fromkeys(repair.BANDS | repair.BASS, .4))
    before = db.read_bytes()
    assert repair.run(db, limit=1) == 0 and db.read_bytes() == before
    assert repair.run(db, write=True, limit=1) == 0
    assert repair.run(db, write=True) == 0
    assert repair.run(db, write=True) == 0
    assert load.call_count == 3 and all(call.args[1:] == (20., 10.) for call in load.call_args_list)
    with sqlite3.connect(db) as conn:
        for raw, in conn.execute("SELECT data FROM cache"):
            row = json.loads(raw)
            original = row["sections"]
            if row["rekordbox_signature"] != "rb|neural:" + "a" * 64:
                assert "sub_energy" not in original[-1]
                continue
            assert original[0]["sub_energy"] == .5 and "avg_bass" not in original[1]
            assert original[2]["avg_bass"] == 11. and original[2]["sub_energy"] == .4
    conn.close()
    monkeypatch.setattr(caching, "CACHE_FILE", str(db))
    with pytest.raises(ValueError, match="Cachekopie"):
        repair.run(db, write=True)


@pytest.mark.parametrize("change", ["none", "different", "partial", "head", "full"])
def test_repair_only_replaces_complete_fallback_pattern_when_requested(change):
    section = dict(label="main", start_time=20., end_time=30., **dict.fromkeys(repair.BANDS, .5))
    row = dict(analysis_mode="rekordbox_fast_tail", sections=[section], **dict.fromkeys(repair.BANDS, .5))
    window = dict(start=20., end=30.)
    if change == "different":
        section["avg_bass"] = .6
    elif change == "partial":
        section["sub_energy"] = .2
    elif change == "head":
        window["start"] = 0.
    elif change == "full":
        row["analysis_mode"] = "librosa_full_or_tail"
    assert not (next(repair._pending(row, window))[1] & repair.BANDS)
    fields = next(repair._pending(row, window, True))[1]
    assert (fields >= repair.BANDS) == (change == "none")


def test_repair_uses_original_duration_for_rounded_tail(monkeypatch):
    load = Mock(return_value=np.zeros(10 * repair.SR, dtype=np.float32))
    monkeypatch.setattr(repair, "_read_window", load)
    monkeypatch.setattr(analysis, "_section_features", lambda *a: dict.fromkeys(repair.BANDS | repair.BASS, .4))
    row = dict(filePath="song.mp3", duration=30., analysis_mode="rekordbox_fast_tail",
               analysis_coverage=[dict(start=20., end=30. - .4 / repair.SR)],
               sections=[dict(label="main", start_time=20., end_time=30.)])
    assert repair.repair_sections(row) == 1
    load.assert_called_once_with("song.mp3", 20., 10.)
