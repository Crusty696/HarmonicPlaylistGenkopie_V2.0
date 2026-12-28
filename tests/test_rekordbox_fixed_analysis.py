"""Gespeicherte v185-Analysen bleiben unabhängig vom aktuellen Rekordbox-Bestand."""
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hpg_core import analysis, caching, rekordbox_importer, track_metadata
from hpg_core.ai_models import cue_service, native_track_beats
from tests.test_cache_reuse_after_rewrite import PRODUCER, titel  # noqa: F401
from tests.test_consulting_grid import old_grid  # noqa: F401
from tests.test_consulting_locked import _confirm, versions  # noqa: F401


@pytest.mark.parametrize("policy", ["only", "reuse"])
@pytest.mark.parametrize("state", ["added", "removed", "missing", "locked"])
def test_library_changes_keep_saved_analysis(titel, monkeypatch, state, policy):
    path = str(titel.path)
    assert caching.CACHE_VERSION == 185
    track = caching.get_cached_track(caching.generate_cache_key(path, "r" * 64 + "|neural:" + PRODUCER))
    if state == "added":
        track.rekordbox_signature = "|neural:" + PRODUCER
        track.analysis_mode = "librosa_full_or_tail"
        track.genre, track.bpm = "Psytrance", 141.
        assert caching.cache_track(caching.generate_cache_key(path, track.rekordbox_signature), track)
    elif state == "missing":
        monkeypatch.setattr(analysis, "get_rekordbox_importer", Mock(side_effect=FileNotFoundError))
    else:
        monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: SimpleNamespace(
            is_available=lambda: state == "removed", get_track_data=lambda _: None,
            get_track_signature=lambda _: ""))
    forbidden = Mock(side_effect=AssertionError("Neuanalyse oder Schreibzugriff"))
    for name in ("cache_track", "_analyze_audio_path", "_analyze_rekordbox_path"):
        monkeypatch.setattr(analysis, name, forbidden)
    before = Path(caching.CACHE_FILE).read_bytes()
    hit = analysis.analyze_track(path, cache_policy=policy)
    assert hit.analysis_origin == "cache"
    assert caching.track_to_dict(hit) == caching.track_to_dict(track)
    assert Path(caching.CACHE_FILE).read_bytes() == before
    forbidden.assert_not_called()


@pytest.mark.parametrize("reason", ["producer", "mode", "repair"])
def test_rekordbox_change_does_not_hide_real_miss(old_grid, monkeypatch, reason):
    path, rb, grid, analyze, original = old_grid
    grid[1]["time"] = .507
    if reason == "producer":
        monkeypatch.setattr(cue_service, "core_fingerprint", lambda: "b" * 64)
    elif reason == "mode":
        with closing(sqlite3.connect(caching.CACHE_FILE)) as db, db:
            db.execute("UPDATE cache SET data=json_set(data, '$.analysis_mode','bad') WHERE key=?",
                       (caching.generate_cache_key(path, original),))
    else:
        monkeypatch.setattr(native_track_beats, "needs_refiner_repair", lambda _: True)
    assert analysis.analyze_track(path, cache_policy="only") is None
    analyze.assert_not_called()
    assert analysis.analyze_track(path) is None
    analyze.assert_called_once()
    assert analyze.call_args.kwargs["rekordbox_data"] is rb.get_track_data(path)


def test_unseen_track_and_fresh_use_current_record(old_grid):
    path, rb, grid, analyze, original = old_grid
    grid[1]["time"] = .507
    current = rb.get_track_signature(path) + "|neural:" + PRODUCER
    assert current != original
    assert analysis.analyze_track(path, cache_policy="fresh") is None
    assert analyze.call_args.kwargs["rekordbox_signature"] == current
    new = Path(path).with_name("new.wav")
    from tests.test_cache_reuse_after_rewrite import _write_wave
    _write_wave(new, 7000)
    assert analysis.analyze_track(str(new)) is None
    assert analyze.call_count == 2
    assert analyze.call_args.kwargs["rekordbox_data"] is rb.get_track_data(str(new))


@pytest.mark.parametrize("confirmed", [False, True])
def test_preview_and_analysis_agree_across_versions(versions, confirmed):
    for title, bpm in (("A", 128.), ("B", 134.)):
        track = versions.tracks[title]
        track.bpm = bpm
        assert caching.cache_track(caching.generate_cache_key(versions.path, track.rekordbox_signature), track)
    if confirmed:
        _confirm(versions, "A", "reuse")
    expected = 128. if confirmed else 134.
    for versions.title in ("A", "B", "A"):
        assert [t.bpm for t in caching.cached_folder_tracks(str(Path(versions.path).parent))] == [expected]
        for policy in ("only", "reuse"):
            assert versions.read(policy).bpm == expected


@pytest.mark.parametrize("old_grid", ["external"], indirect=True)
@pytest.mark.parametrize("state", ["renamed", "removed", "locked"])
def test_preview_keeps_bound_external_name_after_rb_change(old_grid, monkeypatch, state):
    path, rb, _, analyze, original = old_grid
    record = rb.get_track_data(path)
    record.title = "RB neu"
    if state != "renamed":
        rb.get_track_data = lambda _: None
        rb.get_track_signature = lambda _: ""
        rb.is_available = lambda: state != "locked"
    monkeypatch.setattr(rekordbox_importer, "get_rekordbox_importer", lambda: rb)
    monkeypatch.setattr("hpg_core.mix_analyser_metadata.read_collection_metadata",
                        track_metadata.read_collection_metadata)
    expected = "RB neu" if state == "renamed" else "B"
    forbidden = Mock(side_effect=AssertionError("Vorschau öffnet Rekordbox"))
    monkeypatch.setattr(rekordbox_importer, "get_rekordbox_importer", forbidden)
    assert [(t.filePath, t.title) for t in caching.cached_folder_tracks(str(Path(path).parent))] == [(path, "B")]
    forbidden.assert_not_called()
    for policy in ("only", "reuse"):
        hit = analysis.analyze_track(path, cache_policy=policy)
        assert hit.rekordbox_signature == original
        assert hit.title == expected
    analyze.assert_not_called()


@pytest.mark.parametrize("old_grid", ["external"], indirect=True)
@pytest.mark.parametrize("metadata", [{"title": "Neuer Name"}, {}], ids=["rename", "delete"])
def test_external_names_are_display_only(old_grid, metadata, monkeypatch):
    path, rb, _, analyze, original = old_grid
    monkeypatch.setattr(rekordbox_importer, "get_rekordbox_importer", lambda: rb)
    for owner in (analysis, track_metadata, "hpg_core.mix_analyser_metadata"):
        if isinstance(owner, str):
            monkeypatch.setattr(owner + ".read_collection_metadata", lambda _: metadata.copy())
        else:
            monkeypatch.setattr(owner, "read_collection_metadata", lambda _: metadata.copy())
    before = Path(caching.CACHE_FILE).read_bytes()
    expected = track_metadata.extract_metadata(path)[1]
    assert expected != "B"
    for policy in ("only", "reuse"):
        hit = analysis.analyze_track(path, cache_policy=policy)
        assert hit.title == expected and hit.rekordbox_signature == original
    assert [t.title for t in caching.cached_folder_tracks(str(Path(path).parent))] == [expected]
    assert Path(caching.CACHE_FILE).read_bytes() == before
    analyze.assert_not_called()
