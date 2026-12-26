"""Quellengebundene Varianten bei manueller Wahl, Vorschau und Verschieben."""
from contextlib import contextmanager
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt

import main
from hpg_core import candidate_choices, render_selection_worker, verified_playlist
from hpg_core.playlist import _candidate_timing
from hpg_core.render_selection import render_with_reserve
from hpg_core.render_selection_worker import RenderSelectionWorker
from hpg_core.transition_renderer import TransitionRejectedError
from tests.test_collection_main_integration import window
from tests.test_leitung8_t15r import _vier_titel
from tests.test_leitung17_t15r import _synthetic_session
from tests.test_leitung_t15k import Renderer


def _mark(window, index, timing):
    panel = window.mix_tips_panel
    panel._ensure_card(index)
    edge = window.current_generation_result.boundaries[index]
    target = next(c for c in edge.snapshots if _candidate_timing(c) == timing)
    table = panel._kandidaten_tabellen[index]
    row = next(i for i in range(table.rowCount())
               if window._tuple_key(table.item(i, 0).data(Qt.ItemDataRole.UserRole)) == target.key)
    table.selectRow(row)
    assert table.item(row, 0).isSelected()
    return panel._candidate_buttons[index]


@pytest.fixture
def shown(window, tmp_path, monkeypatch):
    base, _ = _vier_titel(tmp_path, "bpm_a")
    window.library_panel.verify_audio_box.setChecked(True)
    window._publish_with_settings(base, {"verify_audio": False})
    save = Mock()
    monkeypatch.setattr(candidate_choices, "merke", save)
    monkeypatch.setattr(render_selection_worker, "RenderSelectionWorker", Renderer)
    monkeypatch.setattr(main.MixTipsPanel, "_show_ram_preview", Mock())
    return window, base, save


def _reject(window, qtbot, monkeypatch, index, target=None):
    @contextmanager
    def reject(enabled, cancel_check):
        with _synthetic_session(enabled, cancel_check) as success:
            def render(spec, destination):
                if spec.track_a_path == base.tracks[index].filePath:
                    raise TransitionRejectedError("Variante abgelehnt")
                return success(spec, destination)
            yield render

    base = window.current_generation_result
    if target is None:
        target = next(c for c in base.boundaries[index].snapshots if c.blend_bars == 32)
    timing = _candidate_timing(target)
    with monkeypatch.context() as patch:
        patch.setattr(verified_playlist, "_render_session", reject)
        button = _mark(window, index, timing)
        assert button.isEnabled()
        button.click()
        qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=10000)
    assert window.current_generation_result is base
    assert not _mark(window, index, timing).isEnabled(), window.status_bar.status_label.text()
    return timing


@pytest.mark.parametrize("verify,changed", [(False, False), (True, False), (False, True)])
def test_manual_rejection_after_other_choice(shown, qtbot, monkeypatch, tmp_path, verify, changed):
    window, base, save = shown
    timing = _reject(window, qtbot, monkeypatch, 1)
    if changed:
        (tmp_path / "C.wav").write_bytes(b"replacement")
    monkeypatch.setattr(verified_playlist, "_render_session", _synthetic_session)
    window.library_panel.verify_audio_box.setChecked(verify)
    other = next(c for c in base.boundaries[0].snapshots if c.blend_bars == 32)
    button = _mark(window, 0, _candidate_timing(other))
    assert button.isEnabled()
    button.click()
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=10000)
    save.assert_called_once()
    after = window.current_generation_result
    assert after.boundaries[0].selected.blend_bars == 32
    assert after.boundaries[1].selected.blend_bars == 16
    assert _mark(window, 1, timing).isEnabled() is changed


@pytest.mark.parametrize("verify,stale", [(False, False), (True, False), (True, True)])
def test_reserve_rejection_moves_with_occurrences(shown, qtbot, monkeypatch, verify, stale):
    window, base, save = shown
    window.library_panel.verify_audio_box.setChecked(verify)
    rejected = _candidate_timing(base.boundaries[1].selected)

    def render(spec, sources):
        if spec["crossfade_sec"] == rejected[2]:
            raise TransitionRejectedError("16 Takte abgelehnt")
        return b"synthetic"

    panel = window.mix_tips_panel
    panel._request_preview(1)
    worker = panel._render_worker
    worker.selection = render_with_reserve(base, 1, [], lambda: None, render=render,
                                           preserve_neighbors=True)
    worker.running = False
    worker.finished.emit()
    assert window.current_generation_result.boundaries[1].selected.blend_bars == 8
    monkeypatch.setattr(verified_playlist, "_render_session", _synthetic_session)
    order = tuple(base.occurrences[i].occurrence_id for i in (1, 2, 3, 0))
    if verify:
        window._set_export_enabled(False, ranking_stale=stale)
    window._on_playlist_reordered(order)
    edit = window._verified_edit_worker
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=10000)
    after = window.current_generation_result
    assert tuple(o.occurrence_id for o in after.occurrences) == order, window.status_bar.status_label.text()
    assert after.boundaries[0].selected.blend_bars == 8
    assert rejected not in {_candidate_timing(c) for c in after.boundaries[0].snapshots}
    assert after.boundaries[0].snapshots == after.recommendations[0].candidates
    assert after.graph_stats.candidate_snapshots == sum(len(e.snapshots) for e in after.boundaries)
    assert after.candidate_choice_snapshot_dict() == base.candidate_choice_snapshot_dict()
    if verify:
        assert rejected in {_candidate_timing(c) for c in edit.result.boundaries[0].snapshots}
        assert window._export_blocked is stale
    save.assert_not_called()


@pytest.mark.parametrize("verify", [False, True], ids=["plan", "verified"])
def test_reorder_uses_third_option_when_previous_entry_conflicts(
        window, tmp_path, qtbot, monkeypatch, verify):
    from hpg_core.candidate_path import _candidate_link_consistent
    from hpg_core.playlist import _build_generation_result, rebuild_result_for_order
    from tests.test_pair_candidates import _grid, _track_mit_kandidaten, _voll
    from tests.test_transition_repair import make_set

    def track(name, entries):
        path = tmp_path / f"{name}.wav"
        path.write_bytes(name.encode())
        return _track_mit_kandidaten(str(path), ins=[_voll(round(n * _grid(), 3)) for n in entries],
                                     outs=[_voll(round(6 * _grid(), 3))])

    # C/A/B erlaubt den späten Einstieg in B. Bei A/B/C muss B früher beginnen.
    a, b, c = track("A", [3]), track("B", [3, 5]), track("C", [3])
    initial = make_set(c, a, b)
    late = max(initial.boundaries[1].snapshots, key=lambda item: item.t_in)
    base = _build_generation_result(
        run_id=initial.run_id, mode=initial.mode, occurrences=initial.occurrences,
        input_tracks=3, invalid_bpm_excluded=0, bpm_tolerance=initial.bpm_tolerance,
        context=initial.scoring_context_dict(), choice_snapshot={}, preferred={1: late})
    order = tuple(item.occurrence_id for item in base.occurrences[1:] + base.occurrences[:1])
    fresh = rebuild_result_for_order(base, order)
    first, second = fresh.boundaries
    assert first.selected.t_in < late.t_in
    assert not _candidate_link_consistent(late, second.selected, b)
    alternatives = [item for item in first.snapshots if _candidate_timing(item) != _candidate_timing(first.selected)
                    and _candidate_link_consistent(item, second.selected, b)]
    assert alternatives
    window._publish_with_settings(base, {"verify_audio": False})
    window.library_panel.verify_audio_box.setChecked(True)
    rejected = _reject(window, qtbot, monkeypatch, 1, first.selected)
    window.library_panel.verify_audio_box.setChecked(verify)
    monkeypatch.setattr(verified_playlist, "_render_session", _synthetic_session)
    monkeypatch.setattr(main, "get_error_reporter", Mock())
    window._on_playlist_reordered(order)
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=10000)
    result = window.current_generation_result
    assert tuple(item.occurrence_id for item in result.occurrences) == order, window.status_bar.status_label.text()
    assert result.path_stats.planned == 2
    assert _candidate_timing(result.boundaries[0].selected) in {_candidate_timing(c) for c in alternatives}
    if not verify:
        assert result.boundaries[0].snapshots == first.snapshots
    if rejected in {_candidate_timing(c) for c in result.boundaries[0].snapshots}:
        assert not _mark(window, 0, rejected).isEnabled()


def test_last_rejected_offer_updates_unplanned_counts(shown):
    from dataclasses import replace
    from hpg_core.render_selection import without_rejected_previews

    _, result, _ = shown
    edge = result.boundaries[0]
    rec = replace(edge.recommendation, plan=None, active_candidate_key=None)
    edge = replace(edge, recommendation=rec, selected=None)
    result = replace(result, boundaries=(edge, *result.boundaries[1:]),
                     recommendations=(rec, *result.recommendations[1:]))
    filtered = without_rejected_previews(result, {0: {_candidate_timing(c) for c in edge.snapshots}})
    assert not filtered.boundaries[0].snapshots and not filtered.recommendations[0].candidates
    assert filtered.graph_stats.boundaries_with_candidates == filtered.path_stats.with_candidates == 2
    assert filtered.graph_stats.boundaries_without_candidates == 1


@pytest.mark.parametrize("changed", [False, True])
def test_preview_worker_rechecks_manual_rejection_at_render(shown, qtbot, monkeypatch, tmp_path, changed):
    from hpg_core import render_selection
    from tests.test_paket1_hoertest import _wav

    window, base, _ = shown
    rejected = _reject(window, qtbot, monkeypatch, 1)
    worker = RenderSelectionWorker(base, 1, window.mix_tips_panel)
    if changed:
        (tmp_path / "C.wav").write_bytes(b"replacement")
    attempted = []

    def render(spec, sources):
        timing = (spec["mix_out_sec"], spec["mix_in_sec"], spec["crossfade_sec"])
        attempted.append(timing)
        if timing != rejected:
            raise TransitionRejectedError("Andere Variante verworfen")
        return _wav()

    monkeypatch.setattr(render_selection, "render_with_reserve",
                        lambda *args, **kwargs: render_with_reserve(*args, render=render, **kwargs))
    # Den echten Kindaufruf im Testprozess ausführen.
    ctx, receiver, sender, process = Mock(), Mock(), Mock(), Mock()
    ctx.Pipe.return_value = receiver, sender
    ctx.Process.return_value = process
    process.is_alive.return_value = False
    process.exitcode = 0

    def start():
        job = ctx.Process.call_args.kwargs
        job["target"](*job["args"], **job["kwargs"])
        receiver.recv.return_value = sender.send.call_args.args[0]

    process.start.side_effect = start
    monkeypatch.setattr(render_selection_worker.multiprocessing, "get_context", lambda _: ctx)
    errors = []
    worker.clip_error.connect(lambda i, message: errors.append(message))
    worker.run()
    assert attempted, errors
    assert (rejected in attempted) is changed
    assert (worker.selection is not None) is changed, errors
    assert bool(errors) is not changed
