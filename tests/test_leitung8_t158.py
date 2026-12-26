"""Sichtbare Einstellungen über echte Qt-Fenster und isolierte Profildateien."""
import json

import pytest
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QPushButton

import main
from hpg_core import theme


@pytest.fixture
def profile(qtbot, qapp, monkeypatch, tmp_path):
    ini = str(tmp_path / "Bedienung.ini")
    monkeypatch.setenv("HPG_UI_SETTINGS_FILE", ini)
    monkeypatch.setenv("HPG_TOLERANCES_FILE", str(tmp_path / "weights.json"))
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(tmp_path / "preferences.json"))
    monkeypatch.setattr(main.MainWindow, "check_dependencies_and_warn", lambda self: None)
    monkeypatch.setattr(main.AdvancedParametersWidget, "refresh_ai_providers", lambda self: None)
    monkeypatch.setattr(main, "cached_folder_tracks", lambda path: [])
    colors, palette, style = theme.COLORS.copy(), qapp.palette(), qapp.styleSheet()

    def settings():
        return QSettings(ini, QSettings.Format.IniFormat)

    def open_window():
        window = main.MainWindow(settings=settings())
        qtbot.addWidget(window)
        window.show()
        qtbot.waitUntil(window.isVisible)
        return window

    def saved():
        store = settings()
        store.sync()
        assert store.status() == QSettings.Status.NoError
        return json.loads(store.value(main.GUI_SETTINGS_KEY))

    try:
        yield open_window, saved
    finally:
        theme.COLORS.clear()
        theme.COLORS.update(colors)
        qapp.setPalette(palette)
        qapp.setStyleSheet(style)


def _button(control, text):
    button, = [b for b in control.findChildren(QPushButton) if b.text() == text]
    assert button.isEnabled()
    return button


def _check_controls(window, folder):
    panel = window.library_panel
    advanced = panel.advanced_params
    assert panel.current_folder == panel.info_label.text() == folder
    assert panel.start_button.isEnabled()
    assert window.current_playlist_mode == panel.strategy_combo.currentText() == "Context Flow"
    assert panel.playlist_length_box.value() == 62
    assert panel.bpm_tolerance_slider.value() == 1
    assert not panel.verify_audio_box.isChecked()
    assert panel.analysis_workers_box.value() == 1
    assert advanced.peak_position_slider.value() == 65
    assert advanced.energy_direction.currentData() == "Cool Down"
    assert advanced.target_energy_enabled.isChecked()
    assert advanced.target_energy_slider.isEnabled()
    assert not advanced.energy_direction.isEnabled()
    assert not advanced.peak_position_slider.isEnabled()
    assert advanced.target_energy_slider.value() == 75
    assert advanced.harmonic_strictness.value() == 8
    assert not advanced.allow_experimental.isChecked()
    assert not advanced.genre_mixing.isChecked()
    assert not advanced.genre_weight.isEnabled()
    assert advanced.genre_weight.value() == 35
    params = panel.get_current_settings()["advanced_params"]
    assert params["target_energy"] == 75
    assert params["genre_weight"] == pytest.approx(0.35)
    assert _button(window.sidebar.theme_switcher, "Schiefer Koralle").isChecked()


def test_visible_controls_autosave_second_window_and_restart(profile, tmp_path, qtbot):
    open_window, saved = profile
    folder = tmp_path / "Leerer Übungsordner"
    folder.mkdir()
    main.apply_theme("Navy Gold")
    first = open_window()
    panel = first.library_panel
    panel.set_folder_path(str(folder))
    qtbot.waitUntil(lambda: panel._genre_want is None)
    assert saved()["folder"] == str(folder)
    _button(panel.strategy_combo, "Context Flow").click()
    assert saved()["strategy"] == "Context Flow"
    _button(panel.playlist_length_box, "62").click()
    assert saved()["playlist_length"] == 62
    panel.settings_toggle.click()
    _button(panel.bpm_tolerance_slider, "±1").click()
    assert saved()["bpm_tolerance"] == 1
    _button(panel.verify_audio_box, "Aus").click()
    assert saved()["verify_audio"] is False
    panel.analysis_workers_box.setValue(1)
    assert saved()["analysis_workers"] == 1
    panel.advanced_toggle.click()
    assert first.content_stack.currentWidget() is first.advanced_page
    advanced = panel.advanced_params
    _button(advanced.peak_position_slider, "−5").click()
    assert saved()["peak_position"] == 65
    _button(advanced.energy_direction, "Abbauen").click()
    assert saved()["energy_direction"] == "Cool Down"
    _button(advanced.target_energy_enabled, "Ein").click()
    assert saved()["target_energy_enabled"] is True
    _button(advanced.target_energy_slider, "+5").click()
    assert saved()["target_energy"] == 75
    _button(advanced.harmonic_strictness, "+").click()
    assert saved()["harmonic_strictness"] == 8
    _button(advanced.allow_experimental, "Aus").click()
    assert saved()["allow_experimental"] is False
    _button(advanced.genre_weight, "+5").click()
    assert saved()["genre_weight"] == 35
    _button(advanced.genre_mixing, "Aus").click()
    assert saved()["genre_mixing"] is False
    _button(first.sidebar.theme_switcher, "Schiefer Koralle").click()
    expected = dict(folder=str(folder), strategy="Context Flow", playlist_length=62,
                    bpm_tolerance=1, verify_audio=False, analysis_workers=1,
                    peak_position=65, energy_direction="Cool Down", target_energy_enabled=True,
                    target_energy=75, harmonic_strictness=8, allow_experimental=False,
                    genre_mixing=False, genre_weight=35)
    _check_controls(first, str(folder))
    assert first.close()
    assert main.load_theme_name() == "Schiefer Koralle"
    theme.COLORS.update(theme.THEME_PALETTES["Navy Gold"])
    main.apply_theme(main.load_theme_name())
    second = open_window()
    qtbot.waitUntil(lambda: second.library_panel._genre_want is None)
    _check_controls(second, str(folder))
    second._set_run_state(main.RunState.ERROR)
    second.restart_app()
    assert second.run_state == main.RunState.IDLE
    _check_controls(second, str(folder))
    after = saved()
    assert {key: after[key] for key in expected} == expected
    assert main.load_theme_name() == "Schiefer Koralle"
    restored = second.library_panel.advanced_params
    _button(restored.target_energy_enabled, "Aus").click()
    assert restored.energy_direction.isEnabled() and not restored.peak_position_slider.isEnabled()
    _button(restored.energy_direction, "Automatisch").click()
    assert restored.peak_position_slider.isEnabled() and restored.peak_position_slider.value() == 65
    _button(restored.genre_mixing, "Ein").click()
    assert restored.genre_weight.isEnabled() and restored.genre_weight.value() == 35


def test_two_changed_windows_merge_and_keep_all_after_restart(profile):
    open_window, saved = profile
    first = open_window()
    _button(first.library_panel.playlist_length_box, "30").click()
    second = open_window()
    assert second.library_panel.playlist_length_box.value() == 30
    _button(first.library_panel.playlist_length_box, "Alle").click()
    _button(second.library_panel.verify_audio_box, "Aus").click()
    first.restart_app()
    assert first.library_panel.playlist_length_box.value() == 0
    assert second.close()
    assert first.close()
    stored = saved()
    assert stored["playlist_length"] == 0
    assert stored["verify_audio"] is False


def test_mixpoint_weights_survive_second_window_and_restart(profile, tmp_path):
    open_window, _ = profile
    first = open_window()
    expected = {f"kandidaten_{name}_weight": value for name, value in
                (("groove", 21), ("bass", 9), ("timbre", 6), ("mood", 5), ("loudness", 8))}
    sliders = first.library_panel.advanced_params.transition_weight_sliders
    for key, value in expected.items():
        sliders[key].setValue(value)
    path = tmp_path / "weights.json"
    original = path.read_bytes()
    for row in json.loads(original).values():
        for key, value in expected.items():
            assert row[key] == pytest.approx(value / 100)
    assert first.close()
    second = open_window()
    sliders = second.library_panel.advanced_params.transition_weight_sliders
    assert {key: slider.value() for key, slider in sliders.items()} == expected
    second.restart_app()
    assert {key: slider.value() for key, slider in sliders.items()} == expected
    assert path.read_bytes() == original
