"""Auswahl und Hörproben sollen beim Weiterarbeiten am Set erhalten bleiben."""
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from PyQt6.QtWidgets import QDialog

import main
from hpg_core.ui import transition_repair
from tests.fixtures.track_factories import make_track
from tests.test_gui_einbau import _window
from tests.test_transition_repair import make_set


@pytest.mark.parametrize("action", ["insert", "replace"])
def test_repair_respects_run_filters_after_ui_changes(qtbot, monkeypatch, tmp_path, action):
    window = _window(qtbot, monkeypatch, tmp_path)
    tracks = [
        make_track(filePath=str(tmp_path / name), fileName=name, bpm=bpm,
                   genre=genre, detected_genre=genre)
        for name, bpm, genre in (
            ("a.wav", 130., "Techno"), ("b.wav", 130., "Techno"),
            ("bridge.wav", 130., "Techno"), ("fast.wav", 145., "Techno"),
            ("other.wav", 130., "Psytrance"),
        )
    ]
    window.analyzed_raw_tracks = tracks
    window._run_settings = dict(genre_filter=["Techno"], bpm_values=[130.], bpm_range=None)
    window._publiziere_generation_result(make_set(*tracks[:2]))
    row = window.library_panel.track_filter
    row.set_tracks(tracks)
    row.bpm_values.setText("145")

    dialog = Mock()
    dialog.exec.return_value = QDialog.DialogCode.Rejected
    dialog.worker.isRunning.return_value = False
    factory = Mock(return_value=dialog)
    monkeypatch.setattr(transition_repair, "TransitionRepairDialog", factory)
    window._on_transition_repair_requested(0, action)

    factory.assert_called_once()
    library = factory.call_args.args[3]
    existing = {track.track_id for track in tracks[:2]}
    assert [t.fileName for t in library if t.track_id not in existing] == ["bridge.wav"]
    assert len(window.analyzed_raw_tracks) == 5


def test_hearing_refresh_without_playlist_parses_typed_bpm(qtbot, monkeypatch, tmp_path):
    window = _window(qtbot, monkeypatch, tmp_path)
    window.analyzed_raw_tracks = [
        make_track(filePath=str(tmp_path / f"{bpm}.wav"), bpm=bpm)
        for bpm in (130., 132., 145.5)
    ]
    window.playlist = []
    window.library_panel.track_filter.bpm_values.setText("130, 145.5")
    monkeypatch.setattr(main.candidate_choices, "snapshot", dict)

    class WorkerCaptured(Exception):
        pass

    worker = Mock(side_effect=WorkerCaptured)
    monkeypatch.setattr(main, "PlaylistGenerationWorker", worker)
    with pytest.raises(WorkerCaptured):
        window._refresh_hearing_ranking()
    assert [track.bpm for track in worker.call_args.args[0]] == [130., 145.5]


def test_unchanged_render_keeps_panel_and_resumes_queue():
    edges = tuple(SimpleNamespace(from_occurrence_id=("lauf", i), to_occurrence_id=("lauf", i + 1), selected=None)
                  for i in range(2))
    base = SimpleNamespace(boundaries=edges)
    signature = ("source-a", "source-b")
    panel = Mock(_rejected_candidate_sources={})
    panel._preview_source_signature.return_value = signature
    panel._ram_preview_cache = {}
    panel._ram_preview_sources = {}
    window = SimpleNamespace(_close_pending=False, current_generation_result=base,
                             mix_tips_panel=panel, _publiziere_generation_result=Mock())
    selected = SimpleNamespace(playlist=base, boundary_index=1, audio=b"RAM", spec=object())
    main.MainWindow._on_render_reserve_ready(window, (base, selected, [], 1., (2, 3), signature))

    window._publiziere_generation_result.assert_not_called()
    assert window.mix_tips_panel is panel
    panel._show_ram_preview.assert_called_once_with(
        1, selected.audio, [], 1., selected.spec, source_signature=signature,
        diagnostic_summary=None)
    assert panel._request_preview.call_args_list == [call(2), call(3)]
