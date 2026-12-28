"""Real SQLite archive and follow-up hit after a same-key auto cue change."""
import json
from pathlib import Path
import sqlite3
from contextlib import closing

import pytest

from hpg_core import analysis, caching
from hpg_core.mix_candidates import normalize_cues
from tests.test_cache_reuse_after_rewrite import in_rekordbox, titel  # noqa: F401
from tests.test_consulting_cues import cue_cache  # noqa: F401
from tests.test_consulting_grid import old_grid  # noqa: F401


def test_new_cue_does_not_destroy_previous_measurement(cue_cache, monkeypatch):
    cue = {"name": "CUE(AUTO)", "position": 1.0}
    read, _ = cue_cache([cue], "only")
    original = read()
    key = caching.generate_cache_key(original.filePath, original.rekordbox_signature)
    with closing(sqlite3.connect(caching.CACHE_FILE)) as db:
        before = db.execute("SELECT data FROM cache WHERE key=?", (key,)).fetchone()[0]
    cue["position"] = 1.5

    def measured(**kw):
        assert kw["cache_key"] == key
        original.cue_points = normalize_cues(kw["rekordbox_data"].cue_points, duration=4.)
        assert caching.cache_track(key, original)
        return original

    monkeypatch.setattr(analysis, "_analyze_rekordbox_path", measured)
    assert read("reuse").cue_points[0]["t"] == 1.0
    assert read("only").cue_points[0]["t"] == 1.0
    # Ein expliziter Ersatz desselben Schlüssels archiviert weiterhin die alte Messung.
    measured(cache_key=key, rekordbox_data=analysis.get_rekordbox_importer().get_track_data(original.filePath))
    assert read("only").cue_points[0]["t"] == 1.5
    with closing(sqlite3.connect(caching.CACHE_FILE)) as db:
        assert json.loads(before)["cue_points"][0]["t"] == 1.0
        assert db.execute("SELECT data FROM cache_history WHERE key=?", (key,)).fetchall() == [(before,)]

@pytest.mark.parametrize("changed_tick", [False, True])
def test_followup_display_changes_never_replace_measurement(old_grid, changed_tick):
    path, rb, grid, analyze, initial = old_grid
    record = rb.get_track_data(path)
    record.color = "Orange"
    first = analysis.analyze_track(path)
    assert first and first.rekordbox_signature == initial
    analyze.assert_not_called()
    record.color, record.album = "Blue", "Set 2"
    record.artist, record.title = "New artist", "New title"
    if changed_tick:
        grid[1]["time"] = .507
    before = Path(caching.CACHE_FILE).read_bytes()
    for policy in ("reuse", "only"):
        hit = analysis.analyze_track(path, cache_policy=policy)
        assert (hit.artist, hit.title) == (record.artist, record.title)
        first.artist, first.title = hit.artist, hit.title
        assert caching.track_to_dict(first) == caching.track_to_dict(hit)
        assert Path(caching.CACHE_FILE).read_bytes() == before
    analyze.assert_not_called()
