"""Nach abgelehntem Mehrfach-Drag weiterhin genau B und C austauschen."""

from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtWidgets import QTableWidgetSelectionRange

from hpg_core import verified_playlist
from hpg_core.ui import playlist_table
from hpg_core.ui.playlist_columns import PlaylistColumn
from tests.fixtures.track_factories import make_track
from tests.test_collection_main_integration import window
from tests.test_leitung17_t15r import _synthetic_session
from tests.test_transition_repair import make_set


@pytest.mark.gui
@pytest.mark.parametrize("stop", ["quellwechsel", "abbruch"])
def test_drag_bc_preserves_replace_positions(window, qtbot, tmp_path, monkeypatch, stop):
    tracks = []
    for name in "ABCD":
        path = tmp_path / f"{name}.wav"
        path.write_bytes(name.encode("ascii"))
        tracks.append(make_track(filePath=str(path), fileName=name, title=name, bpm=126.))
    base = make_set(*tracks)
    window._publish_with_settings(base, {"verify_audio": True})
    window.library_panel.verify_audio_box.setChecked(True)
    monkeypatch.setattr(verified_playlist, "_render_session", _synthetic_session)
    request = Mock()
    monkeypatch.setattr(window, "_on_transition_repair_requested", request)
    table = window.playlist_panel.table
    table.setCurrentCell(2, PlaylistColumn.TITLE)
    table.setRangeSelected(QTableWidgetSelectionRange(1, 0, 2, table.columnCount() - 1), True)
    assert sorted(i.row() for i in table.selectionModel().selectedRows()) == [1, 2]

    # Nur den nativen Drag-Loop ersetzen. Drop, moveRows und Tabellenwechsel sind echt.
    moved = Mock()
    table.model().rowsMoved.connect(moved)
    event = Mock()
    event.source.return_value = table
    event.position.return_value = QPointF(2, 2)
    drag = Mock()
    drag.exec.side_effect = lambda actions: table.dropEvent(event)
    monkeypatch.setattr(playlist_table, "QDrag", lambda source: drag)
    table.startDrag(Qt.DropAction.MoveAction)
    event.accept.assert_called_once()
    moved.assert_called_once()
    _, first, last, _, destination = moved.call_args.args
    assert (first, last, destination) == (1, 2, 0)

    worker = window._verified_edit_worker
    assert worker.wait(10000) and worker.result is not None
    assert [t.fileName for t in worker.result.tracks] == list("BCAD")
    assert window._verified_edit_worker is worker
    if stop == "quellwechsel":
        (tmp_path / "D.wav").write_bytes(b"changed after verification")
    else:
        window.library_panel.start_button.click()
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=5000)
    assert window.current_generation_result is base
    assert not window._run_is_active()
    panel = window.playlist_panel
    assert panel.replace_button.isEnabled()
    panel.replace_button.click()
    request.assert_called_once_with((1, 2), "positions")
    assert panel.table.currentRow() == 2
    assert [panel.table.item(i, PlaylistColumn.TITLE).data(Qt.ItemDataRole.UserRole)
            for i in range(4)] == [o.occurrence_id for o in base.occurrences]
