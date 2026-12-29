"""Manuelle Nachbarwahl nach Wiederöffnen einer erfolgreichen Kurzreserve."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QMessageBox

import main
from hpg_core import candidate_choices, playlist
from hpg_core.render_selection import render_with_reserve
from hpg_core.saved_set import save_result
from hpg_core.transition_renderer import TransitionLoudnessError
from tests.test_collection_main_integration import window
from tests.test_leitung8_t15r import _vier_titel
from tests.test_pair_candidates import _grid, _track_mit_kandidaten, _voll
from tests.test_transition_repair import _render_only, make_set


@pytest.mark.parametrize("verify", [False, True], ids=["ungeprueft", "geprueft"])
def test_nachbarwahl_nach_oeffnen_behaelt_kurzreserve(window, qtbot, tmp_path, monkeypatch, verify):
    base, _ = _vier_titel(tmp_path, "bpm_a")
    # Synthetische Messfelder für das serialisierbare Setformat.
    for track in base.tracks:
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
    rejected = set()
    short = 8 * 240 / base.tracks[1].bpm

    def preview(spec, sources):
        if spec["crossfade_sec"] > short + 1e-6:
            rejected.add(round(spec["crossfade_sec"] * base.tracks[1].bpm / 240))
            raise TransitionLoudnessError("B→C nur mit kurzer Blende spielbar")
        return b"ok"

    reserved = render_with_reserve(base, 1, [], lambda: None, render=preview,
                                   preserve_neighbors=True).playlist
    assert 16 in rejected
    path = tmp_path / "reserve.hpgset"
    save_result(path, reserved)
    window.library_panel.verify_audio_box.setChecked(verify)
    monkeypatch.setattr(QMessageBox, "warning", lambda _, title, message: pytest.fail(message))
    window.open_saved_set(str(path))
    before = window.current_generation_result
    assert [edge.selected.blend_bars for edge in before.boundaries] == [16, 8, 16]
    assert window._requires_audio_verification() is verify
    rendered = _render_only(monkeypatch, lambda spec: Path(spec.track_a_path).stem != "B"
                            or spec.crossfade_sec <= short + 1e-6)
    save = Mock()
    monkeypatch.setattr(candidate_choices, "merke", save)
    panel = window.mix_tips_panel
    panel._ensure_card(0)
    table = panel._kandidaten_tabellen[0]
    table.selectRow(next(i for i in range(table.rowCount()) if table.item(i, 4).text() == "32 Takte"))
    assert panel._candidate_buttons[0].isEnabled()
    panel._candidate_buttons[0].click()
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=5000)
    after = window.current_generation_result
    assert after is not before, window.status_bar.status_label.text()
    save.assert_called_once()
    assert save.call_args.kwargs["blend_bars"] == 32
    assert [Path(spec.track_a_path).stem for spec in rendered] == (["A", "B", "C"] if verify else [])
    assert [edge.selected.blend_bars for edge in after.boundaries] == [32, 8, 16]
    assert [rec.plan for rec in after.recommendations[1:]] == [rec.plan for rec in before.recommendations[1:]]


@pytest.mark.parametrize("rollback", [False, True], ids=["uebernahme", "rollback"])
@pytest.mark.parametrize("late", [False, True], ids=["passend", "ausweichplan"])
def test_nachbarplan_nur_bei_zeitkonflikt_freigeben(window, tmp_path, monkeypatch, late, rollback):
    # Einstieg bei Phrase 5 lässt bis zum Ausstieg bei 6 nur eine Phrase.
    entry, later, exit_time, alternate = [round(n * _grid(), 3) for n in (3, 5, 6, 8)]
    tracks = [
        _track_mit_kandidaten(str(tmp_path / "A.wav"), outs=[_voll(exit_time)]),
        _track_mit_kandidaten(str(tmp_path / "B.wav"), ins=[_voll(entry), _voll(later)],
                              outs=[_voll(exit_time), _voll(alternate)]),
        _track_mit_kandidaten(str(tmp_path / "C.wav"), ins=[_voll(entry)]),
    ]
    normal = make_set(*tracks)
    first, second = normal.boundaries
    pinned = {
        0: next(c for c in first.snapshots if c.t_in == entry and c.blend_bars == 16),
        1: next(c for c in second.snapshots if c.t_out == exit_time and c.blend_bars == 16),
    }
    base = playlist._build_generation_result(
        run_id=normal.run_id, mode=normal.mode, occurrences=normal.occurrences,
        input_tracks=3, invalid_bpm_excluded=0, bpm_tolerance=normal.bpm_tolerance,
        context=normal.scoring_context_dict(), choice_snapshot={}, preferred=pinned)
    assert base.path_stats.planned == 2
    requested = next(c for c in base.boundaries[0].snapshots
                     if c.t_in == (later if late else entry) and c.blend_bars == 32)
    window.library_panel.verify_audio_box.setChecked(False)
    window._publish_with_settings(base, {"verify_audio": False})
    rebuild = Mock(wraps=playlist.rebuild_result_for_order)
    monkeypatch.setattr(playlist, "rebuild_result_for_order", rebuild)
    save, restore = Mock(), Mock()
    monkeypatch.setattr(candidate_choices, "merke", save)
    monkeypatch.setattr(candidate_choices, "stelle_wieder_her", restore)
    if rollback:
        monkeypatch.setattr(main, "get_error_reporter", Mock())
        monkeypatch.setattr(window, "_publiziere_generation_result",
                            Mock(side_effect=RuntimeError("Publikation fehlgeschlagen")))
    window._on_candidate_chosen(0, requested.key)
    assert [call.kwargs.get("reserve_index") for call in rebuild.call_args_list] == (
        [0, None] if late else [0])
    save.assert_called_once()
    if rollback:
        restore.assert_called_once_with(save.return_value)
        assert window.current_generation_result is base
        assert "wiederhergestellt" in window.status_bar.status_label.text()
    else:
        restore.assert_not_called()
        result = window.current_generation_result
        assert result.path_stats.planned == 2
        assert result.boundaries[0].selected.t_in == requested.t_in
        assert result.boundaries[0].selected.blend_bars == 32
        assert result.boundaries[1].selected.t_out == (alternate if late else exit_time)
