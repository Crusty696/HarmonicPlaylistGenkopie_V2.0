"""Qt muss Vorschau, Bewertung und Titelrotation auf dasselbe Profil lenken."""
import json
from pathlib import Path

import pytest
import main


@pytest.mark.parametrize("launcher", ["python", "pythonw", "HarmonicPlaylistGenerator"])
def test_qt_history_paths_after_startup(qapp, tmp_path, monkeypatch, launcher):
    old_name = qapp.applicationName()
    old_profile = qapp.property("hpgHistoryDirectory")
    monkeypatch.setattr(main.QStandardPaths, "writableLocation",
                        lambda loc: str(tmp_path / qapp.applicationName()))
    try:
        qapp.setApplicationName(launcher)
        source = tmp_path / launcher
        source.mkdir()
        (source / "playlist_last_songs.json").write_text(
            json.dumps({"version": 1, "songs": ["test"]}), encoding="utf-8")
        isolated = tmp_path / "isolated" / "history.json"
        monkeypatch.setenv("HPG_PLAYLIST_HISTORY_FILE", str(isolated))
        main._prepare_user_history(qapp)
        assert main.default_transition_ratings_path().parent == isolated.parent
        assert not (tmp_path / "HPG").exists()
        monkeypatch.delenv("HPG_PLAYLIST_HISTORY_FILE")
        qapp.setApplicationName(launcher)
        main._prepare_user_history(qapp)
        shared = tmp_path / "HPG"
        assert main.default_transition_ratings_path() == shared / "transition_ratings.json"
        assert main.MainWindow._playlist_history_file(None) == shared / "playlist_export_history.json"
        assert (shared / "playlist_last_songs.json").is_file()
    finally:
        qapp.setApplicationName(old_name)
        qapp.setProperty("hpgHistoryDirectory", old_profile)


def test_project_tree_is_detected(tmp_path, monkeypatch):
    project = tmp_path / "HPG"
    tests = project / "tests"
    tests.mkdir(parents=True)
    (project / "hpg_core").mkdir()
    (project / "main.py").touch()
    (project / "hpg_core" / "caching.py").touch()
    monkeypatch.setattr(main, "__file__", str(project / "main.py"))
    for path in (tmp_path, project, tests):
        assert main.LibraryPanel._is_hpg_folder(path)
    assert not main.LibraryPanel._is_hpg_folder(tmp_path / "music")


def test_selected_genre_survives_empty_cache_on_folder_change(qtbot):
    from hpg_core.ui.track_filter_row import TrackFilterRow
    from tests.test_track_filter import LIBRARY
    row = TrackFilterRow()
    qtbot.addWidget(row)
    row.set_tracks(LIBRARY)
    row._buttons["Techno"].setChecked(True)
    row.set_loading()
    row.set_tracks([])
    assert row.settings()["genre_filter"] == ["Techno"]
