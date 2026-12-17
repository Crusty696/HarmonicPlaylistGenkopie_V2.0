"""Integrierte Bedienwege der vier HPG-Seiten und der Parameteransicht."""

from PyQt6.QtCore import QPoint, QSettings, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QComboBox, QPushButton, QSlider, QSpinBox

import main
from hpg_core import theme
from tests.test_main_workers import _rec_mit_kandidaten


def _window(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(main.MainWindow, "check_dependencies_and_warn", lambda self: None)
    settings = QSettings(str(tmp_path / "window.ini"), QSettings.Format.IniFormat)
    window = main.MainWindow(settings)
    # qtbot speichert nur eine schwache Referenz. Das Fenster muss bis zum
    # Schliessen auch waehrend der ausstehenden Paint-Events am Leben bleiben.
    qtbot.addWidget(window, before_close_func=lambda widget, owner=window: None)
    window.resize(800, 600)
    window.show()
    return window


def test_navigiert_bei_800x600_mit_tastatur_und_tonartproblem(qtbot, monkeypatch, tmp_path):
    window = _window(qtbot, monkeypatch, tmp_path)
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    assert [button.text() for button in window.sidebar.buttons] == [
        "Playlist", "Übergänge", "Zeitlinie", "Qualität",
    ]
    assert [action.shortcut().toString() for action in window.menuBar().actions()] == ["Ctrl+O", "Ctrl+R"]
    for key, page in (
        (Qt.Key.Key_2, window.mix_tips_panel), (Qt.Key.Key_3, window.timeline_panel),
        (Qt.Key.Key_4, window.analytics_panel), (Qt.Key.Key_1, window.playlist_panel),
    ):
        QTest.keyClick(window, key, Qt.KeyboardModifier.ControlModifier)
        qtbot.waitUntil(lambda: window.content_stack.currentWidget() is page)
        assert (window.width(), window.height()) == (800, 600)

    recommendation = _rec_mit_kandidaten()
    recommendation.from_track.camelotCode = "1A"
    recommendation.to_track.camelotCode = "8B"
    tracks = [recommendation.from_track, recommendation.to_track]
    window.mix_tips_panel.set_recommendations([recommendation], tracks)
    window.analytics_panel.set_analytics({"overall_score": 0.75}, tracks, 2.0, [recommendation])
    window.sidebar.set_active(3)
    problem = next(button for button in window.analytics_panel.key_overview.findChildren(QPushButton)
                   if "passt nicht" in button.text())
    problem.click()
    assert window.content_stack.currentWidget() is window.mix_tips_panel
    assert window.mix_tips_panel.selected_transition() == 0
    for widget in window.findChildren(QSlider) + window.findChildren(QComboBox) + window.findChildren(QSpinBox):
        assert not widget.isVisible()


def test_farben_wechseln_in_der_app_und_bleiben_gespeichert(qtbot, monkeypatch, tmp_path):
    monkeypatch.setenv("HPG_UI_SETTINGS_FILE", str(tmp_path / "theme.ini"))
    previous_theme = next(
        name for name, colors in theme.THEME_PALETTES.items()
        if colors["accent_primary"] == main.COLORS["accent_primary"]
    )
    try:
        main.apply_theme("Navy Gold")
        window = _window(qtbot, monkeypatch, tmp_path)
        switcher = window.sidebar.theme_switcher
        coral = next(button for button in switcher.findChildren(QPushButton)
                     if button.text() == "Schiefer Koralle")
        coral.click()
        assert main.load_theme_name() == "Schiefer Koralle"
        assert "#ff7a70" in window.library_panel.progress_widget.percent_label.styleSheet()
        assert "#10161c" in window.sidebar.buttons[0].styleSheet()
        theme.COLORS.update(theme.THEME_PALETTES["Navy Gold"])
        main.apply_theme(main.load_theme_name())
        second = _window(qtbot, monkeypatch, tmp_path)
        assert "#ff7a70" in second.library_panel.progress_widget.percent_label.styleSheet()
    finally:
        main.apply_theme(previous_theme)


def test_klick_auf_energieverlauf_waehlt_titel(qtbot, monkeypatch, tmp_path):
    window = _window(qtbot, monkeypatch, tmp_path)
    rec = _rec_mit_kandidaten()
    panel = window.playlist_panel
    panel.set_playlist_data([rec.from_track, rec.to_track], {}, transition_recommendations=[rec])
    qtbot.waitUntil(panel.energy_curve.isVisible)
    qtbot.mouseClick(panel.energy_curve, Qt.MouseButton.LeftButton,
                     pos=QPoint(panel.energy_curve.width() - 5, 10))
    assert panel.table.currentRow() == 1


def test_playlist_und_qualitaetsbericht_passen_bei_800x600(qtbot, monkeypatch, tmp_path):
    window = _window(qtbot, monkeypatch, tmp_path)
    rec = _rec_mit_kandidaten()
    tracks = [rec.from_track, rec.to_track] * 8
    panel = window.playlist_panel
    panel.set_playlist_data(tracks, {}, transition_recommendations=[rec])
    qtbot.waitUntil(lambda: panel.table.viewport().height() >= 9 * panel.table.rowHeight(0))

    quality = window.analytics_panel
    quality.set_analytics({
        "overall_score": .5, "harmonic_flow": .5,
        "energy_consistency": .5, "bpm_smoothness": .5,
    }, tracks)
    window.sidebar.set_active(3)
    qtbot.waitUntil(lambda: all(hint.isVisible() for hint in quality._advice))
    for hint in quality._advice:
        assert quality.report.rect().contains(hint.mapTo(quality.report, hint.rect().bottomRight()))
        assert hint.height() >= hint.heightForWidth(hint.width())
    assert quality.key_overview._count.fontMetrics().horizontalAdvance(
        quality.key_overview._count.text()
    ) <= quality.key_overview._count.width()
    for button in quality.hearing_box.findChildren(QPushButton):
        assert quality.hearing_box.rect().contains(button.geometry())
        assert button.fontMetrics().horizontalAdvance(button.text()) + 4 <= button.width()


def test_erweiterte_parameter_zeigen_alle_drei_gruppen_ohne_scrollen(qtbot, monkeypatch, tmp_path):
    window = _window(qtbot, monkeypatch, tmp_path)
    panel = window.library_panel
    panel.strategy_combo.setCurrentText("Context Flow")
    panel.settings_toggle.click()
    panel.advanced_toggle.click()
    advanced = panel.advanced_params
    viewport = advanced.parentWidget()
    qtbot.waitUntil(advanced.isVisible)
    for group in (advanced.energy_group, advanced.harmony_group, advanced.genre_group):
        assert viewport.rect().contains(group.mapTo(viewport, group.rect().bottomRight()))
