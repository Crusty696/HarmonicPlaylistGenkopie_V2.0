"""Quellengebundene Varianten bei manueller Wahl, Vorschau und Verschieben."""
from contextlib import contextmanager
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt

import main
from hpg_core import candidate_choices, render_selection_worker, verified_playlist
from hpg_core.playlist import _candidate_timing, rebuild_result_for_order
from hpg_core.render_selection import RejectedVariants, render_with_reserve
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


@contextmanager
def _failing_a(path, enabled, cancel_check):
    """Übergänge mit dieser Datei als Deck A bestehen die Audioprüfung nicht."""
    with _synthetic_session(enabled, cancel_check) as success:
        def render(spec, destination):
            if spec.track_a_path == path:
                raise TransitionRejectedError("Variante abgelehnt")
            return success(spec, destination)
        yield render


def _choose_failing(window, qtbot, monkeypatch, index):
    """Eine Wahl von Hand gilt auch ohne bestandene Prüfung, mit sichtbarer Warnung."""
    base = window.current_generation_result
    timing = _candidate_timing(next(c for c in base.boundaries[index].snapshots if c.blend_bars == 32))
    monkeypatch.setattr(verified_playlist, "_render_session",
                        partial(_failing_a, base.tracks[index].filePath))
    button = _mark(window, index, timing)
    assert button.isEnabled()
    button.click()
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=10000)
    after = window.current_generation_result
    status = window.status_bar.status_label.text()
    assert _candidate_timing(after.boundaries[index].selected) == timing, status
    assert f"Übergang {index + 1}→{index + 2}: Variante abgelehnt" in status
    _assert_warned(window, index)
    return timing


def _assert_warned(window, index, warned=True):
    panel = window.mix_tips_panel
    panel._ensure_card(index)
    assert (panel.active_failure(index) is not None) is warned
    assert ("Variante abgelehnt" in panel._candidate_warnings[index].text()) is warned
    active = next(item for r in range(panel._kandidaten_tabellen[index].rowCount())
                  if "✓" in (item := panel._kandidaten_tabellen[index].item(r, 0)).text())
    assert ("Variante abgelehnt" in active.toolTip()) is warned
    label = panel._candidate_warnings[index]
    assert label.wordWrap() and label.isHidden() is not warned
    table = panel._kandidaten_tabellen[index]
    assert any(table.item(r, 0).text().endswith("✓ ⚠") for r in range(table.rowCount())) is warned


def _known_failure(window, index, candidate):
    """Eine frühere Vorschau hat diesen Mixpunkt nicht bestanden."""
    panel = window.mix_tips_panel
    edge = window.current_generation_result.boundaries[index]
    timing = _candidate_timing(candidate)
    panel.set_rejections({main._edge_pair(edge): RejectedVariants(
        panel._preview_source_signature(index), {timing: "Variante abgelehnt"})})
    return timing


@pytest.mark.parametrize("verify,changed", [(False, False), (True, False), (False, True)])
def test_failing_choice_survives_another_choice(shown, qtbot, monkeypatch, tmp_path, verify, changed):
    window, base, save = shown
    _choose_failing(window, qtbot, monkeypatch, 1)
    save.assert_called_once()
    if changed:
        (tmp_path / "C.wav").write_bytes(b"replacement")
    window.library_panel.verify_audio_box.setChecked(verify)
    other = next(c for c in base.boundaries[0].snapshots if c.blend_bars == 32)
    button = _mark(window, 0, _candidate_timing(other))
    assert button.isEnabled()
    button.click()
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=10000)
    assert save.call_count == 2
    after = window.current_generation_result
    assert [e.selected.blend_bars for e in after.boundaries[:2]] == [32, 32]
    _assert_warned(window, 1, warned=not changed)


def test_failing_choice_survives_reordering_and_can_be_replaced(shown, qtbot, monkeypatch):
    window, base, save = shown
    _choose_failing(window, qtbot, monkeypatch, 1)
    order = tuple(base.occurrences[i].occurrence_id for i in (1, 2, 3, 0))
    window._on_playlist_reordered(order)
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=10000)
    after = window.current_generation_result
    status = window.status_bar.status_label.text()
    assert tuple(o.occurrence_id for o in after.occurrences) == order, status
    assert after.boundaries[0].selected.blend_bars == 32
    assert "Übergang 1→2: Variante abgelehnt" in status
    _assert_warned(window, 0)
    monkeypatch.setattr(verified_playlist, "_render_session", _synthetic_session)
    button = _mark(window, 0, _candidate_timing(base.boundaries[1].selected))
    button.click()
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=10000)
    assert window.current_generation_result.boundaries[0].selected.blend_bars == 16
    _assert_warned(window, 0, warned=False)


def test_preview_plays_a_failing_own_choice_instead_of_a_reserve(shown, qtbot, monkeypatch):
    window, _, _ = shown
    _choose_failing(window, qtbot, monkeypatch, 1)
    result = window.current_generation_result
    calls = []

    def render(spec, sources, **options):
        calls.append((spec["crossfade_sec"], spec["strict_beat_sync"], options))
        if spec["strict_beat_sync"]:
            raise TransitionRejectedError("Variante abgelehnt")
        return b"synthetic"

    selected = render_with_reserve(result, 1, [], lambda: None, render=render, preserve_neighbors=True)
    overlap = result.recommendations[1].plan.overlap
    assert calls == [(overlap, True, {}), (overlap, False, {"keep_cue": True})]
    assert selected.playlist is result and selected.audio == b"synthetic"
    assert list(selected.failed_timings) == [_candidate_timing(result.boundaries[1].selected)]


def test_preview_of_an_own_choice_shows_the_warning(shown, monkeypatch):
    window, base, _ = shown
    panel = window.mix_tips_panel
    selected = SimpleNamespace(
        boundary_index=1, playlist=base, audio=b"x", spec=None,
        failed_timings={_candidate_timing(base.boundaries[1].selected): "Variante abgelehnt"})
    panel._ensure_card(1)
    _assert_warned(window, 1, warned=False)
    window._on_render_reserve_ready((base, selected, [.1], 1., (), panel._preview_source_signature(1)))
    assert window.current_generation_result is base
    _assert_warned(window, 1)


@pytest.mark.parametrize("reason,plain", [
    ("Referenz-Kickphase ab 27.429 s nicht messbar (Deck B)", "kein klarer Bass-Schlag"),
    ("Referenz-Kickphase ab 5.256 s über 6 ms (Deck A)", "liegen nicht genau aufeinander"),
    ("Die Blende enthält einen Lautheitsabfall oder eine Spitze über 2 LU.", "Lautheitsabfall"),
])
def test_reason_is_shown_in_plain_words(reason, plain):
    from hpg_core.render_selection import plain_reason
    assert plain in plain_reason(reason)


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
    # Der nicht bestandene Mixpunkt bleibt sichtbar und von Hand wählbar.
    assert _mark(window, 0, rejected).isEnabled()
    table = window.mix_tips_panel._kandidaten_tabellen[0]
    assert sum(table.item(r, 0).text().endswith("⚠") for r in range(table.rowCount())) == 1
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
    rejected = _known_failure(window, 1, first.selected)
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
        assert _mark(window, 0, rejected).isEnabled()


@pytest.mark.parametrize("changed", [False, True])
def test_preview_worker_rechecks_known_failures_at_render(shown, qtbot, monkeypatch, tmp_path, changed):
    from hpg_core import render_selection
    from tests.test_paket1_hoertest import _wav

    window, base, _ = shown
    rejected = _known_failure(window, 1, next(c for c in base.boundaries[1].snapshots if c.blend_bars == 32))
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


def test_choice_is_kept_when_no_neighbour_plan_passes(shown, monkeypatch):
    """Besteht am Nachbarn kein passender Plan, gilt die Wahl trotzdem und der Nachbar wird genannt."""
    _, base, _ = shown
    monkeypatch.setattr(verified_playlist, "_render_session", partial(_failing_a, base.tracks[0].filePath))
    ids = [o.occurrence_id for o in base.occurrences]
    choice = next(c for c in base.boundaries[1].snapshots if c.blend_bars == 32)
    with pytest.raises(ValueError, match="Übergang 1→2"):
        verified_playlist.change_verified_order(base, ids, {})
    a, b = base.tracks[1:3]
    choices = {candidate_choices.schluessel(a.filePath, b.filePath): dict(
        version=2, t_out=choice.t_out, t_in=choice.t_in, blend_bars=32,
        bpm_a=a.bpm, bpm_b=b.bpm, overlap_sec=choice.overlap_sec)}
    result, evidence = verified_playlist.change_verified_order(base, ids, choices, None, (1, choice))
    assert _candidate_timing(result.boundaries[1].selected) == _candidate_timing(choice)
    assert [e.get("rejection") for e in evidence] == ["Variante abgelehnt", None, None]
    assert result.path_stats.planned == 3
    # Der gescheiterte Nachbar bleibt sichtbar, und die Vorschau spielt ihn.
    assert {_candidate_timing(c) for c in base.boundaries[0].snapshots} <= {
        _candidate_timing(c) for c in result.boundaries[0].snapshots}

    def render(spec, sources, keep_cue=False):
        if not keep_cue:
            raise TransitionRejectedError("Variante abgelehnt")
        return b"synthetic"

    selected = render_with_reserve(result, 0, [], lambda: None, render=render, preserve_neighbors=True)
    assert selected.playlist is result
    assert selected.spec.crossfade_sec == result.boundaries[0].selected.overlap_sec
    assert selected.spec.strict_beat_sync is False


def test_unchecked_choice_is_kept_when_the_neighbour_only_has_failed_points(shown):
    _, base, _ = shown
    order = tuple(o.occurrence_id for o in base.occurrences)
    choice = next(c for c in base.boundaries[1].snapshots if c.blend_bars == 32)
    failed = {order[:2]: {_candidate_timing(c): "Variante abgelehnt" for c in base.boundaries[0].snapshots}}
    for reserve_index in (1, None):
        result = rebuild_result_for_order(base, order, {}, fixed_candidate=(1, choice),
                                               reserve_index=reserve_index, rejected_timings=failed)
        assert result.path_stats.planned == 3
        assert _candidate_timing(result.boundaries[1].selected) == _candidate_timing(choice)


def test_known_failure_of_the_neighbour_does_not_move_other_transitions(shown, monkeypatch):
    _, base, _ = shown
    monkeypatch.setattr(verified_playlist, "_render_session", partial(_failing_a, base.tracks[0].filePath))
    ids = tuple(o.occurrence_id for o in base.occurrences)
    choice = next(c for c in base.boundaries[1].snapshots if c.blend_bars == 32)
    failed = {ids[:2]: {_candidate_timing(c): "Variante abgelehnt" for c in base.boundaries[0].snapshots}}
    result, _ = verified_playlist.change_verified_order(base, ids, {}, None, (1, choice), rejected_timings=failed)
    assert result.boundaries[2].selected == base.boundaries[2].selected


def test_reordering_without_an_active_choice_still_needs_a_passing_plan(shown, monkeypatch, tmp_path):
    """Eine gespeicherte, aber nicht aktive Wahl daneben hebt die Prüfung nicht auf."""
    _, base, _ = shown
    _, choices = _vier_titel(tmp_path, "bpm_a")
    monkeypatch.setattr(verified_playlist, "_render_session", partial(_failing_a, base.tracks[1].filePath))
    ids = [o.occurrence_id for o in base.occurrences]
    with pytest.raises(ValueError, match="Audioprüfung nicht bestanden"):
        verified_playlist.change_verified_order(base, [ids[3], *ids[:3]], choices)


def test_almost_silent_choice_is_kept_with_a_warning(shown, monkeypatch):
    import numpy as np
    import soundfile as sf

    _, base, _ = shown

    @contextmanager
    def quiet(enabled, cancel_check):
        with _synthetic_session(enabled, cancel_check) as success:
            def render(spec, destination):
                response = success(spec, destination)
                if spec.track_a_path == base.tracks[1].filePath:
                    sf.write(destination, np.full((256, 2), .005, dtype="float32"), 44100)
                return response
            yield render

    monkeypatch.setattr(verified_playlist, "_render_session", quiet)
    choice = next(c for c in base.boundaries[1].snapshots if c.blend_bars == 32)
    result, evidence = verified_playlist.change_verified_order(
        base, [o.occurrence_id for o in base.occurrences], {}, None, (1, choice))
    assert _candidate_timing(result.boundaries[1].selected) == _candidate_timing(choice)
    assert evidence[1]["rejection"] == "kein gültiges hörbares Audio"
    summary = verified_playlist.audio_evidence_summary(evidence, 3)
    assert not summary["technically_confirmed"] and not summary["fully_confirmed"]


def test_warning_disappears_once_the_same_point_passes(shown, qtbot, monkeypatch):
    window, base, _ = shown
    _choose_failing(window, qtbot, monkeypatch, 0)
    monkeypatch.setattr(verified_playlist, "_render_session", _synthetic_session)
    other = next(c for c in window.current_generation_result.boundaries[2].snapshots if c.blend_bars == 32)
    _mark(window, 2, _candidate_timing(other)).click()
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=10000)
    assert window.current_generation_result.boundaries[2].selected.blend_bars == 32
    _assert_warned(window, 0, warned=False)
    assert "⚠" not in window.status_bar.status_label.text()


def test_source_replaced_after_a_failed_check_stops_the_choice(shown, tmp_path, monkeypatch):
    window, base, save = shown
    monkeypatch.setattr(verified_playlist, "_render_session", partial(_failing_a, base.tracks[0].filePath))
    _mark(window, 0, _candidate_timing(next(c for c in base.boundaries[0].snapshots if c.blend_bars == 32))).click()
    worker = window._verified_edit_worker
    assert worker.wait(10000) and worker.result is not None, worker.error
    (tmp_path / "A.wav").write_bytes(b"replacement")
    from PyQt6.QtWidgets import QApplication
    for _ in range(100):
        QApplication.processEvents()
        if window._verified_edit_worker is None:
            break
    assert window.current_generation_result is base
    save.assert_not_called()


def test_vanished_choice_does_not_lift_the_exclusions_of_other_pairs(shown, tmp_path):
    """Die Wahl B→C verschwindet beim Umsortieren. A→B bleibt für die Automatik gesperrt."""
    _, base, _ = shown
    order = tuple(o.occurrence_id for o in base.occurrences)
    choice = next(c for c in base.boundaries[1].snapshots if c.blend_bars == 32)
    a, b = base.tracks[1:3]
    choices = {candidate_choices.schluessel(a.filePath, b.filePath): dict(
        version=2, t_out=choice.t_out, t_in=choice.t_in, blend_bars=32,
        bpm_a=a.bpm, bpm_b=b.bpm, overlap_sec=choice.overlap_sec)}
    chosen = rebuild_result_for_order(base, order, choices, fixed_candidate=(1, choice))
    assert dict(chosen.boundaries[1].selected.flags)["gespeicherte_wahl"]
    failed = {order[:2]: {_candidate_timing(c): "Variante abgelehnt" for c in chosen.boundaries[0].snapshots}}
    moved = rebuild_result_for_order(chosen, (order[0], order[1], order[3], order[2]), choices, rejected_timings=failed)
    assert moved.boundaries[0].selected is None


def test_preview_plays_a_warned_transition_far_from_the_choice(shown, monkeypatch):
    _, base, _ = shown
    monkeypatch.setattr(verified_playlist, "_render_session", partial(_failing_a, base.tracks[0].filePath))
    choice = next(c for c in base.boundaries[2].snapshots if c.blend_bars == 32)
    a, b = base.tracks[2:]
    choices = {candidate_choices.schluessel(a.filePath, b.filePath): dict(
        version=2, t_out=choice.t_out, t_in=choice.t_in, blend_bars=32,
        bpm_a=a.bpm, bpm_b=b.bpm, overlap_sec=choice.overlap_sec)}
    result, evidence = verified_playlist.change_verified_order(
        base, [o.occurrence_id for o in base.occurrences], choices, None, (2, choice))
    assert evidence[0]["rejection"] == "Variante abgelehnt"

    def render(spec, sources, keep_cue=False):
        if not keep_cue:
            raise TransitionRejectedError("Variante abgelehnt")
        return b"synthetic"

    assert render_with_reserve(result, 0, [], lambda: None, render=render, preserve_neighbors=True).playlist is result


@pytest.mark.parametrize("warned", [True, False])
def test_preview_plays_a_warned_transition_without_any_choice(shown, warned):
    """Nach dem Titeltausch kann die letzte Wahl fehlen. Die Warnung allein hält den Plan hörbar."""
    window, base, _ = shown
    if warned:
        _known_failure(window, 0, base.boundaries[0].selected)

    def render(spec, sources, keep_cue=False):
        if not keep_cue:
            raise TransitionRejectedError("Variante abgelehnt")
        return b"synthetic"

    def preview():
        return render_with_reserve(base, 0, [], lambda: None, render=render, preserve_neighbors=True,
                                   rejections=window.mix_tips_panel._rejected_candidate_sources).playlist

    if warned:
        assert preview() is base
    else:
        with pytest.raises(TransitionRejectedError):
            preview()


@pytest.mark.parametrize("reason", [None, "Variante abgelehnt"])
def test_replacement_refreshes_the_warnings(shown, reason):
    window, base, _ = shown
    panel = window.mix_tips_panel
    if reason is None:
        _known_failure(window, 0, base.boundaries[0].selected)
    evidence = dict(source_state_before=panel._preview_source_signature(0), **({"rejection": reason} if reason else {}))
    text = window._note_failed_checks(base, [evidence, {}, {}])
    _assert_warned(window, 0, warned=reason is not None)
    assert ("Übergang 1→2: Variante abgelehnt" in text) is (reason is not None)
