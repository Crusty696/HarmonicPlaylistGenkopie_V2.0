"""Sichtbare Rangfolge nach Kurzreserve und manueller Nachbarwahl."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt

from hpg_core import candidate_choices, pair_candidates
from hpg_core.playlist import _build_generation_result
from hpg_core.render_selection import render_with_reserve
from hpg_core.transition_renderer import TransitionLoudnessError
from tests.test_collection_main_integration import window
from tests.test_leitung8_t15r import _vier_titel
from tests.test_transition_repair import _render_only


def _table(window, index, qtbot):
    window._show_transition(index)
    panel = window.mix_tips_panel
    table = panel._kandidaten_tabellen[index]
    panel.scroll.ensureWidgetVisible(table)
    qtbot.waitUntil(lambda: table.isVisible() and not table.visibleRegion().isEmpty())
    assert panel.selected_transition() == index
    return table


def _check_rows(window, index, qtbot):
    table = _table(window, index, qtbot)
    edge = window.current_generation_result.boundaries[index]
    rows = [(table.item(i, 0).text(), table.item(i, 3).text()) for i in range(table.rowCount())]
    keys = [window._tuple_key(table.item(i, 0).data(Qt.ItemDataRole.UserRole))
            for i in range(table.rowCount())]
    assert keys == [c.key for c in edge.snapshots]
    active = keys.index(edge.selected.key)
    marked = [i for i, (label, _) in enumerate(rows) if "✓" in label]
    ranks = [int(label.split()[0]) for label, _ in rows]
    assert (marked, len(set(ranks))) == ([active], len(rows)), rows
    assert table.item(active, 0).isSelected()
    assert rows[active][1] == f"{edge.selected.blend_bars} Takte"
    assert not window.mix_tips_panel._candidate_buttons[index].isEnabled()


@pytest.mark.parametrize("verify", [False, True], ids=["plan", "verified"])
@pytest.mark.parametrize("preference", ["invalid", "none", "long", "short"])
def test_visible_reserve_ranks_after_neighbor_choice(window, qtbot, tmp_path, monkeypatch,
                                                    preference, verify):
    base, choices = _vier_titel(tmp_path, "bpm_a")
    b, c = base.tracks[1:3]
    key = candidate_choices.schluessel(b.filePath, c.filePath)
    if preference == "none":
        del choices[key]
    elif preference in ("long", "short"):
        bars = 32 if preference == "long" else 8
        choices[key].update(bpm_a=b.bpm, blend_bars=bars, overlap_sec=bars * 240 / b.bpm)
    base = _build_generation_result(
        run_id=base.run_id, mode=base.mode, occurrences=base.occurrences,
        input_tracks=4, invalid_bpm_excluded=0, bpm_tolerance=base.bpm_tolerance,
        context=base.scoring_context_dict(), choice_snapshot=choices,
        preferred={edge.index: edge.selected for edge in base.boundaries},
    )
    save = Mock()
    monkeypatch.setattr(candidate_choices, "merke", save)

    def render(spec, sources):
        if spec["crossfade_sec"] > 8 * 240 / b.bpm + 1e-6:
            raise TransitionLoudnessError("Nur die Kurzreserve besteht")
        return b"ok"

    reserve = render_with_reserve(base, 1, [], lambda: None, render=render,
                                  preserve_neighbors=True).playlist
    rendered = _render_only(monkeypatch, lambda spec: Path(spec.track_a_path).stem != "B"
                            or spec.crossfade_sec <= 8 * 240 / b.bpm + 1e-6)
    window.library_panel.verify_audio_box.setChecked(verify)
    window._publish_with_settings(reserve, {"verify_audio": verify})
    window.show()
    assert reserve.boundaries[1].selected.blend_bars == 8
    _check_rows(window, 1, qtbot)
    save.assert_not_called()

    # Die erweiterte Rangliste bleibt Eigentum des Rankings.
    extended = []
    rank = pair_candidates.rank_pair_candidates

    def observe(a, target, **options):
        ranked = rank(a, target, **options)
        if a.filePath == b.filePath and options.get("exhaustive"):
            extended.extend((item, item.rang) for item in ranked if item.blend_bars == 8)
        return ranked

    monkeypatch.setattr(pair_candidates, "rank_pair_candidates", observe)
    table = _table(window, 0, qtbot)
    table.selectRow(next(i for i in range(table.rowCount()) if table.item(i, 3).text() == "32 Takte"))
    button = window.mix_tips_panel._candidate_buttons[0]
    assert button.isVisible() and button.isEnabled()
    button.click()
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=5000)
    assert [Path(spec.track_a_path).stem for spec in rendered] == (["A", "B", "C"] if verify else [])
    save.assert_called_once()
    after = window.current_generation_result
    assert [o.occurrence_id for o in after.occurrences] == [o.occurrence_id for o in base.occurrences]
    assert [edge.selected.blend_bars for edge in after.boundaries] == [32, 8, 16]
    assert after.path_stats.saved_present == len(choices)
    assert after.path_stats.saved_honored == 1 + int(preference == "short")
    assert after.candidate_choice_snapshot_dict().get(key) == choices.get(key)
    _check_rows(window, 1, qtbot)
    if not verify and preference != "short":
        assert extended and all(item.rang == old for item, old in extended)
        edge = after.boundaries[1]
        expected = [32, 16, 8] if preference == "long" else [16, 32, 8]
        assert [item.blend_bars for item in edge.snapshots] == expected
        assert [item.rang for item in edge.snapshots] == [1, 2, 3]
