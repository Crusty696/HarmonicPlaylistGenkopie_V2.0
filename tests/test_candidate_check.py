"""Alle angebotenen Kandidaten werden vor dem Klick im Hintergrund am Ton geprüft."""
from contextlib import contextmanager
from dataclasses import replace
import threading
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import Qt

import main
from hpg_core import candidate_check, candidate_choices, verified_playlist
from hpg_core.playlist import _candidate_timing
from hpg_core.render_selection import RejectedVariants, add_rejections
from hpg_core.transition_renderer import TransitionRejectedError, TransitionSourceError
from tests.test_collection_main_integration import window
from tests.test_leitung8_t15r import _vier_titel
from tests.test_leitung17_t15r import _synthetic_session

REASON = "Referenz-Kickphase nicht messbar"


class Session:
    """Ersetzt nur die Tonmessung: 32 Takte fallen durch, alles andere besteht."""

    def __init__(self):
        self.specs, self.gate, self.fail_path = [], None, None

    @contextmanager
    def __call__(self, enabled, cancel_check):
        with _synthetic_session(enabled, cancel_check) as success:
            def render(spec, destination):
                self.specs.append(spec)
                while self.gate is not None and not self.gate.wait(.02):
                    if cancel_check():
                        raise InterruptedError
                if spec.track_a_path == self.fail_path:
                    raise TransitionSourceError("Audioquelle fehlt")
                if spec.crossfade_sec > self.long:
                    raise TransitionRejectedError(REASON)
                return success(spec, destination)
            yield render


@pytest.fixture
def setup(window, tmp_path, monkeypatch):
    base, _ = _vier_titel(tmp_path, "bpm_a")
    session = Session()
    session.long = max(c.overlap_sec for e in base.boundaries for c in e.snapshots if c.blend_bars == 16) + 1
    monkeypatch.setattr(verified_playlist, "_render_session", session)
    save = Mock()
    monkeypatch.setattr(candidate_choices, "merke", save)
    return window, base, session, save


def _publish(window, base):
    window.library_panel.verify_audio_box.setChecked(True)
    window._publish_with_settings(base, {"verify_audio": True})


def _texts(window, index):
    panel = window.mix_tips_panel
    panel._ensure_card(index)
    table = panel._kandidaten_tabellen[index]
    assert table.horizontalHeaderItem(1).text() == "Prüfung"
    return {window._tuple_key(table.item(r, 0).data(Qt.ItemDataRole.UserRole)): table.item(r, 1).text()
            for r in range(table.rowCount())}


def _done(window, qtbot):
    qtbot.waitUntil(lambda: window._candidate_check_done is window.current_generation_result
                    and window._candidate_check_worker is None, timeout=15000)


def test_every_offer_gets_a_mark_and_nothing_else_changes(setup, qtbot):
    window, base, session, save = setup
    session.gate = threading.Event()
    _publish(window, base)
    qtbot.waitUntil(lambda: bool(session.specs), timeout=10000)
    assert set(_texts(window, 0).values()) == {"⏳ wird geprüft"}
    assert window.run_state not in main.ACTIVE_RUN_STATES and not window._run_is_active()
    session.gate.set()
    _done(window, qtbot)
    for edge in base.boundaries:
        texts = _texts(window, edge.index)
        assert list(texts) == [c.key for c in edge.snapshots]
        for candidate in edge.snapshots:
            expected = "⚠ kein Bass-Schlag messbar" if candidate.blend_bars == 32 else "✅ Bass-Schläge passen"
            assert texts[candidate.key] == expected
    assert window.current_generation_result is base
    save.assert_not_called()


def test_a_failed_offer_stays_selectable_and_the_click_decides(setup, qtbot):
    window, base, session, save = setup
    _publish(window, base)
    _done(window, qtbot)
    panel = window.mix_tips_panel
    panel._ensure_card(1)
    target = next(c for c in base.boundaries[1].snapshots if c.blend_bars == 32)
    table = panel._kandidaten_tabellen[1]
    row = next(r for r in range(table.rowCount())
               if window._tuple_key(table.item(r, 0).data(Qt.ItemDataRole.UserRole)) == target.key)
    table.selectRow(row)
    assert panel._candidate_buttons[1].isEnabled()
    measured = list(session.specs)
    panel._candidate_buttons[1].click()
    qtbot.waitUntil(lambda: window.current_generation_result is not base, timeout=10000)
    after = window.current_generation_result
    assert _candidate_timing(after.boundaries[1].selected) == _candidate_timing(target)
    save.assert_called_once()
    clicked = len(session.specs)
    _done(window, qtbot)
    # Schon gemessene Mixpunkte bleiben bekannt, geprüft werden nur neu angebotene.
    assert not [spec for spec in session.specs[clicked:] if spec in measured]
    assert not any("⏳" in text or text == "nicht geprüft" for text in _texts(window, 1).values())
    assert "⚠" in _texts(window, 1)[after.boundaries[1].selected.key]


def test_the_open_transition_is_checked_first(setup, qtbot):
    window, base, session, _save = setup
    session.gate = threading.Event()
    _publish(window, base)
    window.mix_tips_panel.select_transition(2)
    qtbot.waitUntil(lambda: bool(session.specs), timeout=10000)
    assert session.specs[0].track_a_path == base.tracks[2].filePath
    window.mix_tips_panel.select_transition(1)
    session.gate.set()
    _done(window, qtbot)
    assert session.specs[1].track_a_path == base.tracks[1].filePath


def test_other_work_pauses_the_check_and_it_continues(setup, qtbot):
    window, base, session, _save = setup
    found = []
    session.gate = threading.Event()
    _publish(window, base)
    qtbot.waitUntil(lambda: bool(session.specs), timeout=10000)
    first = window._candidate_check_worker
    first.checked.connect(lambda *a: found.append(a))
    window._set_run_state(main.RunState.PREVIEW)
    qtbot.waitUntil(lambda: window._candidate_check_worker is None, timeout=5000)
    assert window._candidate_check_done is not base and not found
    assert set(_texts(window, 0).values()) == {"⏳ wird geprüft"}
    session.gate.set()
    window._set_run_state(main.RunState.SUCCESS)
    _done(window, qtbot)
    assert not any("⏳" in text for text in _texts(window, 0).values())


def test_missing_file_leaves_offers_unchecked_and_other_edges_run(setup, qtbot):
    window, base, session, _save = setup
    session.fail_path = base.tracks[0].filePath
    _publish(window, base)
    _done(window, qtbot)
    assert set(_texts(window, 0).values()) == {"nicht geprüft"}
    assert "✅ Bass-Schläge passen" in _texts(window, 1).values()


def test_without_audio_verification_nothing_runs(setup, qtbot):
    window, base, session, _save = setup
    window.library_panel.verify_audio_box.setChecked(False)
    window._publish_with_settings(base, {"verify_audio": False})
    qtbot.wait(100)
    assert not session.specs and window._candidate_check_worker is None
    assert set(_texts(window, 0).values()) == {"nicht geprüft"}


def test_closing_waits_for_the_check(setup, qtbot):
    window, base, session, _save = setup
    session.gate = threading.Event()
    _publish(window, base)
    qtbot.waitUntil(lambda: bool(session.specs), timeout=10000)
    worker = window._candidate_check_worker
    ended = []
    worker.finished.connect(lambda: ended.append(True))
    window.close()
    qtbot.waitUntil(lambda: bool(ended), timeout=5000)
    qtbot.waitUntil(lambda: not window.isVisible() and window._candidate_check_worker is None, timeout=5000)


def test_a_mixpoint_is_either_passed_or_failed():
    records, sources = {}, ("a", "b")
    add_rejections(records, "p", sources, {}, 1)
    assert records["p"] == RejectedVariants(sources, {}, frozenset({1}))
    add_rejections(records, "p", sources, {1: "Grund"}, 2)
    assert records["p"] == RejectedVariants(sources, {1: "Grund"}, frozenset({2}))
    add_rejections(records, "p", sources, {}, 1)
    assert records["p"] == RejectedVariants(sources, {}, frozenset({1, 2}))
    add_rejections(records, "p", ("neu", "b"), {3: "Grund"})
    assert records["p"] == RejectedVariants(("neu", "b"), {3: "Grund"})


def test_offers_beyond_the_short_ranking_are_checked_too(setup, qtbot, monkeypatch):
    from hpg_core import playlist
    window, base, session, _save = setup
    rank, hidden = playlist._rank_fixed_boundaries, next(
        c for c in base.boundaries[0].snapshots if c != base.boundaries[0].selected)

    def shortened(*args, exhaustive=False, **kwargs):
        ranked, maps, saved = rank(*args, exhaustive=exhaustive, **kwargs)
        if exhaustive:
            return ranked, maps, saved
        kept = tuple(tuple(c for c in edge if _candidate_timing(c) != _candidate_timing(hidden)) for edge in ranked)
        return kept, tuple({c.key: m[c.key] for c in edge} for edge, m in zip(kept, maps)), saved

    monkeypatch.setattr(playlist, "_rank_fixed_boundaries", shortened)
    _publish(window, base)
    _done(window, qtbot)
    assert "nicht geprüft" not in _texts(window, 0).values()


def test_a_replaced_file_loses_its_old_marks(setup, qtbot):
    window, base, session, _save = setup
    _publish(window, base)
    _done(window, qtbot)
    window.mix_tips_panel.select_transition(0)
    assert "✅ Bass-Schläge passen" in _texts(window, 0).values()
    window.mix_tips_panel.select_transition(1)
    with open(base.tracks[0].filePath, "wb") as file:
        file.write(b"andere Datei")
    window.mix_tips_panel.select_transition(0)
    assert set(_texts(window, 0).values()) == {"nicht geprüft"}
    # Auch eine fortgesetzte Prüfung misst alte Mixpunkte nicht an der neuen Datei.
    measured = len(session.specs)
    window._candidate_check_done = None
    window._sync_candidate_check()
    _done(window, qtbot)
    assert len(session.specs) == measured
    assert set(_texts(window, 0).values()) == {"nicht geprüft"}


def test_a_file_replaced_before_the_first_result_is_not_measured(setup, qtbot):
    window, base, session, _save = setup
    session.gate = threading.Event()
    _publish(window, base)
    qtbot.waitUntil(lambda: bool(session.specs), timeout=10000)
    window._set_run_state(main.RunState.PREVIEW)
    qtbot.waitUntil(lambda: window._candidate_check_worker is None, timeout=5000)
    measured = len(session.specs)
    with open(base.tracks[0].filePath, "ab") as handle:
        handle.write(b"andere Datei")
    session.gate.set()
    window._set_run_state(main.RunState.SUCCESS)
    _done(window, qtbot)
    assert not [s for s in session.specs[measured:] if s.track_a_path == base.tracks[0].filePath]
    assert set(_texts(window, 0).values()) == {"nicht geprüft"}
    assert "✅ Bass-Schläge passen" in _texts(window, 1).values()


@pytest.mark.parametrize("action", ["prepare", "fit"])
def test_hearing_work_interrupts_the_check(setup, qtbot, action):
    window, base, session, _save = setup
    session.gate = threading.Event()
    _publish(window, base)
    qtbot.waitUntil(lambda: bool(session.specs), timeout=10000)
    first = window._candidate_check_worker
    assert window._start_hearing_worker(Mock(), action)
    qtbot.waitUntil(lambda: window._candidate_check_worker is None, timeout=5000)
    qtbot.wait(400)
    assert window._candidate_check_worker is None and window._candidate_check_done is not base
    window._hearing_worker = window._hearing_action = None
    session.gate.set()
    _done(window, qtbot)


def test_each_measurement_writes_its_own_file(setup, qtbot, monkeypatch):
    window, base, session, _save = setup
    clips, measure = [], verified_playlist._render_with_evidence

    def slow_once(render, clip, *args):
        clips.append(clip)
        if len(clips) == 1:
            raise TimeoutError("Zeitlimit")
        return measure(render, clip, *args)

    monkeypatch.setattr(verified_playlist, "_render_with_evidence", slow_once)
    _publish(window, base)
    _done(window, qtbot)
    assert len(set(clips)) == len(clips) > 1
    assert list(_texts(window, base.boundaries[0].index).values()).count("nicht geprüft") == 1


def test_inaudible_preview_is_not_shown_as_passed(tmp_path, monkeypatch):
    import io
    import numpy as np
    import soundfile as sf
    from hpg_core import render_selection, render_selection_worker
    from hpg_core.render_selection import RenderSelection
    base, _ = _vier_titel(tmp_path, "bpm_a")
    for level, reasons in ((.005, {"kein gültiges hörbares Audio"}), (.5, set())):
        wav = io.BytesIO()
        sf.write(wav, np.full((4410, 2), level, dtype="float32"), 44100, format="WAV", subtype="FLOAT")
        monkeypatch.setattr(render_selection, "render_with_reserve", lambda *_a, **_k: RenderSelection(
            base, 0, None, wav.getvalue(), (), None, {}))
        pipe = Mock()
        render_selection_worker._child(pipe, base, 0, 30)
        ok, selected, *_rest = pipe.send.call_args.args[0]
        assert ok, selected
        assert set(selected.failed_timings.values()) == reasons
        assert set(selected.failed_timings) <= {_candidate_timing(base.boundaries[0].selected)}


def _hints(window, index):
    table = window.mix_tips_panel._kandidaten_tabellen[index]
    return {table.item(r, 1).toolTip() for r in range(table.rowCount())}


def _replace_file(track):
    with open(track.filePath, "ab") as handle:
        handle.write(b"andere Datei")


def test_the_passed_mark_promises_only_what_was_measured(setup, qtbot):
    window, base, _session, _save = setup
    _publish(window, base)
    _done(window, qtbot)
    _texts(window, 0)
    passed = next(hint for hint in _hints(window, 0) if hint.startswith("Am Ton gemessen"))
    assert "Bass-Schläge" in passed and "Eins" in passed and "misst die App nicht" in passed


def test_a_file_replaced_during_the_run_is_not_measured_later(setup, qtbot):
    window, base, session, _save = setup
    session.gate = threading.Event()
    _publish(window, base)
    qtbot.waitUntil(lambda: bool(session.specs), timeout=10000)
    _replace_file(base.tracks[3])
    session.gate.set()
    _done(window, qtbot)
    assert not [s for s in session.specs if s.track_b_path == base.tracks[3].filePath]
    assert set(_texts(window, 2).values()) == {"nicht geprüft"}
    assert _hints(window, 2) == {"Eine Musikdatei wurde seit dem Erstellen der Liste geändert."}
    assert "✅ Bass-Schläge passen" in _texts(window, 0).values()


def test_an_edit_elsewhere_does_not_accept_a_replaced_file(setup, qtbot):
    window, base, session, _save = setup
    _publish(window, base)
    _done(window, qtbot)
    _replace_file(base.tracks[3])
    measured = len(session.specs)
    result = replace(base, run_id=base.run_id)
    main._publish_set_edit(window, result)
    assert window.current_generation_result is result
    _done(window, qtbot)
    assert not [s for s in session.specs[measured:] if s.track_b_path == base.tracks[3].filePath]
    assert set(_texts(window, 2).values()) == {"nicht geprüft"}
    assert "✅ Bass-Schläge passen" in _texts(window, 0).values()


def test_the_active_offer_is_measured_with_its_stored_plan(setup, qtbot):
    window, base, session, _save = setup
    old = base.recommendations[0]
    stored = replace(old, plan=replace(old.plan, transition_type="bass_swap"))
    assert old.plan.transition_type != "bass_swap"
    base = replace(base, recommendations=(stored, *base.recommendations[1:]),
                        boundaries=(replace(base.boundaries[0], recommendation=stored), *base.boundaries[1:]))
    _publish(window, base)
    _done(window, qtbot)
    kinds = {(s.mix_out_sec, s.mix_in_sec, s.crossfade_sec): s.transition_type
             for s in session.specs if s.track_a_path == base.tracks[0].filePath}
    active = _candidate_timing(base.boundaries[0].selected)
    assert kinds.pop(active) == "bass_swap"
    assert set(kinds.values()) == {old.plan.transition_type}


def test_volumes_without_change_time_get_marks_too(setup, qtbot, monkeypatch):
    from hpg_core import caching
    window, base, _session, _save = setup
    monkeypatch.setattr(caching, "_windows_change_ns", lambda *_a, **_k: None)
    _publish(window, base)
    _done(window, qtbot)
    for edge in base.boundaries:
        assert "nicht geprüft" not in _texts(window, edge.index).values()


@pytest.mark.parametrize("crashes", [1, 99])
def test_a_crashed_measurement_is_named_and_the_rest_continues(setup, qtbot, monkeypatch, crashes):
    from concurrent.futures.process import BrokenProcessPool
    window, base, session, _save = setup
    measure, calls = verified_playlist._render_with_evidence, []

    def broken(*args):
        calls.append(args)
        if len(calls) <= crashes:
            raise BrokenProcessPool("abgestürzt")
        return measure(*args)

    monkeypatch.setattr(verified_playlist, "_render_with_evidence", broken)
    _publish(window, base)
    _done(window, qtbot)
    texts = [text for edge in base.boundaries for text in _texts(window, edge.index).values()]
    hints = {hint for edge in base.boundaries for hint in _hints(window, edge.index)}
    assert "Bei der Messung ist ein Fehler aufgetreten." in hints
    if crashes == 1:
        assert texts.count("nicht geprüft") == 1
    else:
        assert set(texts) == {"nicht geprüft"} and len(calls) == candidate_check.MAX_FAILURES
        assert "Die Prüfung wurde nach mehreren Fehlern beendet." in hints


def test_the_switch_stops_and_starts_the_check(setup, qtbot):
    window, base, session, _save = setup
    session.gate = threading.Event()
    window.library_panel.verify_audio_box.setChecked(True)
    window._publish_with_settings(base, {})
    qtbot.waitUntil(lambda: bool(session.specs), timeout=10000)
    assert set(_texts(window, 0).values()) == {"⏳ wird geprüft"}
    window.library_panel.verify_audio_box.setChecked(False)
    qtbot.waitUntil(lambda: window._candidate_check_worker is None, timeout=5000)
    assert set(_texts(window, 0).values()) == {"nicht geprüft"}
    session.gate.set()
    window.library_panel.verify_audio_box.setChecked(True)
    _done(window, qtbot)
    assert "✅ Bass-Schläge passen" in _texts(window, 0).values()


@pytest.mark.parametrize("on", [True, False])
def test_loading_a_list_promises_nothing_the_switch_could_change(setup, qtbot, monkeypatch, on):
    from hpg_core import saved_set
    window, base, _session, _save = setup
    monkeypatch.setattr(saved_set, "load_result", lambda _path: base)
    window.library_panel.verify_audio_box.setChecked(on)
    window.open_saved_set("test.hpgset")
    text = window.status_bar.status_label.accessibleDescription()
    assert "steht in seiner Zeile" in text and "Hintergrund" not in text and "Keine erneute" not in text
    if on:
        _done(window, qtbot)


def _choose(window, qtbot, index, bars):
    before, panel = window.current_generation_result, window.mix_tips_panel
    panel._ensure_card(index)
    target = next(c for c in before.boundaries[index].snapshots if c.blend_bars == bars)
    table = panel._kandidaten_tabellen[index]
    table.selectRow(next(r for r in range(table.rowCount())
                         if window._tuple_key(table.item(r, 0).data(Qt.ItemDataRole.UserRole)) == target.key))
    panel._candidate_buttons[index].click()
    qtbot.waitUntil(lambda: window.current_generation_result is not before, timeout=10000)
    return _candidate_timing(target)


def test_a_click_elsewhere_gives_no_mark_for_a_replaced_file(setup, qtbot):
    window, base, _session, _save = setup
    _publish(window, base)
    _done(window, qtbot)
    _replace_file(base.tracks[3])
    _choose(window, qtbot, 0, 32)
    _done(window, qtbot)
    assert set(_texts(window, 2).values()) == {"nicht geprüft"}
    assert _hints(window, 2) == {"Eine Musikdatei wurde seit dem Erstellen der Liste geändert."}


@pytest.mark.parametrize("edit", [False, True], ids=["Pause", "Panelwechsel"])
def test_the_first_file_state_survives_an_interruption(setup, qtbot, monkeypatch, edit):
    window, base, session, _save = setup
    read, held, reached, first = candidate_check._source_state, threading.Event(), threading.Event(), []

    def slow(path, **options):
        state = read(path, **options)
        if not first:
            first.append(path)
            reached.set()
            assert held.wait(10)
        return state

    monkeypatch.setattr(candidate_check, "_source_state", slow)
    _publish(window, base)
    qtbot.waitUntil(reached.is_set, timeout=10000)
    if edit:
        main._publish_set_edit(window, replace(base))
    else:
        window._set_run_state(main.RunState.PREVIEW)
    held.set()
    qtbot.waitUntil(lambda: len(window.mix_tips_panel._source_states) == len(base.tracks), timeout=5000)
    _replace_file(base.tracks[0])
    if not edit:
        qtbot.waitUntil(lambda: window._candidate_check_worker is None, timeout=5000)
        window._set_run_state(main.RunState.SUCCESS)
    _done(window, qtbot)
    assert "✅ Bass-Schläge passen" not in _texts(window, 0).values()
    assert "✅ Bass-Schläge passen" in _texts(window, 2).values()


@pytest.mark.parametrize("change", [{"transition_type": "bass_swap"}, {"bass_swap_fraction": .25}])
def test_a_result_for_an_old_plan_is_not_kept_for_the_new_one(setup, qtbot, monkeypatch, change):
    from hpg_core import saved_set
    window, today, session, _save = setup
    base, old = today, today.recommendations[0]
    stored = replace(old, plan=replace(old.plan, **change))
    assert stored.plan != old.plan
    base = replace(base, recommendations=(stored, *base.recommendations[1:]),
                   boundaries=(replace(base.boundaries[0], recommendation=stored), *base.boundaries[1:]))
    active = _candidate_timing(base.boundaries[0].selected)

    def kinds():
        return [(s.transition_type, s.bass_swap_fraction) for s in session.specs if s.track_a_path == base.tracks[0].filePath
                and (s.mix_out_sec, s.mix_in_sec, s.crossfade_sec) == active]
    monkeypatch.setattr(saved_set, "load_result", lambda _path: base)
    window.library_panel.verify_audio_box.setChecked(True)
    window.open_saved_set("alt.hpgset")
    _done(window, qtbot)
    first, second = ((p.transition_type, p.bass_swap_fraction) for p in (stored.plan, old.plan))
    assert kinds() == [first]
    # Gleiche Zeiten und gleiche Wahl, nur der Plan ist der heutige.
    main._publish_set_edit(window, today)
    _done(window, qtbot)
    assert kinds() == [first, second]
    # Ein heutiger Plan behält sein Ergebnis und wird nicht nochmals gemessen.
    measured = len(session.specs)
    main._publish_set_edit(window, replace(window.current_generation_result))
    _done(window, qtbot)
    assert len(session.specs) == measured


def test_an_interruption_nobody_asked_for_counts_as_an_error(setup, qtbot, monkeypatch):
    window, base, _session, _save = setup
    calls = []

    def broken(*args):
        calls.append(args)
        raise InterruptedError("nicht angefordert")

    monkeypatch.setattr(verified_playlist, "_render_with_evidence", broken)
    _publish(window, base)
    _done(window, qtbot)
    assert len(calls) == candidate_check.MAX_FAILURES
    assert set(_texts(window, 0).values()) == {"nicht geprüft"}


def test_a_stopped_check_reads_no_further_files(setup, monkeypatch):
    _window, base, _session, _save = setup
    states, reads, read = {}, [], candidate_check._source_state
    records, stop = {}, []

    def counted(path, **options):
        reads.append(path)
        return read(path, **options)

    monkeypatch.setattr(candidate_check, "_source_state", counted)
    candidate_check.check_offered_candidates(
        base, {}, states, lambda: None, lambda i, timing, reason, sources: add_rejections(
            records, main._edge_pair(base.boundaries[i]), sources, {timing: reason} if reason else {},
            None if reason else timing), lambda *_a: None, lambda: False)
    reads.clear()
    with pytest.raises(InterruptedError):
        candidate_check.check_offered_candidates(base, records, states, lambda: stop.append(1), Mock(), Mock(),
                                                 lambda: bool(stop))
    assert len(reads) <= 2


def test_starting_and_continuing_reads_no_files_in_the_window(setup, qtbot, monkeypatch):
    window, base, _session, _save = setup
    _publish(window, base)
    for edge in base.boundaries:
        _texts(window, edge.index)
    _done(window, qtbot)
    reads, read = [], main._source_state
    monkeypatch.setattr(main, "_source_state", lambda *a, **k: (reads.append(a), read(*a, **k))[1])
    window._candidate_check_done = None
    window._sync_candidate_check()
    _done(window, qtbot)
    assert not reads
    assert "✅ Bass-Schläge passen" in _texts(window, 0).values()


def test_an_open_card_loses_its_marks_when_the_file_is_replaced_meanwhile(setup, qtbot):
    window, base, session, _save = setup
    _publish(window, base)
    qtbot.waitUntil(lambda: "✅ Bass-Schläge passen" in _texts(window, 0).values(), timeout=10000)
    session.gate = threading.Event()
    window._set_run_state(main.RunState.PREVIEW)
    qtbot.waitUntil(lambda: window._candidate_check_worker is None, timeout=5000)
    known = window.mix_tips_panel._rejected_candidate_sources
    window.mix_tips_panel._rejected_candidate_sources = {
        pair: record for pair, record in known.items() if pair != main._edge_pair(base.boundaries[2])}
    window._candidate_check_done, session.specs[:] = None, []
    window._set_run_state(main.RunState.SUCCESS)
    qtbot.waitUntil(lambda: bool(session.specs), timeout=10000)
    _replace_file(base.tracks[0])
    session.gate.set()
    _done(window, qtbot)
    table = window.mix_tips_panel._kandidaten_tabellen[0]
    assert {table.item(r, 1).text() for r in range(table.rowCount())} == {"nicht geprüft"}


def test_a_file_missing_at_first_is_not_trusted_later(setup, qtbot):
    from pathlib import Path
    window, base, session, _save = setup
    path = Path(base.tracks[3].filePath)
    content = path.read_bytes()
    path.unlink()
    session.gate = threading.Event()
    _publish(window, base)
    qtbot.waitUntil(lambda: bool(session.specs), timeout=10000)
    window._set_run_state(main.RunState.PREVIEW)
    qtbot.waitUntil(lambda: window._candidate_check_worker is None, timeout=5000)
    path.write_bytes(content)
    session.gate.set()
    window._set_run_state(main.RunState.SUCCESS)
    _done(window, qtbot)
    assert set(_texts(window, 2).values()) == {"nicht geprüft"}
    assert _hints(window, 2) == {"Eine Musikdatei fehlte beim Öffnen der Liste."}


def test_a_failure_of_a_replaced_file_blocks_nothing_in_this_list(setup, qtbot):
    window, base, _session, _save = setup
    _publish(window, base)
    _done(window, qtbot)
    panel, pair = window.mix_tips_panel, main._edge_pair(base.boundaries[2])
    assert pair in panel._blocked_timings()
    _replace_file(base.tracks[3])
    records = dict(panel._rejected_candidate_sources)
    add_rejections(records, pair, panel._preview_source_signature(2), {(1., 2., 3.): REASON})
    panel.set_rejections(records)
    assert pair not in panel._blocked_timings()
