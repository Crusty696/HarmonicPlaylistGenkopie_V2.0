"""Nur einen nachweislich abgelehnten Mixpunkt derselben Quellen sperren."""

from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt

from hpg_core import candidate_choices, verified_playlist
from hpg_core.transition_renderer import TransitionRejectedError, _source_state
from tests.test_collection_main_integration import window
from tests.test_leitung17_t15r import _synthetic_session
from tests.test_pair_candidates import _grid, _track_mit_kandidaten, _voll
from tests.test_transition_repair import make_set


@pytest.mark.parametrize("case", [
    "abgelehnt", "tausch_a", "tausch_b", "waehrend_render", "vor_zustellung",
    "unbekannt_a", "unbekannt_b", "nachbar", "io", "abbruch",
])
def test_manuelle_ablehnung_nur_fuer_diese_variante(window, qtbot, tmp_path, monkeypatch, case):
    tracks = []
    for name in "ABC":
        path = tmp_path / f"{name}.wav"
        if case != "unbekannt_" + name.lower():
            path.write_bytes(name.encode("ascii"))
        tracks.append(_track_mit_kandidaten(
            str(path), ins=[_voll(round(i * _grid(), 3)) for i in (3, 4)],
            outs=[_voll(round(7 * _grid(), 3))]))
    base = make_set(*tracks)
    edge = base.boundaries[0]
    active = edge.selected
    target = next(c for c in edge.snapshots
                  if c.t_in != active.t_in and c.blend_bars != active.blend_bars)
    other_length = next(c for c in edge.snapshots if c.t_in == target.t_in
                        and c.t_out == target.t_out and c.blend_bars != target.blend_bars)
    other_point = next(c for c in edge.snapshots if c.t_in != target.t_in
                       and c.blend_bars == target.blend_bars)
    plans = tuple(rec.plan for rec in base.recommendations)
    sources = tuple(_source_state(t.filePath) for t in tracks[:2])
    assert [s is None for s in sources] == [case == "unbekannt_a", case == "unbekannt_b"]
    attempts = []

    @contextmanager
    def session(enabled, cancel_check):
        with _synthetic_session(enabled, cancel_check) as success:
            def render(spec, destination):
                attempts.append(spec)
                if case == "nachbar" and spec.track_a_path == tracks[0].filePath:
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
    assert worker.result is None and attempts
    first = attempts[0]
    assert (first.mix_out_sec, first.mix_in_sec, first.crossfade_sec) == (
        target.t_out, target.t_in, target.overlap_sec)
    assert attempts[-1].track_a_path == tracks[int(case == "nachbar")].filePath
    if case == "abbruch":
        window.cancel_analysis()
    if case == "vor_zustellung":
        Path(tracks[0].filePath).write_bytes(b"Quelle nach Worker-Ende ersetzt")
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=5000)
    assert not window._run_is_active()
    assert window.mix_tips_panel is panel and panel._kandidaten_tabellen[0] is table
    assert window._tuple_key(panel._marked_candidate(table)) == active.key
    assert not button.isEnabled()
    assert mark(other_length)
    assert mark(other_point)
    blocked = not mark(target)
    if case in ("tausch_a", "tausch_b"):
        side = int(case == "tausch_b")
        path = Path(tracks[side].filePath)
        path.write_bytes(b"neue lesbare Quelle am selben Ort")
        assert _source_state(path) != sources[side]
        assert mark(other_length)
        assert mark(target)
    assert window.current_generation_result is base
    assert tuple(rec.plan for rec in window.playlist_panel.transition_recommendations) == plans
    assert panel._generation_result.boundaries[0].selected == active
    save.assert_not_called()
    assert blocked is (case in ("abgelehnt", "tausch_a", "tausch_b"))
