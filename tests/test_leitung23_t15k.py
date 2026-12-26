"""Ablehnungen gehören zum Set, auch wenn eine Nachbarreserve die Ansicht ersetzt."""
from contextlib import contextmanager
from copy import deepcopy
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt

import main
from hpg_core import candidate_choices, render_selection_worker, verified_playlist
from hpg_core.playlist import _build_generation_result
from hpg_core.render_selection import render_with_reserve
from hpg_core.saved_set import save_result
from hpg_core.transition_renderer import TransitionRejectedError
from tests.test_collection_main_integration import window
from tests.test_leitung8_t15r import _vier_titel
from tests.test_leitung_t15k import Renderer


@pytest.mark.parametrize("other_set", [False, True], ids=["reserve", "other_set"])
def test_rejected_choice_scope_after_panel_change(window, qtbot, tmp_path, monkeypatch, other_set):
    base, _ = _vier_titel(tmp_path, "bpm_a")
    # Dieselben A/B-Quellen im getrennt gespeicherten Set A/B/D.
    if other_set:
        other = _build_generation_result(
            run_id=base.run_id, mode=base.mode, occurrences=base.occurrences[:2] + base.occurrences[3:],
            input_tracks=3, invalid_bpm_excluded=0, bpm_tolerance=base.bpm_tolerance,
            context=base.scoring_context_dict(), choice_snapshot=base.candidate_choice_snapshot_dict(),
            preferred={0: base.boundaries[0].selected})
        assert other.boundaries[0].snapshots == base.boundaries[0].snapshots
        other = deepcopy(other)  # Nur die gespeicherte Fixture für das Setformat ergänzen.
        for track in other.tracks:
            track.bar_position_status = "reference_candidate"
            track.beatgrid_max_phase_error_ms = 1.0
            track.analysis_mode = "librosa_full_or_tail"
            track.phrase_grid.append(track.duration)
            track.phrases = [dict(start_s=a, end_s=b, label="Chorus", mood=1, kind=1, fill=0)
                             for a, b in zip(track.phrase_grid, track.phrase_grid[1:])]
            for point in track.mix_in_candidates + track.mix_out_candidates:
                point.update(provenance="synthetic", confidence=1.0, timbre_fingerprint_lokal=[1.0] * 13)
            for section in track.sections:
                section["start_bar"] = round(section["start_time"] * track.bpm / 240)
                section["end_bar"] = round(section["end_time"] * track.bpm / 240)
        path = tmp_path / "abd.hpgset"
        save_result(path, other)

    @contextmanager
    def reject_choice(enabled, cancel_check):
        def reject(spec, destination):
            raise TransitionRejectedError("A/B abgelehnt")
        yield reject

    save = Mock()
    monkeypatch.setattr(candidate_choices, "merke", save)
    monkeypatch.setattr(verified_playlist, "_render_session", reject_choice)
    monkeypatch.setattr(render_selection_worker, "RenderSelectionWorker", Renderer)
    monkeypatch.setattr(main.QMessageBox, "warning", Mock())
    install = Mock()
    monkeypatch.setattr(main.MixTipsPanel, "_show_ram_preview", install)
    window._publish_with_settings(base, {"verify_audio": True})
    original = window.mix_tips_panel
    signature = original._preview_source_signature(0)
    assert signature is not None
    target = next(c for c in base.boundaries[0].snapshots if c.blend_bars == 32)

    def mark_target(panel):
        panel._ensure_card(0)
        table = panel._kandidaten_tabellen[0]
        row = next(i for i in range(table.rowCount())
                   if window._tuple_key(table.item(i, 0).data(Qt.ItemDataRole.UserRole)) == target.key)
        table.selectRow(row)
        assert table.item(row, 0).isSelected()
        return panel._candidate_buttons[0]

    button = mark_target(original)
    assert button.isEnabled()
    button.click()
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=10000)
    assert window.current_generation_result is base
    assert not mark_target(original).isEnabled(), window.status_bar.status_label.text()

    if other_set:
        window.open_saved_set(str(path))
        assert len(window.current_generation_result.tracks) == 3
    else:
        def preview(spec, sources):
            if spec["crossfade_sec"] > 8 * 240 / base.tracks[1].bpm + 1e-6:
                raise TransitionRejectedError("B/C braucht die kurze Reserve")
            return b"synthetic"

        original._request_preview(1)
        worker = original._render_worker
        assert window.run_state == main.RunState.PREVIEW
        assert not button.isEnabled()
        worker.selection = render_with_reserve(base, 1, [], lambda: None, render=preview,
                                               preserve_neighbors=True)
        worker.running = False
        worker.finished.emit()
        install.assert_called_once()
        assert window.run_state == main.RunState.SUCCESS
        current = window.current_generation_result
        assert current.boundaries[1].selected.blend_bars == 8
        assert current.boundaries[0] == base.boundaries[0]

    panel = window.mix_tips_panel
    assert panel is not original and not window._run_is_active()
    assert panel._preview_source_signature(0) == signature
    assert window.current_generation_result.boundaries[0].selected.key != target.key
    save.assert_not_called()
    assert mark_target(panel).isEnabled() is other_set
