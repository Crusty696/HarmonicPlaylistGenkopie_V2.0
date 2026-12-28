"""Eine Vorschauablehnung gilt für das Zeittripel und die beiden Quellen."""

from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt

import main
from hpg_core import candidate_choices, render_selection_worker
from hpg_core.render_selection import render_with_reserve
from hpg_core.transition_renderer import TransitionLoudnessError
from tests.test_collection_main_integration import window
from tests.test_leitung8_t15r import _vier_titel
from tests.test_leitung11_t15h import _table
from tests.test_leitung_t15k import Renderer


def _timing(candidate):
    return candidate.t_out, candidate.t_in, candidate.overlap_sec


@pytest.mark.parametrize("changed", [False, True], ids=["same_sources", "changed_source"])
def test_preview_rejection_after_neighbor_choice(window, qtbot, tmp_path, monkeypatch, changed):
    base, _ = _vier_titel(tmp_path, "bpm_a")
    edge = base.boundaries[1]
    assert edge.selected.blend_bars == 16
    rejected = _timing(edge.selected)
    longer = _timing(next(c for c in edge.snapshots if c.blend_bars == 32))
    assert longer[:2] == rejected[:2] and longer[2] != rejected[2]
    monkeypatch.setattr(render_selection_worker, "RenderSelectionWorker", Renderer)
    installed = Mock()
    monkeypatch.setattr(main.MixTipsPanel, "_show_ram_preview", installed)
    save = Mock()
    monkeypatch.setattr(candidate_choices, "merke", save)
    window.library_panel.verify_audio_box.setChecked(False)
    window._publish_with_settings(base, {"verify_audio": False})
    window.show()
    original = window.mix_tips_panel
    signature = original._preview_source_signature(1)
    assert signature is not None

    def preview(spec, sources):
        if spec["crossfade_sec"] == rejected[2]:
            raise TransitionLoudnessError("B → C mit 16 Takten abgelehnt")
        return b"synthetic"

    _table(window, 1, qtbot)
    original._request_preview(1)
    worker = original._render_worker
    assert worker.base_result is base and worker.index == 1
    worker.selection = render_with_reserve(worker.base_result, worker.index, [], lambda: None,
                                           render=preview, preserve_neighbors=True)
    worker.running = False
    worker.finished.emit()
    installed.assert_called_once()
    save.assert_not_called()
    panel = window.mix_tips_panel
    assert panel is not original and panel._preview_source_signature(1) == signature
    reserve = window.current_generation_result.boundaries[1]
    assert reserve.selected.blend_bars == 8
    assert [_timing(c) for c in reserve.snapshots if c.key in panel.failed_checks(1)] == [rejected]

    if changed:
        (tmp_path / "C.wav").write_bytes(b"changed synthetic source")
    current = panel._preview_source_signature(1)
    assert current is not None and (current != signature) == changed
    table = _table(window, 0, qtbot)
    table.selectRow(next(i for i in range(table.rowCount()) if table.item(i, 3).text() == "32 Takte"))
    button = panel._candidate_buttons[0]
    assert button.isVisible() and button.isEnabled()
    button.click()
    qtbot.waitUntil(lambda: window._verified_edit_worker is None)
    save.assert_called_once()
    after = window.current_generation_result
    assert [e.selected.blend_bars for e in after.boundaries] == [32, 8, 16]
    table = _table(window, 1, qtbot)
    snapshots = after.boundaries[1].snapshots
    keys = [window._tuple_key(table.item(i, 0).data(Qt.ItemDataRole.UserRole))
            for i in range(table.rowCount())]
    assert keys == [c.key for c in snapshots]
    offered = {_timing(c) for c in snapshots}
    assert offered == {_timing(c) for c in after.recommendations[1].candidates}
    assert longer in offered
    # Sichtbar und wählbar bleibt er immer, gekennzeichnet nur bei gleichen Quellen.
    assert rejected in offered
    failed = [_timing(c) for c in snapshots if c.key in panel.failed_checks(1)]
    assert failed == ([] if changed else [rejected])
