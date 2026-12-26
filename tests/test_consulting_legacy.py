"""Alte v184-Rohcue-Signaturen über die isolierten SQLite-Lesewege prüfen."""
import hashlib
import json

import pytest

from hpg_core import analysis, caching
from hpg_core.mix_candidates import normalize_cues
from hpg_core.rekordbox_importer import RekordboxImporter
from tests.test_cache_reuse_after_rewrite import PRODUCER, in_rekordbox, titel  # noqa: F401


def legacy_digest(record, grid, phrases):
    # Exakte frühere Formel, unabhängig von den heutigen Signaturhelfern.
    payload = dict(record.__dict__)
    payload["beatgrid"] = grid
    payload["phrases"] = phrases
    serialized = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


@pytest.fixture
def legacy_cache(in_rekordbox, monkeypatch):
    state = in_rekordbox
    path = str(state.path)
    record = state.record
    record.duration = 4.0
    record.cue_points = [
        dict(position=3.5, name="MIX OUT", type=0, hot_cue_number=None, color=2),
        dict(position=1.0, name="CUE(AUTO)", type=1, hot_cue_number=1, color=4),
        dict(position=1.25, name="", type=0, hot_cue_number=None, color=5),
    ]
    rb = object.__new__(RekordboxImporter)
    rb.is_available = lambda: True
    rb.get_track_data = lambda _: record
    monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: rb)

    def seed(grid_status="ok", phrase_status="ok", content_id="42"):
        record.content_id = content_id
        grid = ([dict(time=i * 0.5, beat=i % 4 + 1) for i in range(9)]
                if grid_status == "ok" else [])
        phrases = state.phrases if phrase_status == "ok" else []

        def get_grid(_):
            if content_id:
                rb._store_read_status(record, "beatgrid", None, grid_status)
            return grid

        def get_phrases(_, duration=None):
            if content_id:
                rb._store_read_status(record, "phrases", record.duration, phrase_status)
            return phrases

        rb.get_beatgrid = get_grid
        rb.get_phrases = get_phrases
        old = legacy_digest(record, grid, phrases)
        assert old != rb.get_track_signature(path)
        if content_id:
            assert rb.get_track_read_status(path) == dict(beatgrid=grid_status, phrases=phrase_status)
        template = caching.generate_cache_key(path, state.signature + "|neural:" + PRODUCER)
        track = caching.get_cached_track(template, file_path=path)
        track.cue_points = normalize_cues(record.cue_points, duration=record.duration)
        track.phrases = phrases
        if not phrases:
            track.phrase_grid = []
        track.rekordbox_signature = old + "|neural:" + PRODUCER
        key = caching.generate_cache_key(path, track.rekordbox_signature)
        assert caching.cache_track(key, track)
        return grid, track

    return seed


@pytest.mark.parametrize("policy", ["only", "reuse"])
@pytest.mark.parametrize("grid_status,phrase_status,content_id,accepted", [
    ("ok", "ok", "42", True),
    ("ok", "missing", "42", True),
    ("missing", "missing", "42", True),
    ("unverified", "missing", "42", False),
    ("error", "missing", "42", False),
    ("ok", "unverified", "42", False),
    ("ok", "error", "42", False),
    ("unverified", "unverified", None, True),
])
def test_legacy_raw_cues_and_read_status(
    legacy_cache, in_rekordbox, policy, grid_status, phrase_status, content_id, accepted
):
    _, saved = legacy_cache(grid_status, phrase_status, content_id)
    result = analysis.analyze_track(saved.filePath, cache_policy=policy)
    if accepted:
        assert result is not None and result.cue_points == saved.cue_points
        assert not in_rekordbox.analyses
    else:
        assert result is None
    if policy == "only":
        assert not in_rekordbox.analyses


@pytest.mark.parametrize("policy", ["only", "reuse"])
def test_legacy_inner_tick_change_blocks_old_analysis(legacy_cache, in_rekordbox, policy):
    grid, saved = legacy_cache()
    grid[1]["time"] = 0.507
    assert analysis.analyze_track(saved.filePath, cache_policy=policy) is None
    if policy == "only":
        assert not in_rekordbox.analyses
    else:
        # Auch nach dem Ersatzversuch darf kein falscher direkter Treffer vorliegen.
        assert analysis.analyze_track(saved.filePath, cache_policy="only") is None


@pytest.mark.parametrize("titel", [None], indirect=True)
@pytest.mark.parametrize("policy", ["only", "reuse"])
def test_legacy_unchanged_file_without_rekordbox_bpm(titel, monkeypatch, policy):
    # Die Basisfixture erzeugt ohne RB-Tempo einen Vollanalyse-Track mit
    # gemessenen BPM. in_rekordbox würde dessen BPM durch None ersetzen.
    path, record = str(titel.path), titel.record
    assert record.bpm is None
    record.content_id, record.duration = "42", 4.0
    record.cue_points = [dict(position=1.0, name="CUE(AUTO)", type=0,
                              hot_cue_number=None, color=3)]
    rb = object.__new__(RekordboxImporter)
    rb.is_available = lambda: True
    rb.get_track_data = lambda _: record

    def grid(_):
        rb._store_read_status(record, "beatgrid", None, "missing")
        return []

    def phrases(_, duration=None):
        rb._store_read_status(record, "phrases", record.duration, "missing")
        return []

    rb.get_beatgrid, rb.get_phrases = grid, phrases
    monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: rb)
    monkeypatch.delenv("HPG_DISABLE_REKORDBOX", raising=False)
    fresh = []
    monkeypatch.setattr(analysis, "_analyze_audio_path", lambda **kw: fresh.append("audio"))
    monkeypatch.setattr(analysis, "_analyze_rekordbox_path", lambda **kw: fresh.append("rb"))
    suffix = "|neural:" + PRODUCER
    template = caching.generate_cache_key(path, "r" * 64 + suffix)
    saved = caching.get_cached_track(template, file_path=path)
    assert (saved.analysis_mode, saved.bpm) == ("librosa_full_or_tail", 127.5)
    saved.cue_points = normalize_cues(record.cue_points, duration=saved.duration)
    old = legacy_digest(record, [], [])
    current = rb.get_track_signature(path)
    assert current != old and old in rb.compatible_signatures(path, record, current, allow_rating=False)
    saved.rekordbox_signature = old + suffix
    key = caching.generate_cache_key(path, saved.rekordbox_signature)
    assert caching.cache_track(key, saved)
    assert caching.get_cached_track(caching.generate_cache_key(path, current + suffix), file_path=path) is None

    result = analysis.analyze_track(path, cache_policy=policy)
    assert caching.generate_cache_key(path, legacy_digest(record, [], []) + suffix) == key
    assert record.bpm is None and rb.get_track_signature(path) == current
    assert not fresh, fresh
    assert result is not None and result.analysis_origin == "cache"
    assert (result.analysis_mode, result.bpm) == ("librosa_full_or_tail", 127.5)
    assert result.cue_points == saved.cue_points
