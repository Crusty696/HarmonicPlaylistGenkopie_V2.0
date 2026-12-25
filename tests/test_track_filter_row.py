"""Filterzeile und ihre Wirkung auf die Einstellungen."""
import json
import sqlite3
from types import SimpleNamespace

import pytest

from hpg_core import caching
from hpg_core.models import Track
from hpg_core.track_filter import OTHER, filter_tracks
from hpg_core.ui.track_filter_row import TrackFilterRow, parse_bpm_values
from tests.test_track_filter import LIBRARY


@pytest.fixture
def hints(monkeypatch):
    """Meldungsfenster mitschreiben statt auf einen Klick zu warten."""
    import main
    shown = []
    monkeypatch.setattr(main.QMessageBox, "information", lambda _parent, *texts: shown.append(texts))
    return shown


def test_empty_row_restricts_nothing(qtbot):
    row = TrackFilterRow()
    qtbot.addWidget(row)
    row.set_tracks(LIBRARY)
    settings = row.settings()
    assert settings == {"genre_filter": [], "bpm_values": "", "bpm_range": None}
    assert filter_tracks(LIBRARY, genres=settings["genre_filter"]) == LIBRARY


def test_selection_survives_new_tracks_and_is_reported(qtbot):
    row = TrackFilterRow()
    qtbot.addWidget(row)
    row.set_tracks(LIBRARY)
    row._buttons["Techno"].setChecked(True)
    row._buttons[OTHER].setChecked(True)
    row.bpm_from.setValue(138)
    row.set_tracks(LIBRARY)
    assert row.settings()["genre_filter"] == ["Techno", OTHER]
    assert row.settings()["bpm_range"] == (138, 999)


def test_collapsed_row_names_active_filters(qtbot):
    row = TrackFilterRow()
    qtbot.addWidget(row)
    row.set_tracks(LIBRARY)
    assert row.toggle.text() == "Filter ▾"
    row._buttons["Techno"].setChecked(True)
    row.bpm_from.setValue(138)
    assert row.toggle.text() == "Filter: Techno + BPM ▾"
    row.toggle.setChecked(True)
    assert not row.isHidden() and row.toggle.text().endswith("▴")


def test_bpm_values_parsing():
    assert parse_bpm_values("140, 142.5 150") == [140.0, 142.5, 150.0]
    assert parse_bpm_values("  ") == []
    with pytest.raises(ValueError):
        parse_bpm_values("schnell")


def test_genres_come_from_the_cache_of_the_chosen_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "cache.db"))
    inside = tmp_path / "musik" / "a.wav"
    outside = tmp_path / "andere" / "b.wav"
    for path in (inside, outside):
        path.parent.mkdir()
        path.write_bytes(b"x")
    _write_cache(tmp_path / "cache.db", [_row(caching.generate_cache_key(str(inside)), inside), _row(caching.generate_cache_key(str(outside)), outside),
                                         ("meta", "kein json", caching.CACHE_VERSION)])
    found = caching.cached_folder_tracks(str(tmp_path / "musik"))
    assert [track.filePath for track in found] == [str(inside)]


def _row(key, path, bpm=132.0, genre="Techno", version=None):
    data = {"filePath": str(path), "detected_genre": genre, "genre": "", "bpm": bpm}
    return key, json.dumps(data), caching.CACHE_VERSION if version is None else version


def _write_cache(database, rows):
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE cache (key TEXT PRIMARY KEY, data TEXT, version INTEGER, filepath TEXT)")
        connection.execute("INSERT INTO cache VALUES ('version','metadata',?,'system')",
                           (caching.CACHE_VERSION,))
        connection.executemany("INSERT INTO cache (key,data,version) VALUES (?,?,?)", rows)
    connection.close()


def test_genre_preview_includes_only_explicit_external_files(tmp_path, monkeypatch):
    folder = tmp_path / "music"
    folder.mkdir()
    listed, other = tmp_path / "extra.wav", tmp_path / "other.wav"
    for path in (listed, other):
        path.touch()
    (folder / "hpg-zusatztracks.txt").write_text(
        f"# Zusatz\n{listed}\n{listed}\n", encoding="utf-8-sig")
    database = tmp_path / "cache.db"
    monkeypatch.setattr(caching, "CACHE_FILE", str(database))
    _write_cache(database, [_row(caching.generate_cache_key(str(listed)), listed), _row(caching.generate_cache_key(str(other)), other)])
    assert [t.filePath for t in caching.cached_folder_tracks(str(folder))] == [str(listed)]


def test_deleted_files_are_not_listed(tmp_path, monkeypatch):
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "cache.db"))
    kept, gone = tmp_path / "a.wav", tmp_path / "b.wav"
    for path in (kept, gone):
        path.write_bytes(b"x")
    _write_cache(tmp_path / "cache.db", [_row(caching.generate_cache_key(str(kept)), kept), _row(caching.generate_cache_key(str(gone)), gone)])
    gone.unlink()
    found = caching.cached_folder_tracks(str(tmp_path))
    assert [track.filePath for track in found] == [str(kept)]


@pytest.mark.parametrize("current_first", [True, False])
def test_duplicate_rows_prefer_current_valid_metadata(tmp_path, monkeypatch, current_first):
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "cache.db"))
    song = tmp_path / "a.wav"
    song.write_bytes(b"x")
    current = _row(caching.generate_cache_key(str(song)), song, bpm=140.0)
    others = [_row("alt", song, bpm=100.0),
              _row("kaputt", song, bpm="schnell"),
              _row("old-version", song, bpm=101.0, version=caching.CACHE_VERSION - 1)]
    rows = [current, *others] if current_first else [*others, current]
    _write_cache(tmp_path / "cache.db", rows)
    found = caching.cached_folder_tracks(str(tmp_path))
    assert [track.bpm for track in found] == [140.0]


def test_duplicate_stale_rows_are_not_reported_as_current(tmp_path, monkeypatch):
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "cache.db"))
    song = tmp_path / "a.wav"
    song.write_bytes(b"x")
    _write_cache(tmp_path / "cache.db", [_row("z", song, bpm=100.0), _row("a", song, bpm=101.0)])
    assert caching.cached_folder_tracks(str(tmp_path)) == []


def test_row_reports_mixed_directions_until_one_is_chosen(qtbot):
    row = TrackFilterRow()
    qtbot.addWidget(row)
    row.set_tracks(LIBRARY[:3])
    assert row.mixed_worlds() == ["Techno", "Psytrance"]
    row._buttons["Techno"].setChecked(True)
    assert row.mixed_worlds() == []
    row._buttons["Psytrance"].setChecked(True)
    assert row.mixed_worlds() == ["Techno", "Psytrance"]


def test_row_ignores_tracks_without_tempo_like_the_final_check(qtbot):
    row = TrackFilterRow()
    qtbot.addWidget(row)
    row.set_tracks([LIBRARY[0], SimpleNamespace(fileName="x", genre="", detected_genre="", bpm=0.)])
    assert row.mixed_worlds() == []


@pytest.mark.parametrize("unattended", [False, True])
def test_reordering_an_old_mixed_set_names_the_directions(qtbot, monkeypatch, tmp_path, hints, unattended):
    from tests.test_gui_einbau import _window

    window = _window(qtbot, monkeypatch, tmp_path)
    tracks = [Track(str(tmp_path / f"{genre}.wav"), genre, bpm=130., genre=genre)
              for genre in ("Techno", "Psytrance")]
    window.analyzed_raw_tracks = window.playlist = tracks
    window._run_settings = {
        "strategy": "Harmonic Flow", "bpm_tolerance": 2., "advanced_params": {},
        "scoring_context": {}, "preserve_playlist_membership": True}
    window._exit_when_done = unattended
    monkeypatch.setattr(window, "_close_and_exit", lambda: None)
    window.on_ai_worker_finished(ai_completed=False)
    status = window.status_bar.status_label.text()
    assert "Techno und Psytrance" in status
    # Ohne Zuschauer darf kein Fenster das Beenden aufhalten.
    assert hints == ([] if unattended else [("Richtung wählen", status)])
    assert window.playlist_worker is None


@pytest.mark.parametrize("restrict", ["", "genre", "bpm"])
def test_start_asks_for_a_direction_before_the_long_analysis(qtbot, monkeypatch, tmp_path, hints, restrict):
    import main
    from tests.test_gui_einbau import _window

    window = _window(qtbot, monkeypatch, tmp_path)
    window.library_panel.current_folder = str(tmp_path)
    row = window.library_panel.track_filter
    row.set_tracks(LIBRARY[:3])
    if restrict == "genre":
        row._buttons["Techno"].setChecked(True)
    elif restrict == "bpm":
        row.bpm_to.setValue(131)

    class Started(Exception):
        pass

    def started(*_args, **_kwargs):
        raise Started

    monkeypatch.setattr(main, "resolve_run_scoring_context", lambda *_: {})
    monkeypatch.setattr(main.candidate_choices, "snapshot", dict)
    monkeypatch.setattr(main, "AnalysisWorker", started)
    if restrict:
        with pytest.raises(Started):
            window.start_analysis()
        assert hints == []
    else:
        assert window.start_analysis() is False
        status = window.status_bar.status_label.text()
        assert "Techno und Psytrance" in status
        assert hints == [("Richtung wählen", status)]


def test_folder_change_answers_at_once_and_drops_stale_reply(qtbot, monkeypatch, tmp_path):
    import threading

    import main

    release = {name: threading.Event() for name in ("a", "b")}
    done = {name: threading.Event() for name in ("a", "b")}

    def slow_read(folder):
        name = folder[-1]
        release[name].wait(10)
        done[name].set()
        genre = {"a": "Techno", "b": "Psytrance"}[name]
        return [track for track in LIBRARY if track.detected_genre == genre]

    monkeypatch.setattr(main, "cached_folder_tracks", slow_read)
    panel = main.LibraryPanel()
    qtbot.addWidget(panel)
    for name in release:
        (tmp_path / name).mkdir()
    try:
        panel.set_folder_path(str(tmp_path / "a"))
        panel.set_folder_path(str(tmp_path / "b"))
        assert not done["a"].is_set() and not done["b"].is_set()
        assert panel.start_button.isEnabled()
        release["a"].set()
        assert done["a"].wait(5)
        qtbot.wait(150)
        assert list(panel.track_filter._buttons) == []
        release["b"].set()
        qtbot.waitUntil(lambda: list(panel.track_filter._buttons) == ["Psytrance"])
    finally:
        for event in release.values():
            event.set()


def test_same_folder_refresh_after_last_files_removed(qtbot, monkeypatch, tmp_path):
    import main

    folder = tmp_path / "music"
    folder.mkdir()
    songs = [folder / "one.wav", folder / "two.wav"]
    for song in songs:
        song.touch()
    database = tmp_path / "cache.db"
    monkeypatch.setattr(caching, "CACHE_FILE", str(database))
    _write_cache(database, [_row(caching.generate_cache_key(str(path)), path) for path in songs])
    panel = main.LibraryPanel()
    qtbot.addWidget(panel)
    panel.set_folder_path(str(folder))
    qtbot.waitUntil(lambda: panel._genre_want is None)
    assert list(panel.track_filter._buttons) == ["Techno"]
    for song in songs:
        song.unlink()
    panel.set_folder_path(str(folder))
    qtbot.waitUntil(lambda: panel._genre_want is None)
    assert not panel.track_filter._buttons


def test_read_error_preserves_only_same_folder_genres(qtbot, monkeypatch, tmp_path):
    import main

    replies = iter([LIBRARY, None, None])
    monkeypatch.setattr(main, "cached_folder_tracks", lambda _: next(replies))
    panel = main.LibraryPanel()
    qtbot.addWidget(panel)
    other = tmp_path / "other"
    other.mkdir()
    for folder in (tmp_path, tmp_path):
        panel.set_folder_path(str(folder))
        qtbot.waitUntil(lambda: panel._genre_want is None)
        assert "Techno" in panel.track_filter._buttons
    panel.set_folder_path(str(other))
    qtbot.waitUntil(lambda: panel._genre_want is None)
    assert not panel.track_filter._buttons
    assert "wird gelesen" not in panel.track_filter.genre_label.text()


def test_locked_cache_is_read_only_and_gives_up(tmp_path, monkeypatch):
    database = tmp_path / "cache.db"
    monkeypatch.setattr(caching, "CACHE_FILE", str(database))
    _write_cache(database, [])
    assert caching.cached_folder_tracks(str(tmp_path)) == []
    holder = sqlite3.connect(database)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        assert caching.cached_folder_tracks(str(tmp_path)) is None
    finally:
        holder.close()


def test_generation_receives_only_the_selected_tracks(qtbot, monkeypatch, tmp_path, hints):
    import main
    from hpg_core.models import Track
    from tests.test_gui_einbau import _window

    window = _window(qtbot, monkeypatch, tmp_path)
    tracks = [Track(filePath=str(tmp_path / f"{i}.wav"), fileName=f"{i}.wav",
                    detected_genre=genre, bpm=bpm)
              for i, (genre, bpm) in enumerate(
                  [("Techno", 132.0), ("Techno", 140.0), ("Psytrance", 145.0), ("Psytrance", 146.0)])]
    seen = []

    class Stop(Exception):
        pass

    def capture(given, **_kwargs):
        seen.append(list(given))
        raise Stop

    monkeypatch.setattr(main, "PlaylistGenerationWorker", capture)
    window.analyzed_raw_tracks = tracks
    base = {"strategy": "Harmonic Flow", "bpm_tolerance": 3.0, "advanced_params": {},
            "scoring_context": {}, "playlist_length": 0}
    for genres, values, expected in ((["Techno"], [], [132.0, 140.0]),
                                     ([], [145.0], [145.0])):
        window._run_settings = {**base, "genre_filter": genres, "bpm_values": values}
        with pytest.raises(Stop):
            window.on_ai_worker_finished(ai_completed=False)
        assert [track.bpm for track in seen[-1]] == expected
    window._run_settings = {**base, "genre_filter": [], "bpm_values": []}
    window.on_ai_worker_finished(ai_completed=False)
    assert len(seen) == 2
    assert len(hints) == 1
    assert "Techno und Psytrance" in window.status_bar.status_label.text()


def test_fast_folder_changes_run_one_scan_and_then_only_the_last(qtbot, monkeypatch, tmp_path):
    import threading

    import main

    release = threading.Event()
    calls = []

    def slow_read(folder):
        calls.append(folder[-1])
        release.wait(10)
        return []

    monkeypatch.setattr(main, "cached_folder_tracks", slow_read)
    panel = main.LibraryPanel()
    qtbot.addWidget(panel)
    for name in "abcd":
        (tmp_path / name).mkdir()
    try:
        for name in "abcd":
            panel.set_folder_path(str(tmp_path / name))
        qtbot.wait(150)
        assert calls == ["a"]
    finally:
        release.set()
    qtbot.waitUntil(lambda: panel._genre_want is None)
    assert calls == ["a", "d"]


def test_resort_without_playlist_reads_typed_bpm_values(qtbot, monkeypatch, tmp_path):
    import main
    from hpg_core.models import Track
    from tests.test_gui_einbau import _window

    window = _window(qtbot, monkeypatch, tmp_path)
    window.analyzed_raw_tracks = [
        Track(filePath=str(tmp_path / f"{bpm}.wav"), fileName=f"{bpm}.wav", bpm=float(bpm))
        for bpm in (132, 145)
    ]
    window.playlist = []
    seen = []

    class Stop(Exception):
        pass

    def capture(given, **_kwargs):
        seen.append([track.bpm for track in given])
        raise Stop

    monkeypatch.setattr(main, "PlaylistGenerationWorker", capture)
    window.library_panel.track_filter.bpm_values.setText("145")
    with pytest.raises(Stop):
        window.regenerate_loaded_playlist()
    assert seen == [[145.0]]
