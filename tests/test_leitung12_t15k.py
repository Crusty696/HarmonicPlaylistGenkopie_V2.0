"""Gleicher Ordner, unterschiedliche Reichweite von Bibliothek und Hörtest."""
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import main
from hpg_core import caching, hearing_panel
from hpg_core.config import LIBRARY_EXTRA_LIST_NAME
from hpg_core.models import Track
from tests.test_main_workers import _window
from tests.test_track_filter_row import _row, _write_cache


@pytest.fixture
def library(tmp_path, monkeypatch):
    folder = tmp_path / "Set"
    sub = folder / "Unterordner"
    sub.mkdir(parents=True)
    inside, extra, unrelated = sub / "a.wav", tmp_path / "b.wav", tmp_path / "c.wav"
    rows = []
    for path, genre in [(inside, "Techno"), (extra, "Psytrance"), (unrelated, "Sludge")]:
        path.touch()
        rows.append(_row(caching.generate_cache_key(str(path)), path, genre=genre))
    (folder / LIBRARY_EXTRA_LIST_NAME).write_text(
        f"# doppelt\n{extra}\n{extra}\n", encoding="utf-8-sig")
    database = tmp_path / "synthetic.db"
    monkeypatch.setattr(caching, "CACHE_FILE", str(database))
    _write_cache(database, rows)
    return str(folder), str(inside), str(extra)


def _buttons(panel):
    return [button.text() for button in panel.track_filter._buttons.values()]


@pytest.mark.parametrize("first_hearing", [False, True])
def test_last_scope_wins_while_first_reader_is_blocked(qtbot, monkeypatch, library, first_hearing):
    folder, inside, extra = library
    panel = main.LibraryPanel()
    qtbot.addWidget(panel)
    entered, release = threading.Event(), threading.Event()
    reads, published = [], []
    listed = Mock(wraps=caching.listed_audio_files)
    monkeypatch.setattr(caching, "listed_audio_files", listed)

    def read(path, *, folder_only=False):
        if not entered.is_set():
            entered.set()
            if not release.wait(5):
                return None
        tracks = caching.cached_folder_tracks(path, folder_only=folder_only)
        reads.append((folder_only, {track.filePath for track in tracks}))
        return tracks

    monkeypatch.setattr(main, "cached_folder_tracks", read)
    panel.genres_ready.connect(lambda path: published.append((path, _buttons(panel))))
    try:
        assert panel.set_folder_path(folder, folder_only=first_hearing)
        qtbot.waitUntil(entered.is_set)
        assert panel.set_folder_path(folder, folder_only=not first_hearing)
        assert "wird gelesen" in panel.track_filter.genre_label.text()
        assert not published
    finally:
        release.set()
    qtbot.waitUntil(lambda: panel._genre_want is None)
    scopes = [(False, {inside, extra}), (True, {inside})]
    assert reads == (scopes[::-1] if first_hearing else scopes)
    listed.assert_called_once_with(folder)
    expected = ["Techno  1", "Psytrance  1"] if first_hearing else ["Techno  1"]
    assert published == [(folder, expected)]
    assert panel.track_filter.mixed_worlds() == (["Techno", "Psytrance"] if first_hearing else [])


def test_checked_extra_and_bpm_survive_round_trip_with_correct_counts(qtbot, library):
    folder, _, _ = library
    panel = main.LibraryPanel()
    qtbot.addWidget(panel)
    row = panel.track_filter
    assert panel.set_folder_path(folder)
    qtbot.waitUntil(lambda: panel._genre_want is None)
    row._buttons["Psytrance"].click()
    row.bpm_from.setValue(125)
    row.bpm_values.setText("132")
    for hearing, count in [(True, 0), (False, 1)]:
        assert panel.set_folder_path(folder, folder_only=hearing)
        qtbot.waitUntil(lambda: panel._genre_want is None)
        assert _buttons(panel) == ["Techno  1", f"Psytrance  {count}"]
        assert row.toggle.text() == "Filter: Psytrance + BPM ▾"
        assert row.settings() == {"genre_filter": ["Psytrance"], "bpm_range": (125, 999),
                                  "bpm_values": "132"}


@pytest.mark.parametrize("reselect", [False, True], ids=["direct", "reselect"])
def test_normal_start_after_hearing_checks_both_directions(
        qtbot, monkeypatch, library, reselect):
    folder, inside, _ = library
    window = _window(qtbot, monkeypatch)
    panel = window.library_panel
    assert panel.set_folder_path(folder)
    qtbot.waitUntil(lambda: panel._genre_want is None)
    assert panel.track_filter.mixed_worlds() == ["Techno", "Psytrance"]
    requested = []

    def accept(dialog):
        dialog.folder_edit.setText(folder)
        dialog._accept_config()
        return dialog.result()

    def analyze(files, **kwargs):
        requested.extend(files)
        track = Track(inside, Path(inside).name, bpm=132., duration=120.,
                      analysis_mode="librosa_full_or_tail", detected_genre="Techno")
        track.analysis_origin = "cache"
        return [track]

    prepare = Mock()
    monkeypatch.setattr(window, "_start_hearing_worker", prepare)
    monkeypatch.setattr(hearing_panel.HearingPrepareDialog, "exec", accept)
    monkeypatch.setattr(main.candidate_choices, "snapshot", lambda: {})
    monkeypatch.setattr(main, "resolve_run_scoring_context", lambda *_: {})
    monkeypatch.setattr(main, "apply_resource_limits", lambda tracks: tracks)
    monkeypatch.setattr(main, "ParallelAnalyzer", lambda **kw: SimpleNamespace(analyze_files=analyze))
    monkeypatch.setattr(main.QMessageBox, "warning", Mock())
    info = Mock()
    monkeypatch.setattr(main.QMessageBox, "information", info)
    window._prepare_hearing_set()
    qtbot.waitUntil(lambda: window.worker is None and window._hearing_analysis_pending is None
                    and panel._genre_want is None, timeout=5000)
    prepare.assert_called_once()
    assert requested == [inside]
    assert panel.current_folder == folder
    assert panel.track_filter.selected_genres() == []
    if reselect:
        assert panel.set_folder_path(folder)
    start = Mock()
    monkeypatch.setattr(main.AnalysisWorker, "start", start)
    window.start_analysis()
    qtbot.waitUntil(lambda: window._pending_genre_start is None)
    assert (_buttons(panel), start.call_count, info.call_count) == (
        ["Techno  1", "Psytrance  1"], 0, 1)


def test_failed_hearing_read_does_not_show_positive_external_count(qtbot, monkeypatch, library):
    folder, _, _ = library
    panel = main.LibraryPanel()
    qtbot.addWidget(panel)
    assert panel.set_folder_path(folder)
    qtbot.waitUntil(lambda: panel._genre_want is None)
    assert _buttons(panel) == ["Techno  1", "Psytrance  1"]
    # None ist das dokumentierte Ergebnis bei einem Cache-Lesefehler.
    read = Mock(return_value=None)
    monkeypatch.setattr(main, "cached_folder_tracks", read)
    assert panel.set_folder_path(folder, folder_only=True)
    qtbot.waitUntil(lambda: panel._genre_want is None)
    read.assert_called_once_with(folder, folder_only=True)
    assert "Psytrance  1" not in _buttons(panel)
