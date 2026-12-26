"""Offscreen-Regressionen für die fünf Befunde der GUI-Prüfung."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt

import main
from hpg_core import tolerances
from hpg_core.models import Track
from tests.test_main_workers import _window


pytestmark = pytest.mark.gui


@pytest.fixture(autouse=True)
def builtin_tolerances(monkeypatch):
    monkeypatch.setattr(
        tolerances, "load_tolerances", lambda: tolerances.GENRE_TRANSITION_TOLERANCES
    )


@pytest.mark.parametrize("has_folder", [True, False])
def test_resort_loaded_playlist_after_completed_cancellation(qtbot, monkeypatch, tmp_path, has_folder):
    window = _window(qtbot, monkeypatch)
    if has_folder:
        window.library_panel.current_folder = str(tmp_path)
    track = Track(filePath="synthetic.wav", fileName="Original", bpm=120)
    window.analyzed_raw_tracks = [track]
    window.playlist = [track]
    monkeypatch.setattr(main.candidate_choices, "snapshot", lambda: {})
    worker = main.PlaylistGenerationWorker(
        [track], mode="Harmonic Flow", bpm_tolerance=2.0,
        advanced_params={}, scoring_context={}, candidate_choice_snapshot={}, parent=window,
    )
    monkeypatch.setattr(worker, "start", Mock())
    monkeypatch.setattr(main, "PlaylistGenerationWorker", lambda *args, **kwargs: worker)
    window._finish_run(main.RunState.CANCELLED, "Abgebrochen")

    assert window.regenerate_loaded_playlist()
    assert window.run_state == main.RunState.PLAYLIST
    worker.start.assert_called_once_with()
    assert window.library_panel.start_button.isEnabled()
    assert window.library_panel.start_button.text() == "Abbrechen"
    assert not window.toolbar.generate_btn.isEnabled()

    window._finish_run(main.RunState.SUCCESS, "Fertig")
    assert window.library_panel.start_button.isEnabled() == has_folder
    assert window.library_panel.start_button.text() == "Playlist generieren"
    assert window.toolbar.generate_btn.isEnabled()


def test_playlist_title_cannot_be_edited_by_keyboard(qtbot):
    panel = main.PlaylistPanel()
    qtbot.addWidget(panel)
    panel.set_playlist_data(
        [Track(filePath="synthetic.wav", fileName="Original", bpm=120)], {}
    )
    table = panel.table
    panel.show()
    table.setCurrentCell(0, main.PlaylistColumn.TITLE)
    qtbot.keyClick(table, Qt.Key.Key_F2)

    assert table.state() != table.State.EditingState
    panel.hide()  # sonst malt Qt noch, waehrend das Fenster abgebaut wird


def test_preview_seeks_on_keyboard_input_without_reseeking_on_player_update(
    qtbot, monkeypatch
):
    track = SimpleNamespace(fileName="Synthetisch")
    transition = SimpleNamespace(
        from_track=track, to_track=track,
        plan=SimpleNamespace(mix_out_a=40.0, mix_in_b=8.0, overlap=16.0),
    )
    preview = main.TransitionPreviewWidget(0, transition)
    qtbot.addWidget(preview)
    player = Mock()
    player.duration.return_value = 5000
    monkeypatch.setattr(preview, "_player", player)
    preview._slider.setEnabled(True)
    preview._on_position_changed(500)

    qtbot.keyClick(preview._slider, Qt.Key.Key_Right)
    assert preview._slider.value() == 101
    player.setPosition.assert_called_once_with(505)

    preview._on_position_changed(505)
    preview._on_position_changed(1000)
    assert preview._slider.value() == 200
    player.setPosition.assert_called_once_with(505)

    preview._slider.setSliderDown(True)
    preview._slider.setSliderPosition(300)
    preview._slider.setSliderDown(False)
    assert player.setPosition.call_count == 2
    player.setPosition.assert_called_with(1500)

    preview.set_error("Vorschau fehlgeschlagen")
    assert preview._slider.value() == 0
    assert player.setPosition.call_count == 2


def test_candidate_weight_sliders_exclude_invalid_100_percent(qtbot):
    widget = main.AdvancedParametersWidget()
    qtbot.addWidget(widget)

    assert {slider.maximum() for slider in widget.transition_weight_sliders.values()} == {99}


@pytest.mark.parametrize("strategy", ["Context Flow", "Genre Flow"])
def test_genre_weight_requires_enabled_genre_mixing(qtbot, strategy):
    widget = main.AdvancedParametersWidget()
    qtbot.addWidget(widget)
    widget.apply_strategy_support(strategy)
    widget.genre_weight.setValue(42)
    assert widget.genre_weight.isEnabled()

    widget.genre_mixing.setChecked(False)
    assert widget.genre_mixing.isEnabled()
    assert not widget.genre_weight.isEnabled()

    widget.apply_strategy_support("Harmonic Flow")
    widget.apply_strategy_support(strategy)
    assert not widget.genre_weight.isEnabled()
    widget.genre_mixing.setChecked(True)
    assert widget.genre_weight.isEnabled()
    assert widget.get_parameters()["genre_weight"] == 0.42
