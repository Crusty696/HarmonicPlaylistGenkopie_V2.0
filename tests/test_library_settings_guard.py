"""Musikordner und Filter über den Neustart der Oberfläche hinweg."""
import json
import threading
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QSettings, QUrl

import main
from tests.test_track_filter import LIBRARY


@pytest.fixture
def gui(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(main.MainWindow, "check_dependencies_and_warn", lambda self: None)
    monkeypatch.setattr(main.AdvancedParametersWidget, "refresh_ai_providers", lambda self: None)
    monkeypatch.setattr(main, "cached_folder_tracks", lambda folder: LIBRARY)
    settings = QSettings(str(tmp_path / "gui.ini"), QSettings.Format.IniFormat)

    def open_window():
        window = main.MainWindow(settings=settings)
        qtbot.addWidget(window)
        return window

    return settings, open_window


def test_filters_survive_slow_empty_preview(gui, tmp_path, monkeypatch, qtbot):
    settings, open_window = gui
    first = open_window().library_panel
    assert first.set_folder_path(str(tmp_path))
    qtbot.waitUntil(lambda: first._genre_want is None)
    first.playlist_length_box.setValue(37)
    first.three_sets_box.setChecked(True)
    first.track_filter.bpm_values.setText("140, 146.5")
    first.track_filter.bpm_from.setValue(130)
    first.track_filter.bpm_to.setValue(135)
    first.track_filter._buttons["Techno"].setChecked(True)
    release = threading.Event()

    def delayed(folder):
        release.wait(5)
        return []

    monkeypatch.setattr(main, "cached_folder_tracks", delayed)
    try:
        second = open_window().library_panel
        assert second._genre_want is not None
        assert second.playlist_length_box.value() == 37
        assert second.three_sets_box.isChecked()
        second.playlist_length_box.setValue(25)
        assert json.loads(settings.value(main.GUI_SETTINGS_KEY))["genre_filter"] == ["Techno"]
    finally:
        release.set()
    qtbot.waitUntil(lambda: second._genre_want is None)
    assert second.track_filter.settings() == {
        "bpm_values": "140, 146.5", "bpm_range": (130, 135), "genre_filter": ["Techno"],
    }
    second.show_analyzed_genres(LIBRARY)
    assert second.track_filter.selected_genres() == ["Techno"]
    second.track_filter._buttons["Techno"].setChecked(False)
    assert json.loads(settings.value(main.GUI_SETTINGS_KEY))["genre_filter"] == []


def test_rejected_project_drop_keeps_music_folder(gui, tmp_path, monkeypatch):
    settings, open_window = gui
    panel = open_window().library_panel
    project = tmp_path / "project"
    (project / "hpg_core").mkdir(parents=True)
    (project / "main.py").touch()
    (project / "hpg_core" / "caching.py").touch()
    buttons = main.QMessageBox.StandardButton
    warning = Mock(side_effect=[buttons.No, buttons.Yes])
    monkeypatch.setattr(main.QMessageBox, "warning", warning)
    assert panel.set_folder_path(str(tmp_path))
    warning.assert_not_called()
    event = Mock()
    event.mimeData.return_value.urls.return_value = [QUrl.fromLocalFile(str(project))]
    panel.dropEvent(event)
    event.ignore.assert_called_once()
    assert warning.call_args.args[-1] == buttons.No
    assert panel.current_folder == str(tmp_path)
    assert json.loads(settings.value(main.GUI_SETTINGS_KEY))["folder"] == str(tmp_path)
    panel.dropEvent(event)
    event.acceptProposedAction.assert_called_once()
    assert panel.current_folder == str(project)


@pytest.mark.parametrize("mode", ["interactive", "--prepare-library", "--verify-library-cache"])
def test_restored_program_folder_needs_consent(gui, tmp_path, monkeypatch, mode):
    settings, open_window = gui
    (tmp_path / "HarmonicPlaylistGenerator.exe").touch()
    settings.setValue(main.GUI_SETTINGS_KEY, json.dumps({
        "version": main.GUI_SETTINGS_SCHEMA_VERSION, "folder": str(tmp_path), "playlist_length": 44,
    }))
    monkeypatch.setattr(main.sys, "argv", ["main.py", mode])
    warning = Mock(return_value=main.QMessageBox.StandardButton.No)
    monkeypatch.setattr(main.QMessageBox, "warning", warning)
    panel = open_window().library_panel
    assert warning.call_count == int(mode == "interactive")
    assert panel.current_folder is None and panel._genre_want is None
    assert not panel.start_button.isEnabled()
    assert panel.playlist_length_box.value() == 44


def test_invalid_filters_do_not_drop_valid_settings():
    state = main.MainWindow._validated_ui_state({
        "version": main.GUI_SETTINGS_SCHEMA_VERSION, "three_sets": 1, "playlist_length": 24,
        "bpm_from": True, "bpm_to": 301, "bpm_values": "140 oops", "genre_filter": ["Techno", {}],
    })
    assert state == {"playlist_length": 24, "genre_filter": ["Techno"]}
