"""Moduswahl und Rückkehr über die sichtbaren Schaltflächen im Hauptfenster."""

import pytest
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QPushButton

import main


@pytest.fixture
def window(qtbot, monkeypatch, tmp_path):
    ini = str(tmp_path / "modes.ini")
    monkeypatch.setenv("HPG_UI_SETTINGS_FILE", ini)
    monkeypatch.setenv("HPG_TOLERANCES_FILE", str(tmp_path / "weights.json"))
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(tmp_path / "preferences.json"))
    monkeypatch.setattr(main.MainWindow, "check_dependencies_and_warn", lambda self: None)
    monkeypatch.setattr(main.AdvancedParametersWidget, "refresh_ai_providers", lambda self: None)
    monkeypatch.setattr(main, "cached_folder_tracks", lambda path: [])
    win = main.MainWindow(settings=QSettings(ini, QSettings.Format.IniFormat))
    qtbot.addWidget(win)
    win.show()
    win.library_panel.settings_toggle.click()
    return win


def _click(parent, text):
    button, = [b for b in parent.findChildren(QPushButton) if b.text() == text]
    assert button.isVisible() and button.isEnabled(), text
    button.click()


def _open(win, mode):
    panel = win.library_panel
    if win.content_stack.currentWidget() is win.advanced_page:
        _click(win.advanced_page, "← Zurück zur Playlist")
    _click(panel.strategy_combo, mode)
    assert panel.strategy_combo.currentText() == win.current_playlist_mode == mode
    assert panel.advanced_toggle.isVisible() and panel.advanced_toggle.isEnabled()
    panel.advanced_toggle.click()
    assert win.content_stack.currentWidget() is win.advanced_page
    return panel.advanced_params


def test_all_modes_visible_controls_and_explanations(window):
    # Unabhängige Erwartungen bei Automatik und eingeschalteter Genre-Mischung.
    for mode, peak, harmony, genre in (
        ("Harmonic Flow", False, True, False),
        ("Warm-Up", False, False, False),
        ("Peak-Time", True, True, False),
        ("Cool-Down", False, False, False),
        ("Energy Wave", False, False, False),
        ("Genre Flow", False, False, True),
        ("Consistent", False, True, False),
        ("Context Flow", True, True, True),
        ("Harmonic Flow", False, True, False),
    ):
        a = _open(window, mode)
        context = mode == "Context Flow"
        for control, enabled in (
            (a.energy_direction, context), (a.target_energy_enabled, context),
            (a.target_energy_slider, False), (a.target_energy_label, False),
            (a.peak_position_slider, peak), (a.peak_position_label, peak),
            (a.harmonic_strictness, harmony), (a.allow_experimental, harmony),
            (a.genre_mixing, genre), (a.genre_weight, genre), (a.genre_weight_label, genre),
        ):
            assert control.isVisible(), (mode, control.accessibleName())
            assert control.isEnabled() is enabled, (mode, control.accessibleName())
        assert len(a.transition_weight_sliders) == 5
        assert all(s.isVisible() and s.isEnabled() for s in a.transition_weight_sliders.values())
        for hint, active in (
            (a.energy_strategy_hint, peak), (a.harmony_strategy_hint, harmony),
            (a.genre_strategy_hint, genre),
        ):
            assert hint.isVisible() and f"<b>{mode}</b>" in hint.text()
            assert ("● AKTIV" if active else "● IN DIESER STRATEGIE GESPERRT") in hint.text()
        assert ("Position des Höhepunkts" in a.energy_strategy_hint.text()) is peak
        assert ("Energierichtung" in a.energy_strategy_hint.text()) is context


def test_context_peak_and_genre_round_trip(window):
    a = _open(window, "Context Flow")
    assert "nur, wenn die Richtung auf Automatisch steht" in a.peak_position_slider.toolTip()
    assert "Richtung und Höhepunkt wirken dann nicht mehr" in a.target_energy_enabled.toolTip()
    assert "Context Flow vergibt keinen Genre-Bonus" in a.genre_mixing.toolTip()
    _click(a.peak_position_slider, "−5")
    _click(a.genre_weight, "+5")
    _click(a.genre_mixing, "Aus")
    assert not a.genre_weight.isEnabled() and not a.genre_weight_label.isEnabled()
    for direction in ("Aufbauen", "Abbauen", "Halten"):
        _click(a.energy_direction, direction)
        assert not a.peak_position_slider.isEnabled() and not a.peak_position_label.isEnabled()
        assert "Position des Höhepunkts" not in a.energy_strategy_hint.text()
    _click(a.target_energy_enabled, "Ein")
    _click(a.target_energy_slider, "+5")
    assert not a.energy_direction.isEnabled() and not a.peak_position_slider.isEnabled()
    assert "Feste Zielenergie" in a.energy_strategy_hint.text()

    _open(window, "Peak-Time")
    assert not a.target_energy_enabled.isEnabled() and not a.target_energy_slider.isEnabled()
    assert a.get_parameters()["target_energy"] is None
    assert a.peak_position_slider.isEnabled() and a.peak_position_slider.value() == 65
    _click(a.peak_position_slider, "+5")
    _open(window, "Genre Flow")
    assert not a.genre_mixing.isChecked() and not a.genre_weight.isEnabled()
    _click(a.genre_mixing, "Ein")
    assert a.genre_weight.isEnabled() and a.genre_weight.value() == 35
    _open(window, "Context Flow")
    assert a.genre_weight.isEnabled() and a.genre_weight.value() == 35
    assert a.target_energy_slider.isEnabled() and a.get_parameters()["target_energy"] == 75
    assert not a.energy_direction.isEnabled() and not a.peak_position_slider.isEnabled()
    _click(a.target_energy_enabled, "Aus")
    assert a.energy_direction.currentText() == "Halten"
    assert not a.peak_position_slider.isEnabled()
    _click(a.energy_direction, "Automatisch")
    assert a.peak_position_slider.isEnabled() and a.peak_position_slider.value() == 70
    assert "Position des Höhepunkts" in a.energy_strategy_hint.text()
