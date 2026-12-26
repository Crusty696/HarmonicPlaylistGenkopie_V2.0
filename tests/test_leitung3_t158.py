"""Live-Zähler und beide Fortschrittsbalken beim Umsortieren und Auswählen."""
import pytest

import main
from tests.test_main_workers import _window
from tests.test_playlist_live_progress import tracks


@pytest.mark.parametrize("resort,target", [(True, 62), (False, 15)])
def test_live_target_and_both_progress_bars(qtbot, monkeypatch, resort, target):
    window = _window(qtbot, monkeypatch)
    source = tracks(65)
    window.analyzed_raw_tracks = source
    window.playlist = source[:62]
    settings = dict(strategy="Harmonic Flow", bpm_tolerance=2., advanced_params={},
                    playlist_length=15, verify_audio=False, scoring_context={})
    monkeypatch.setattr(main.PlaylistGenerationWorker, "start", lambda self: None)
    monkeypatch.setattr(main.candidate_choices, "snapshot", dict)
    monkeypatch.setattr(main, "resolve_run_scoring_context", lambda *_: {})
    if resort:
        monkeypatch.setattr(window.library_panel, "get_current_settings", lambda: settings)
        assert window.regenerate_loaded_playlist()
    else:
        window._run_settings = settings
        window.on_ai_worker_finished(ai_completed=False)

    worker = window.playlist_worker
    status = window.status_bar
    upper = window.library_panel.progress_widget.progress_bar
    assert f"0 von {target} Titeln" in status.status_label.text()
    assert upper.value() == status.progress_bar.value() == 80
    for size in range(1, target + 1):
        worker.selection_progress.emit(size, source[size - 1])
        assert f"{size} von {target} Titeln" in status.status_label.text()
        assert upper.value() == status.progress_bar.value() == int(80 + 19 * size / target)
    worker.selection_progress.emit(1, None)
    assert window.playlist_panel.live_table.rowCount() == 1
    assert upper.value() == status.progress_bar.value() == 99
