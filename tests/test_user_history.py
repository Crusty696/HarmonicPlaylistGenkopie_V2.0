"""Migration ausschließlich in künstlichen Profilen."""
from concurrent.futures import ThreadPoolExecutor
import json
import os

import pytest

from hpg_core import user_history as history
from hpg_core.playlist_selection import load_history, load_last_songs, load_transition_rotation


def put(folder, name, data, seconds=1):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(json.dumps(data), encoding="utf-8")
    os.utime(path, (1700000000 + seconds,) * 2)
    return path


def ratings(entries):
    return {"format": "hpg_transition_ratings_v1", "ratings": entries}


def pairs(start, end, count):
    return {"version": 1, "pairs": [["X", str(i), "Y", "B", count] for i in range(start, end)],
            "last_order": [["X", str(start)], ["Y", "B"]]}


def test_all_launchers_no_double_counting(tmp_path):
    a, b, c, d = [tmp_path / app for app in ("python", "pythonw", "HarmonicPlaylistGenerator", "Qt")]
    records = {str(i): {"note": 1 + i % 5, "source": {"title": "Überall", "id": i}}
               for i in range(16)}
    put(a, history._RATINGS, ratings(dict(list(records.items())[:7])))
    put(b, history._RATINGS, ratings(dict(list(records.items())[7:])))
    put(a, history._PAIRS, pairs(0, 200, 4))
    put(b, history._PAIRS, pairs(180, 257, 2), 2)
    put(a, history._SONGS, {"version": 1, "songs": ["alt"]})
    put(b, history._SONGS, {"version": 1, "songs": ["neu"], "before": ["vorher"]}, 2)
    put(c, history._EXPORTS, {"version": 1, "last_exported": {"x": 5, "y": 6}, "last_set": ["y"]})
    put(d, history._EXPORTS, {"version": 1, "last_exported": {"y": 4, "z": 7}, "last_set": ["z"]}, 2)
    original = {p: p.read_bytes() for p in tmp_path.glob("*/*.json")}
    target = history.migrate_history(tmp_path, legacy_dir=d)
    assert target == tmp_path / "HPG"
    assert json.loads((target / history._RATINGS).read_bytes()) == ratings(records)
    counts, order = load_transition_rotation(target / history._PAIRS)
    assert len(counts) == 257
    assert counts[(("X", "180"), ("Y", "B"))] == 4
    assert order == (("X", "180"), ("Y", "B"))
    assert load_last_songs(target / history._SONGS) == ("neu",)
    assert load_last_songs(target / history._SONGS, before=True) == ("vorher",)
    assert load_history(target / history._EXPORTS) == {
        "version": 1, "last_exported": {"x": 5, "y": 6, "z": 7}, "last_set": ["z"]}
    assert original == {p: p.read_bytes() for p in original}


def test_restart_after_interruption_ignores_later_legacy_changes(tmp_path, monkeypatch):
    old = tmp_path / "python"
    put(old, history._SONGS, {"version": 1, "songs": ["A"]})
    put(old, history._RATINGS, ratings({"r": {"note": 5}}))
    write = history._atomic_write

    def fail(path, data):
        if path.name == history._SONGS:
            raise OSError("Unterbrochen")
        write(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(history, "_atomic_write", fail)
        with pytest.raises(OSError, match="Unterbrochen"):
            history.migrate_history(tmp_path)
    put(old, history._SONGS, {"version": 1, "songs": ["B"]}, 3)
    target = history.migrate_history(tmp_path)
    assert load_last_songs(target / history._SONGS) == ("A",)
    put(target, history._SONGS, {"version": 1, "songs": ["C"]})
    put(old, history._RATINGS, {})
    history.migrate_history(tmp_path)
    assert load_last_songs(target / history._SONGS) == ("C",)


def test_parallel_first_start_preserves_existing_target(tmp_path):
    put(tmp_path / "python", history._PAIRS, pairs(0, 3, 2))
    target = tmp_path / "HPG"
    put(target, history._PAIRS, pairs(2, 4, 1), 2)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(history.migrate_history, [tmp_path] * 4)) == [target] * 4
    counts, order = load_transition_rotation(target / history._PAIRS)
    assert len(counts) == 4 and counts[(("X", "2"), ("Y", "B"))] == 2
    assert order[0] == ("X", "2")


@pytest.mark.parametrize("name,invalid", [
    (history._RATINGS, ratings({"r": {"note": 4}})),
    (history._PAIRS, {"version": 1, "pairs": [["bad"]]}),
    (history._SONGS, {"version": 1, "songs": []}),
    (history._EXPORTS, {"version": 2}),
])
def test_invalid_inputs_never_overwrite_target(tmp_path, name, invalid):
    current = put(tmp_path / "HPG", history._RATINGS, ratings({"r": {"note": 5}}))
    before = current.read_bytes()
    put(tmp_path / "python", name, invalid)
    with pytest.raises(ValueError):
        history.migrate_history(tmp_path)
    assert current.read_bytes() == before


def test_no_legacy_files_on_first_start(tmp_path):
    target = history.migrate_history(tmp_path)
    put(tmp_path / "python", history._PAIRS, pairs(0, 2, 3))
    assert history.migrate_history(tmp_path) == target
    assert not (target / history._PAIRS).exists()
