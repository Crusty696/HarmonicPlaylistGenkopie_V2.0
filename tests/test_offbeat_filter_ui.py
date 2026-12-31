"""Sichtbares Verhalten der optionalen Psytrance-Auswahl."""
from types import SimpleNamespace

import pytest

from hpg_core.ui.track_filter_row import TrackFilterRow
from tests.test_track_filter import LIBRARY


def test_optional_offbeat_is_off_and_does_not_change_old_settings(qtbot):
    row = TrackFilterRow()
    qtbot.addWidget(row)
    assert row.offbeat_mode.currentData() == "off"
    assert row.offbeat_mode.count() == 4
    assert "experimentell" in row.offbeat_mode.accessibleName()
    assert "offbeat_mode" not in row.settings()
    assert row.toggle.text() == "Filter ▾"
    for value in (None, "unknown", 1, [], {}):
        row.restore_offbeat_mode("strict")
        row.restore_offbeat_mode(value)
        assert row.offbeat_mode.currentData() == "off"


@pytest.mark.parametrize("mode", ["show", "strict", "mixed"])
def test_mode_survives_folder_scan_without_editing_existing_filters(qtbot, mode):
    row = TrackFilterRow()
    qtbot.addWidget(row)
    row.set_tracks(LIBRARY)
    row._buttons["Psytrance"].click()
    row.bpm_from.setValue(134)
    row.bpm_values.setText("140")
    before = row.settings()
    row.restore_offbeat_mode(mode)
    assert row.settings() == {**before, "offbeat_mode": mode}
    assert "Offbeat" in row.toggle.text()
    assert row.offbeat_mode.currentText() in row.toggle.toolTip()
    row.set_loading()
    row.set_tracks(LIBRARY)
    assert row.settings() == {**before, "offbeat_mode": mode}
    row.offbeat_mode.setCurrentIndex(0)
    assert row.settings() == before
    assert "Offbeat" not in row.toggle.text()


def test_mode_remains_accessible_in_small_window(qtbot, monkeypatch, tmp_path):
    from tests.test_gui_einbau import _window

    window = _window(qtbot, monkeypatch, tmp_path)
    window.resize(740, 560)
    panel = window.library_panel
    row = panel.track_filter
    row.set_tracks(LIBRARY)
    row._buttons["Psytrance"].click()
    row.bpm_from.setValue(134)
    row.restore_offbeat_mode("mixed")
    panel.settings_toggle.click()
    row.toggle.click()
    qtbot.waitUntil(lambda: panel.layout().spacing() == 0)
    assert (window.width(), window.height()) == (740, 560)
    for widget in (row.offbeat_mode, row.offbeat_results, *row._buttons.values()):
        assert widget.isVisible()
        assert widget.height() >= widget.fontMetrics().height() + 6
        assert window.rect().contains(widget.mapTo(window, widget.rect().bottomRight()))
    assert row.offbeat_mode.width() > row.offbeat_mode.fontMetrics().horizontalAdvance(
        row.offbeat_mode.currentText()
    ) + 20


def test_results_omit_unmeasured_tracks_and_survive_only_same_folder(qtbot):
    row = TrackFilterRow()
    qtbot.addWidget(row)
    row.show()
    row.restore_offbeat_mode("strict")
    assert not row.offbeat_results.isEnabled()
    tracks = [
        SimpleNamespace(title="A", artist="X", bpm=134.0, _offbeat_result=("unknown", ())),
        SimpleNamespace(title="B", artist="Y", bpm=137.0, _offbeat_result=("mixed", ("010", "011", "111"))),
        SimpleNamespace(title="C"),
    ]
    row.set_offbeat_results(tracks)
    row.offbeat_results.click()
    dialog = row._offbeat_dialog
    assert dialog.isVisible() and not dialog.isModal()
    table = dialog.table
    assert table.rowCount() == 2
    values = {tuple(table.item(i, j).text() for j in range(7)) for i in range(2)}
    assert ("X", "A", "134", "Unklar", "–", "–", "–") in values
    assert ("Y", "B", "137", "Gemischt", "Offbeat", "Doppel", "Rolling") in values
    row.restore_offbeat_mode("off")
    assert not dialog.isVisible()
    assert not row.offbeat_results.isEnabled()
    row.restore_offbeat_mode("mixed")
    row.offbeat_results.click()
    assert row._offbeat_dialog is dialog and dialog.isVisible()
    row.set_loading()
    assert not dialog.isVisible()
    assert not row.offbeat_results.isEnabled()
    assert not row._offbeat_tracks


@pytest.mark.parametrize("mode", ["off", "show", "strict", "mixed"])
def test_mode_survives_restart(qtbot, monkeypatch, tmp_path, mode):
    from tests.test_gui_einbau import _window

    window = _window(qtbot, monkeypatch, tmp_path)
    row = window.library_panel.track_filter
    row.restore_offbeat_mode("strict")
    row.restore_offbeat_mode(mode)
    assert window._save_ui_settings()
    window.close()
    restarted = _window(qtbot, monkeypatch, tmp_path)
    restored = restarted.library_panel.track_filter
    assert restored.offbeat_mode.currentData() == mode
    assert not restored.offbeat_results.isEnabled()
