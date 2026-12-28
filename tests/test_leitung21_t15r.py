"""Eine Wahl von Hand gilt auch ohne bestandene Prüfung, technische Fehler nicht."""

from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt

from hpg_core import candidate_choices, verified_playlist
from hpg_core.playlist import _candidate_timing
from hpg_core.transition_renderer import TransitionRejectedError
from tests.test_collection_main_integration import window
from tests.test_leitung17_t15r import _synthetic_session
from tests.test_pair_candidates import _grid, _track_mit_kandidaten, _voll
from tests.test_transition_repair import make_set


@pytest.mark.parametrize("case", [
    "abgelehnt", "tausch_a", "tausch_b", "waehrend_render", "nachbar", "io", "abbruch",
])
def test_wahl_gilt_trotz_pruefung_aber_nicht_bei_technischem_fehler(window, qtbot, tmp_path, monkeypatch, case):
    tracks = []
    for name in "ABC":
        path = tmp_path / f"{name}.wav"
        path.write_bytes(name.encode("ascii"))
        tracks.append(_track_mit_kandidaten(
            str(path), ins=[_voll(round(i * _grid(), 3)) for i in (3, 4)],
            outs=[_voll(round(7 * _grid(), 3))]))
    base = make_set(*tracks)
    edge = base.boundaries[0]
    active = edge.selected
    target = next(c for c in edge.snapshots
                  if c.t_in != active.t_in and c.blend_bars != active.blend_bars)
    plans = tuple(rec.plan for rec in base.recommendations)
    attempts = []

    @contextmanager
    def session(enabled, cancel_check):
        with _synthetic_session(enabled, cancel_check) as success:
            def render(spec, destination):
                attempts.append(spec)
                if (spec.track_a_path == tracks[0].filePath) is (case == "nachbar"):
                    return success(spec, destination)
                if case == "io":
                    raise OSError("Quelle momentan nicht lesbar")
                if case == "waehrend_render":
                    Path(spec.track_b_path).write_bytes(b"Quelle beim Rendern ersetzt")
                raise TransitionRejectedError("Mixfenster abgelehnt")
            yield render

    monkeypatch.setattr(verified_playlist, "_render_session", session)
    save = Mock()
    monkeypatch.setattr(candidate_choices, "merke", save)
    window._publish_with_settings(base, {"verify_audio": True})
    panel = window.mix_tips_panel
    panel._ensure_card(0)
    table = panel._kandidaten_tabellen[0]
    button = panel._candidate_buttons[0]

    def mark(candidate):
        row = next(i for i in range(table.rowCount())
                   if window._tuple_key(table.item(i, 0).data(Qt.ItemDataRole.UserRole)) == candidate.key)
        table.selectRow(row)
        assert table.item(row, 0).isSelected()
        return button.isEnabled()

    assert mark(target)
    button.click()
    worker = window._verified_edit_worker
    assert worker.wait(10000) and worker.isFinished()
    accepted = case in ("abgelehnt", "tausch_a", "tausch_b", "nachbar")
    assert (worker.result is not None) is (accepted or case == "abbruch") and attempts
    first = attempts[0]
    assert (first.mix_out_sec, first.mix_in_sec, first.crossfade_sec) == (
        target.t_out, target.t_in, target.overlap_sec)
    if case == "abbruch":
        window.cancel_analysis()
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=5000)
    assert not window._run_is_active()
    if accepted:
        panel = window.mix_tips_panel
        assert _candidate_timing(window.current_generation_result.boundaries[0].selected) == _candidate_timing(target)
        failed = int(case == "nachbar")  # Auch ein Nachbar ohne bestandenen Plan hält die Wahl nicht auf.
        assert panel.active_failure(failed) == "Mixfenster abgelehnt" and panel.active_failure(1 - failed) is None
        assert f"Übergang {failed + 1}→{failed + 2}: Mixfenster abgelehnt" in window.status_bar.status_label.text()
        save.assert_called_once()
        if case.startswith("tausch"):
            Path(tracks[int(case == "tausch_b")].filePath).write_bytes(b"neue lesbare Quelle am selben Ort")
            assert panel.active_failure(0) is None
        return
    assert window.mix_tips_panel is panel and panel._kandidaten_tabellen[0] is table
    assert window._tuple_key(panel._marked_candidate(table)) == active.key
    assert not button.isEnabled()
    assert mark(target)
    assert window.current_generation_result is base
    assert tuple(rec.plan for rec in window.playlist_panel.transition_recommendations) == plans
    assert panel._generation_result.boundaries[0].selected == active
    save.assert_not_called()
