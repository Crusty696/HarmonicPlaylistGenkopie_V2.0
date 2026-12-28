"""H4 – konkurrierende Speicheraufrufe der direkten Vorschau."""
import json
import multiprocessing
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def _open_rating(folder, label, patch, app_folder=None):
    import main
    from hpg_core import hearing_panel

    paths = [folder / f"{label}-{i}.wav" for i in range(2)]
    for path in paths:
        path.write_bytes(b"synthetic")
    tracks = [SimpleNamespace(filePath=str(p), fileName=p.name, bpm=120.) for p in paths]
    transition = SimpleNamespace(from_track=tracks[0], to_track=tracks[1], plan=None)
    spec = main.TransitionClipSpec(str(paths[0]), str(paths[1]), 60., 30., 16.)
    patch.setattr(main.TransitionClipSpec, "from_plan", lambda *_: spec)
    patch.setattr(main.QStandardPaths, "writableLocation", lambda *_: str(app_folder or folder))
    patch.setattr(main.QMessageBox, "warning", lambda *args: pytest.fail(str(args[-1])))
    dialog = Mock()
    patch.setattr(hearing_panel, "HearingRatingDialog", dialog)
    window = SimpleNamespace(_close_pending=False, _hearing_native_active=False,
                             _hearing_worker=None, _hearing_process=None,
                             playlist_panel=SimpleNamespace(scoring_context={}),
                             mix_tips_panel=SimpleNamespace(_ram_preview_cache={}),
                             _update_hearing_buttons=Mock(),
                             _refresh_hearing_notices=Mock())
    main.MainWindow._rate_transition_preview(window, transition, (None, b"test"))
    pair = dialog.call_args.args[0]["groups"][0]["id"]
    save = dialog.call_args.kwargs["save"]
    return lambda note: save("/note", {"pair_id": pair, "note": note})


def _first_writer(folder, pending, release):
    import os

    with pytest.MonkeyPatch.context() as patch:
        save = _open_rating(folder, "a", patch)
        replace = os.replace

        def pause_before_replace(src, dst):
            if dst == folder / "transition_ratings.json":
                pending.set()
                assert release.wait(20)
            return replace(src, dst)

        patch.setattr(os, "replace", pause_before_replace)
        save(4)


def test_two_writers_keep_both_ratings(tmp_path, monkeypatch):
    from hpg_core import caching

    save = _open_rating(tmp_path, "b", monkeypatch)
    ctx = multiprocessing.get_context("spawn")
    pending, release = ctx.Event(), ctx.Event()
    writer = ctx.Process(target=_first_writer, args=(tmp_path, pending, release))
    lock = caching._lock_file

    def observe_contention(handle):
        try:
            return lock(handle)
        except OSError:
            release.set()
            raise

    monkeypatch.setattr(caching, "_lock_file", observe_contention)
    writer.start()
    try:
        assert pending.wait(30)
        save(5)
    finally:
        # Ohne Sperre hat B bereits ersetzt, bevor A seine alte Kopie schreibt.
        release.set()
        writer.join(30)
    assert writer.exitcode == 0
    ratings = json.loads((tmp_path / "transition_ratings.json").read_bytes())["ratings"]
    assert sorted(r["note"] for r in ratings.values()) == [4, 5]


def test_timeout_never_writes_unlocked(tmp_path, monkeypatch):
    from hpg_core import caching

    save = _open_rating(tmp_path, "a", monkeypatch)
    path = tmp_path / "transition_ratings.json"
    file_lock = caching.file_lock
    observed = Mock(wraps=file_lock)
    monkeypatch.setattr(caching, "file_lock", observed)
    save(3)
    before = path.read_bytes()
    with file_lock(observed.call_args.args[0]):
        with pytest.raises(TimeoutError):
            save(5)
        assert path.read_bytes() == before
    save(4)
    assert next(iter(json.loads(path.read_bytes())["ratings"].values()))["note"] == 4


def test_first_save_creates_only_ratings_in_app_folder(tmp_path, monkeypatch):
    folder = tmp_path / "new"
    save = _open_rating(tmp_path, "a", monkeypatch, app_folder=folder)
    save(3)
    assert list(folder.iterdir()) == [folder / "transition_ratings.json"]


def test_replace_error_unlocks_and_preserves_json(tmp_path, monkeypatch):
    save = _open_rating(tmp_path, "a", monkeypatch)
    path = tmp_path / "transition_ratings.json"
    save(2)
    before = path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr("os.replace", Mock(side_effect=PermissionError("replace")))
        with pytest.raises(PermissionError, match="replace"):
            save(5)
    assert path.read_bytes() == before
    assert not list(tmp_path.glob(".transition_ratings_*"))
    save(3)
    assert next(iter(json.loads(path.read_bytes())["ratings"].values()))["note"] == 3
