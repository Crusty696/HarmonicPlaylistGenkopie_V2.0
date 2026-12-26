"""Normal → Hörtest → Normal bei zwischenzeitlich geänderter Zusatzliste."""
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import main
from hpg_core import caching, hearing_panel
from hpg_core.config import LIBRARY_EXTRA_LIST_NAME
from hpg_core.models import Track
from tests.test_leitung12_t15k import library
from tests.test_main_workers import _window


@pytest.mark.parametrize("add", [True, False], ids=["added", "removed"])
def test_normal_restart_uses_current_extra_list(qtbot, monkeypatch, library, add):
    folder, inside, extra = library
    source = Path(folder) / LIBRARY_EXTRA_LIST_NAME
    source.write_text("" if add else extra, encoding="utf-8")
    window = _window(qtbot, monkeypatch)
    panel = window.library_panel
    panel.playlist_length_box.setValue(0)
    captured, release = threading.Event(), threading.Event()
    reads, scans, published = [], [], []

    def read(path, *, folder_only=False):
        tracks = caching.cached_folder_tracks(path, folder_only=folder_only)
        reads.append((folder_only, sorted(t.detected_genre for t in tracks)))
        if not captured.is_set():
            captured.set()
            if not release.wait(15):
                return None
        return tracks

    def accept(dialog):
        dialog.folder_edit.setText(folder)
        dialog._accept_config()
        return dialog.result()

    def analyze(files, **kwargs):
        scans.append(sorted(Path(path).name for path in files))
        tracks = []
        for path in files:
            genre = {inside: "Techno", extra: "Psytrance"}[path]
            track = Track(path, Path(path).name, bpm=132., duration=120.,
                          analysis_mode="librosa_full_or_tail", detected_genre=genre)
            track.analysis_origin = "cache"
            tracks.append(track)
        return tracks

    prepare, info, generate = Mock(), Mock(), Mock()
    monkeypatch.setattr(main, "cached_folder_tracks", read)
    monkeypatch.setattr(window, "_start_hearing_worker", prepare)
    monkeypatch.setattr(hearing_panel.HearingPrepareDialog, "exec", accept)
    monkeypatch.setattr(main.candidate_choices, "snapshot", lambda: {})
    monkeypatch.setattr(main, "resolve_run_scoring_context", lambda *_: {})
    monkeypatch.setattr(main, "apply_resource_limits", lambda tracks: tracks)
    monkeypatch.setattr(main, "ParallelAnalyzer", lambda **kw: SimpleNamespace(analyze_files=analyze))
    monkeypatch.setattr(main.QMessageBox, "warning", Mock())
    monkeypatch.setattr(main.QMessageBox, "information", info)
    monkeypatch.setattr(main.PlaylistGenerationWorker, "start", generate)
    panel.genres_ready.connect(lambda _: published.append(sorted(panel.track_filter._buttons)))
    try:
        assert panel.set_folder_path(folder)
        qtbot.waitUntil(captured.is_set)
        window._prepare_hearing_set()
        qtbot.waitUntil(lambda: window.worker is None and window._hearing_analysis_pending is None)
        prepare.assert_called_once()
        assert scans == [["a.wav"]]
        assert panel._genre_folder_only and panel.current_folder == folder
        source.write_text(extra if add else "", encoding="utf-8")
        assert window.start_analysis()
        assert window._pending_genre_start is not None
    finally:
        release.set()
    qtbot.waitUntil(lambda: window._pending_genre_start is None and window.worker is None
                    and (info.called or generate.called))
    if add:
        # Auch eine verspätete Abfrage muss eine gemischte Playlist verhindern.
        info.assert_called_once()
        assert info.call_args.args[1] == "Richtung wählen"
        generate.assert_not_called()
    expected = ["Psytrance", "Techno"] if add else ["Techno"]
    observed = (reads, published, scans, info.call_count, generate.call_count)
    assert (published, scans, info.call_count, generate.call_count) == (
        [expected], [["a.wav"]] if add else [["a.wav"], ["a.wav"]], int(add), int(not add)
    ), observed
