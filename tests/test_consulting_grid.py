"""Altanalyse ohne unabhängigen Rasterbeleg, echter SQLite-Leseweg."""
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest

from hpg_core import analysis, caching, track_metadata
from hpg_core.ai_models import cue_service
from hpg_core.mix_candidates import normalize_cues
from hpg_core.models import Track
from hpg_core.rekordbox_importer import RekordboxImporter, RekordboxTrackData
from tests.test_cache_reuse_after_rewrite import GRID, PRODUCER, _write_wave


def _rows():
    uri = Path(caching.CACHE_FILE).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return dict(db.execute("SELECT key, data FROM cache WHERE key != 'version'"))


@pytest.fixture
def old_grid(tmp_path, monkeypatch, request):
    variant = getattr(request, "param", None)
    external = {"title": "B"} if variant == "external" else {}
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "isolated.db"))
    monkeypatch.setattr(caching, "LOCK_FILE", str(tmp_path / "isolated.lock"))
    monkeypatch.setattr(analysis, "read_collection_metadata", lambda _: external.copy())
    monkeypatch.setattr(track_metadata, "read_collection_metadata", lambda _: external.copy())
    monkeypatch.setattr(cue_service, "core_fingerprint", lambda: PRODUCER)
    monkeypatch.delenv("HPG_DISABLE_REKORDBOX", raising=False)
    caching.init_cache()
    source = tmp_path / "synthetic.wav"
    _write_wave(source, 9000)
    path = str(source)
    record = RekordboxTrackData(bpm=120., camelot_code="8A", duration=4.,
                                genre="Techno", artist="A", title="B", cue_points=[])
    if variant == "rating":
        record.rating = 3
    elif variant == "color":
        record.cue_points = [{"name": "Drop", "position": 1., "color": 1}]
    elif variant == "external":
        record.title = None
    grid = [dict(time=i * .5, beat=i % 4 + 1) for i in range(9)]
    # PSSI bezieht sich nur auf die Ticks 1, 5 und 9. Tick 2 ist kein Phrasenrand.
    rb = object.__new__(RekordboxImporter)
    rb.is_available = lambda: True
    rb.get_track_data = lambda _: record
    rb.get_beatgrid = lambda _: [dict(point) for point in grid]
    rb.get_phrases = lambda _, duration=None: [dict(item) for item in GRID]
    monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: rb)
    analyze = Mock(return_value=None)
    monkeypatch.setattr(analysis, "_analyze_rekordbox_path", analyze)
    monkeypatch.setattr(analysis, "_analyze_audio_path", Mock(side_effect=AssertionError("Audiofallback")))
    _, suffix = analysis.external_provenance(path, external, record)
    signature = rb.get_track_signature(path) + suffix + "|neural:" + PRODUCER
    old = Track(path, source.name, artist="A", title="B", genre="Techno", bpm=120.,
                duration=4., camelotCode="8A", analysis_mode="rekordbox_fast_tail",
                beatgrid_source="rekordbox", beatgrid_status="verified",
                beatgrid_windows_checked=3, beatgrid_max_phase_error_ms=1.,
                downbeat_confidence=1., bar_position_status="reference_candidate",
                phrases=rb.get_phrases(path), phrase_grid=[0., 2., 4.],
                cue_points=normalize_cues(record.cue_points, duration=4.),
                rekordbox_signature=signature)
    key = caching.generate_cache_key(path, signature)
    assert caching.cache_track(key, old)
    assert list(_rows()) == [key]
    assert analysis.analyze_track(path, cache_policy="only").rekordbox_signature == signature
    analyze.assert_not_called()
    return path, rb, grid, analyze, signature


def test_inner_tick_must_not_relabel_old_analysis(old_grid):
    path, rb, grid, analyze, original = old_grid
    before = _rows()
    grid[1]["time"] = .507
    changed = rb.get_track_signature(path) + "|neural:" + PRODUCER
    assert original != changed
    assert analysis.analyze_track(path, cache_policy="only") is None
    assert _rows() == before
    analyze.assert_not_called()

    # Die kontrollierte Neuanalyse liefert nichts. Es darf kein Folgetreffer entstehen.
    reused = analysis.analyze_track(path, cache_policy="reuse")
    next_hit = analysis.analyze_track(path, cache_policy="only")
    after = _rows()
    grid[1]["time"] = .500
    assert analysis.analyze_track(path, cache_policy="only").rekordbox_signature == original
    assert (analyze.call_count, reused is None, next_hit is None, len(after), after == before) == (
        1, True, True, 1, True)
    assert analyze.call_args.kwargs["rekordbox_signature"] == changed


def test_identical_grid_reads_old_analysis_without_rewriting(old_grid):
    path, rb, grid, analyze, original = old_grid
    before = _rows()
    grid[:] = [dict(point) for point in grid]
    assert rb.get_track_signature(path) + "|neural:" + PRODUCER == original
    for policy in ("reuse", "only"):
        track = analysis.analyze_track(path, cache_policy=policy)
        assert track.analysis_origin == "cache" and track.rekordbox_signature == original
    analyze.assert_not_called()
    assert _rows() == before


@pytest.mark.parametrize("old_grid", ["rating"], indirect=True)
@pytest.mark.parametrize("move_tick", [False, True])
def test_rating_change_with_or_without_inner_tick(old_grid, move_tick):
    path, rb, grid, analyze, original = old_grid
    before = _rows()
    record = rb.get_track_data(path)
    assert record.rating == 3
    record.rating = 5
    rating_only = rb.get_track_signature(path) + "|neural:" + PRODUCER
    assert rating_only != original
    if move_tick:
        grid[1]["time"] = .507
    current = rb.get_track_signature(path) + "|neural:" + PRODUCER
    assert (current != rating_only) == move_tick
    assert analysis.analyze_track(path, cache_policy="only") is None
    assert _rows() == before
    analyze.assert_not_called()
    reused = analysis.analyze_track(path, cache_policy="reuse")
    following = analysis.analyze_track(path, cache_policy="only")
    if move_tick:
        assert (reused is None, following is None, analyze.call_count, _rows() == before) == (
            True, True, 1, True)
    else:
        analyze.assert_not_called()
        for hit in (reused, following):
            assert hit.analysis_origin == "cache" and hit.rekordbox_signature == current
        assert before.items() <= _rows().items()


@pytest.mark.parametrize("old_grid", ["color"], indirect=True)
def test_named_cue_color_only_keeps_same_row(old_grid):
    path, rb, _, analyze, original = old_grid
    before = _rows()
    cues = rb.get_track_data(path).cue_points
    expected = normalize_cues(cues, duration=4.)
    assert expected and cues[0]["color"] == 1
    cues[0]["color"] = 7
    assert rb.get_track_signature(path) + "|neural:" + PRODUCER == original
    for policy in ("only", "reuse"):
        hit = analysis.analyze_track(path, cache_policy=policy)
        assert hit.analysis_origin == "cache" and hit.cue_points == expected
    analyze.assert_not_called()
    assert _rows() == before


def test_fresh_ignores_matching_grid_and_leaves_old_row(old_grid):
    path, _, _, analyze, original = old_grid
    before = _rows()
    assert analysis.analyze_track(path, cache_policy="fresh") is None
    analyze.assert_called_once()
    assert analyze.call_args.kwargs["cache_policy"] == "fresh"
    assert analyze.call_args.kwargs["rekordbox_signature"] == original
    assert _rows() == before
    assert analysis.analyze_track(path, cache_policy="only").rekordbox_signature == original


@pytest.mark.parametrize("old_grid", ["external"], indirect=True)
@pytest.mark.parametrize("move_tick", [False, True])
def test_external_name_signature_does_not_hide_grid_change(old_grid, monkeypatch, move_tick):
    path, rb, grid, analyze, original = old_grid
    before = _rows()
    assert "|mixnames:" in original
    metadata = {"title": "New title"}
    monkeypatch.setattr(analysis, "read_collection_metadata", lambda _: metadata.copy())
    monkeypatch.setattr(track_metadata, "read_collection_metadata", lambda _: metadata.copy())
    if move_tick:
        grid[1]["time"] = .507
    _, suffix = analysis.external_provenance(path, metadata, rb.get_track_data(path))
    assert suffix.startswith("|mixnames:") and suffix not in original
    current = rb.get_track_signature(path) + suffix + "|neural:" + PRODUCER
    assert (current.split("|")[0] != original.split("|")[0]) == move_tick
    assert analysis.analyze_track(path, cache_policy="only") is None
    analyze.assert_not_called()
    assert _rows() == before
    reused = analysis.analyze_track(path, cache_policy="reuse")
    following = analysis.analyze_track(path, cache_policy="only")
    if move_tick:
        assert (reused is None, following is None, analyze.call_count, _rows() == before) == (
            True, True, 1, True)
    else:
        analyze.assert_not_called()
        for hit in (reused, following):
            assert hit.title == metadata["title"] and hit.rekordbox_signature == current
        assert before.items() <= _rows().items()
