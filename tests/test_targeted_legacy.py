"""Eine Cue-Farbe löst keine Neuanalyse aus. Nur fresh aktualisiert den Altstand."""
import sqlite3
from contextlib import closing
from copy import deepcopy
from pathlib import Path

import pytest

from hpg_core import analysis, caching
from hpg_core.mix_candidates import normalize_cues
from tests.test_cache_reuse_after_rewrite import PRODUCER, in_rekordbox, titel  # noqa: F401
from tests.test_consulting_legacy import legacy_cache, legacy_digest  # noqa: F401


@pytest.mark.parametrize("recolored", [False, True], ids=["unchanged", "color"])
def test_targeted_legacy_refresh(legacy_cache, in_rekordbox, tmp_path, monkeypatch, recolored):
    db = Path(caching.CACHE_FILE).resolve()
    assert db.parent == tmp_path.resolve()
    grid, saved = legacy_cache()
    path, record = saved.filePath, in_rekordbox.record
    importer = analysis.get_rekordbox_importer()
    raw = legacy_digest(record, grid, in_rekordbox.phrases)
    suffix = "|neural:" + PRODUCER
    assert saved.rekordbox_signature == raw + suffix
    canonical = importer.get_track_signature(path) + suffix
    old_key = caching.generate_cache_key(path, saved.rekordbox_signature)
    new_key = caching.generate_cache_key(path, canonical)

    def rows():
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            return dict(conn.execute("SELECT key, data FROM cache WHERE key != 'version'"))

    before = rows()
    assert old_key in before and new_key not in before
    if recolored:
        record.cue_points[1]["color"] = 7
    assert (legacy_digest(record, grid, in_rekordbox.phrases) != raw) == recolored
    assert importer.get_track_signature(path) + suffix == canonical
    assert normalize_cues(record.cue_points, duration=record.duration) == saved.cue_points

    calls = []

    def measure(**kw):
        calls.append(kw["cache_policy"])
        assert kw["file_path"] == path and kw["cache_key"] == new_key
        assert kw["rekordbox_signature"] == canonical
        assert kw["rekordbox_data"].cue_points[1]["color"] == 7
        measured = deepcopy(saved)
        measured.rekordbox_signature = kw["rekordbox_signature"]
        measured.cue_points = normalize_cues(kw["rekordbox_data"].cue_points, duration=measured.duration)
        assert caching.cache_track(kw["cache_key"], measured)
        return measured

    monkeypatch.setattr(analysis, "_analyze_rekordbox_path", measure)

    def read(policy):
        result = analysis.analyze_track(path, cache_policy=policy, refresh_cached_features=False)
        assert not in_rekordbox.analyses  # Auch der separate Audio-Frischpfad bleibt aus.
        return result

    for policy in ("only", "reuse"):
        initial = read(policy)
        assert initial is not None and initial.analysis_origin == "cache"
        assert initial.rekordbox_signature == saved.rekordbox_signature
        assert initial.cue_points == saved.cue_points
        assert not calls and rows() == before

    expected = ["fresh"] if recolored else []
    if recolored:
        first = read("fresh")
        assert first is not None and calls == expected
        assert first.rekordbox_signature == canonical
        after = rows()
        assert set(after) == set(before) | {new_key}
        assert all(after[key] == data for key, data in before.items())

    for policy in ("reuse", "only"):
        hit = read(policy)
        assert hit is not None and hit.analysis_origin == "cache"
        assert hit.cue_points == saved.cue_points
        assert hit.rekordbox_signature == (canonical if recolored else saved.rekordbox_signature)
        assert calls == expected
    assert rows()[old_key] == before[old_key]
