"""Kleine Fenster dürfen die tatsächlich erreichbaren Einstellungen nicht abschneiden."""
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QPushButton

from tests.test_gui_einbau import _window


def test_compact_settings_with_app_stylesheet(qapp, qtbot, monkeypatch, tmp_path):
    from hpg_core.theme import get_app_stylesheet
    from tests.fixtures.track_factories import make_track
    from tests.test_transition_repair import make_set

    # Das echte Design beansprucht mehr Platz als der Qt-Standardstil.
    previous = qapp.styleSheet()
    try:
        qapp.setStyleSheet(get_app_stylesheet())
        window = _window(qtbot, monkeypatch, tmp_path)
        window.resize(740, 560)
        library = window.library_panel
        filters = library.track_filter
        filters.set_tracks([SimpleNamespace(genre=g, detected_genre=g)
                            for g in ("Techno", "Psytrance")])
        library.settings_toggle.click()
        filters.toggle.click()
        for loaded in (False, True):
            if loaded:
                track = make_track(filePath=str(tmp_path / "test.wav"), fileName="test.wav")
                window._publish_with_settings(make_set(track), {})
            panel = window.playlist_panel
            qtbot.waitUntil(lambda: library.isVisible() and panel.layout().spacing() == 0)
            assert (window.width(), window.height()) == (740, 560)
            assert not library.settings_scroll.geometry().intersects(library.strategy_combo.geometry())
            for control in (library.advanced_toggle, filters.offbeat_mode, filters.offbeat_results,
                            *filters._buttons.values()):
                assert control.isVisible()
                assert control.height() >= control.fontMetrics().height() + 6, control
                assert window.rect().contains(control.mapTo(window, control.rect().bottomRight()))
    finally:
        qapp.setStyleSheet(previous)


@pytest.mark.parametrize("width,height", [(740, 560), (800, 600), (1100, 750)])
def test_open_filter_and_settings_have_readable_buttons(qtbot, monkeypatch, tmp_path, width, height):
    window = _window(qtbot, monkeypatch, tmp_path)
    panel = window.library_panel
    panel.track_filter.set_tracks([SimpleNamespace(genre="Techno", detected_genre="Techno")])
    window.resize(width, height)
    panel.settings_toggle.click()
    panel.track_filter.toggle.click()
    qtbot.waitUntil(panel.advanced_toggle.isVisible)
    qtbot.waitUntil(lambda: panel.advanced_toggle.height() >= panel.advanced_toggle.fontMetrics().height() + 6,
                    timeout=1000)
    assert (window.width(), window.height()) == (width, height)
    controls = [b for b in panel.settings_scroll.findChildren(QPushButton)
                if b.isVisible() and b.text() != "?"]
    assert panel.advanced_toggle in controls
    for button in controls:
        assert button.height() >= button.fontMetrics().height() + 6, button.text()
        assert panel.settings_scroll.rect().contains(
            button.mapTo(panel.settings_scroll, button.rect().bottomRight()))
        assert window.rect().contains(button.mapTo(window, button.rect().bottomRight()))
    panel.advanced_toggle.click()
    assert window.content_stack.currentWidget() is window.advanced_page
    window.sidebar.set_active(0)
    window.resize(1100, 750)
    qtbot.waitUntil(lambda: panel.layout().spacing() == 5)
    assert window.playlist_panel.layout().spacing() == 4
    window.resize(width, height)
    if height <= 600:
        qtbot.waitUntil(lambda: panel.layout().spacing() < 5)
    panel.track_filter.toggle.click()
    qtbot.waitUntil(lambda: panel.layout().spacing() == 5)
    assert window.playlist_panel.layout().spacing() == 4


def test_expanded_controls_survive_playlist_replacement(qtbot, monkeypatch, tmp_path):
    from tests.test_transition_repair import make_set
    from tests.fixtures.track_factories import make_track

    window = _window(qtbot, monkeypatch, tmp_path)
    window.resize(740, 560)
    library = window.library_panel
    library.track_filter.set_tracks([SimpleNamespace(genre=g, detected_genre=g)
                                     for g in ("Techno", "Psytrance")])
    library.track_filter._buttons["Techno"].click()
    library.settings_toggle.click()
    library.track_filter.toggle.click()
    qtbot.waitUntil(lambda: library.layout().spacing() < 5)
    old = window.playlist_panel
    track = make_track(filePath=str(tmp_path / "test.wav"), fileName="test.wav")
    window._publish_with_settings(make_set(track), {})
    assert window.playlist_panel is not old
    assert library.parentWidget() is window.playlist_panel
    qtbot.waitUntil(lambda: library.isVisible() and window.playlist_panel.layout().spacing() < 4)
    assert library.track_filter.selected_genres() == ["Techno"]
    for button in [library.advanced_toggle, *library.track_filter._buttons.values()]:
        assert button.isVisible()
        assert button.height() >= button.fontMetrics().height() + 6
        assert window.rect().contains(button.mapTo(window, button.rect().bottomRight()))
    library.settings_toggle.click()
    qtbot.waitUntil(lambda: window.playlist_panel.layout().spacing() == 4)
    assert library.layout().spacing() == 5
    assert library.track_filter.isVisible()
