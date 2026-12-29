"""Alle angebotenen Kandidaten werden vor dem Klick im Hintergrund am Ton geprüft."""
from contextlib import contextmanager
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
            expected = "⚠ kein Bass-Schlag messbar" if candidate.blend_bars == 32 else "✅ bestanden"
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
    assert "✅ bestanden" in _texts(window, 1).values()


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
    assert "✅ bestanden" in _texts(window, 0).values()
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
    assert "✅ bestanden" in _texts(window, 1).values()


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
