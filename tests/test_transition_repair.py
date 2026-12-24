import pytest

from hpg_core import verified_playlist
from hpg_core.playlist import _build_generation_result, resolve_run_scoring_context
from hpg_core.playlist_results import TrackOccurrence
from tests.fixtures.track_factories import make_track


def make_set(*tracks):
    return _build_generation_result(
        run_id="repair", mode="Harmonic Flow",
        occurrences=tuple(TrackOccurrence("repair", i, track) for i, track in enumerate(tracks)),
        input_tracks=len(tracks), invalid_bpm_excluded=0, bpm_tolerance=2.,
        context=resolve_run_scoring_context("Harmonic Flow"), choice_snapshot={},
    )


@pytest.fixture
def tracks():
    return {name: make_track(filePath=f"{name}.wav", fileName=name, bpm=bpm)
            for name, bpm in [("A", 124), ("C", 126), ("B", 130), ("X", 128), ("Y", 130)]}


@pytest.fixture(autouse=True)
def isolated_tolerances(monkeypatch, tmp_path):
    monkeypatch.setenv("HPG_TOLERANCES_FILE", str(tmp_path / "tolerances.json"))


@pytest.mark.parametrize("action,before,expected", [
    ("insert", "ACB", "ACXB"),
    ("reorder", "ACBX", "ACXB"),
    ("replace", "ACBY", "ACXB"),
])
def test_repair_proposes_a_connected_order_without_changing_the_original(tracks, action, before, expected):
    original = make_set(*(tracks[name] for name in before))
    assert original.recommendations[1].plan is None
    proposed = verified_playlist.propose_transition_repair(original, 1, action, tracks.values())
    assert "".join(track.fileName for track in proposed.tracks) == expected
    assert "".join(track.fileName for track in original.tracks) == before
    assert proposed.recommendations[0].plan == original.recommendations[0].plan
    assert verified_playlist.transitions_fit(proposed)


def fake_render_session(monkeypatch, audible):
    from contextlib import contextmanager
    import numpy as np
    import soundfile as sf
    from hpg_core.transition_renderer import BeatSyncError

    rendered = []

    @contextmanager
    def session(enabled, cancel_check):
        def render(spec, destination):
            rendered.append(spec)
            if not audible:
                raise BeatSyncError("nicht synchron")
            sf.write(destination, np.full((64, 2), .5, dtype="float32"), 44100)

        yield render

    monkeypatch.setattr(verified_playlist, "_render_session", session)
    return rendered


@pytest.mark.parametrize("action,before", [("insert", "ACB"), ("reorder", "ACBX"), ("replace", "ACBY")])
def test_audio_verified_repair_renders_the_new_transitions(monkeypatch, tracks, action, before):
    rendered = fake_render_session(monkeypatch, audible=True)
    original = make_set(*(tracks[name] for name in before))
    proposed = verified_playlist.propose_transition_repair(
        original, 1, action, tracks.values(), verify_audio=True)
    assert "".join(track.fileName for track in proposed.tracks) == "ACXB"
    assert len(rendered) >= 2


@pytest.mark.parametrize("action,before", [("insert", "ACB"), ("reorder", "ACBX"), ("replace", "ACBY")])
def test_audio_verified_repair_rejects_unrenderable_transitions(monkeypatch, tracks, action, before):
    rendered = fake_render_session(monkeypatch, audible=False)
    original = make_set(*(tracks[name] for name in before))
    with pytest.raises(ValueError):
        verified_playlist.propose_transition_repair(
            original, 1, action, tracks.values(), verify_audio=True)
    assert rendered


def test_repair_without_audio_verification_renders_nothing(monkeypatch, tracks):
    rendered = fake_render_session(monkeypatch, audible=False)
    original = make_set(*(tracks[name] for name in "ACB"))
    verified_playlist.propose_transition_repair(original, 1, "insert", tracks.values())
    assert rendered == []


def test_verified_drag_renders_exact_new_order(qtbot, monkeypatch, tmp_path, tracks):
    from PyQt6.QtCore import QModelIndex, QSettings
    from main import MainWindow

    monkeypatch.setattr(MainWindow, "check_dependencies_and_warn", lambda self: None)
    window = MainWindow(settings=QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window)
    original = make_set(tracks["A"], tracks["C"], tracks["X"])
    window._publiziere_generation_result(original)
    window.library_panel.verify_audio_box.setChecked(True)
    rendered = fake_render_session(monkeypatch, audible=True)

    assert window.playlist_panel.table.model().moveRows(QModelIndex(), 2, 1, QModelIndex(), 0)
    assert window.current_generation_result is original
    # A->X exceeds the tolerance. An alternative order must not be substituted.
    qtbot.waitUntil(lambda: not window._run_is_active())
    assert window.current_generation_result is original
    assert not rendered

    # Build coherent grids at the same tempo for the accepted reverse order.
    equal_tempo = [make_track(filePath=f"{name}.wav", fileName=name, bpm=126.) for name in "ACX"]
    original = make_set(*equal_tempo)
    window._publiziere_generation_result(original)
    assert window.playlist_panel.table.model().moveRows(QModelIndex(), 2, 1, QModelIndex(), 0)
    assert window.current_generation_result is original
    qtbot.waitUntil(lambda: not window._run_is_active())
    result = window.current_generation_result
    assert [track.fileName for track in result.tracks] == list("XAC")
    assert rendered == [
        verified_playlist.TransitionClipSpec.from_plan(rec.plan, a, b)
        for rec, a, b in zip(result.recommendations, result.tracks, result.tracks[1:])
    ]


@pytest.mark.parametrize("outcome", ["success", "error", "cancel", "stale"])
def test_verified_candidate_saves_only_after_render(qtbot, monkeypatch, tmp_path, tracks, outcome):
    from contextlib import contextmanager
    from threading import Event
    from unittest.mock import Mock
    from PyQt6.QtCore import QSettings
    from main import MainWindow, candidate_choices

    monkeypatch.setattr(MainWindow, "check_dependencies_and_warn", lambda self: None)
    window = MainWindow(settings=QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window)
    original = make_set(tracks["A"], tracks["C"])
    boundary = original.boundaries[0]
    candidate = next(c for c in boundary.snapshots if c.key != boundary.selected.key)
    window._publiziere_generation_result(original)
    window.library_panel.verify_audio_box.setChecked(True)
    rendered = fake_render_session(monkeypatch, audible=outcome != "error")
    render_session = verified_playlist._render_session
    entered, release = Event(), Event()

    @contextmanager
    def blocked_render_session(enabled, cancel_check):
        with render_session(enabled, cancel_check) as render:
            def blocked_render(spec, destination):
                entered.set()
                assert release.wait(5)
                render(spec, destination)
            yield blocked_render

    monkeypatch.setattr(verified_playlist, "_render_session", blocked_render_session)
    persist = Mock()
    monkeypatch.setattr(candidate_choices, "merke", persist)
    table = window.mix_tips_panel._kandidaten_tabellen[0]
    target_row = next(row for row, c in enumerate(boundary.snapshots) if c.key == candidate.key)
    table.selectRow(target_row)
    assert not entered.is_set()
    window.mix_tips_panel._candidate_buttons[0].click()
    replacement = make_set(tracks["C"], tracks["X"]) if outcome == "stale" else original
    try:
        qtbot.waitUntil(entered.is_set)
        persist.assert_not_called()
        assert window.current_generation_result is original
        assert table.selectedItems()[0].text() == f"{boundary.selected.rang} ✓"
        if outcome == "cancel":
            window.cancel_analysis()
        if outcome == "stale":
            window._publiziere_generation_result(replacement)
    finally:
        release.set()
    qtbot.waitUntil(lambda: not window._run_is_active())
    if outcome == "success":
        result = window.current_generation_result
        assert result is not original
        chosen = result.boundaries[0].selected
        assert chosen.key[:-1] == candidate.key[:-1]
        assert rendered == [
            verified_playlist.TransitionClipSpec.from_plan(result.recommendations[0].plan, *result.tracks)
        ]
        persist.assert_called_once()
    else:
        assert window.current_generation_result is replacement
        persist.assert_not_called()


@pytest.mark.parametrize("checked,run_verified,expected", [
    (False, False, False), (True, False, True), (False, True, True),
])
def test_repair_dialog_follows_the_audio_verification_setting(
        qtbot, monkeypatch, tmp_path, tracks, checked, run_verified, expected):
    from PyQt6.QtCore import QSettings
    from PyQt6.QtWidgets import QDialog
    from hpg_core.ui import transition_repair
    from main import MainWindow

    monkeypatch.setattr(MainWindow, "check_dependencies_and_warn", lambda self: None)
    window = MainWindow(settings=QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window)
    original = make_set(*(tracks[name] for name in "ACB"))
    window.analyzed_raw_tracks = list(tracks.values())
    window._publiziere_generation_result(original)
    window.library_panel.verify_audio_box.setChecked(checked)
    window._run_settings = {"verify_audio": run_verified}
    seen = []

    def search(base, index, action, library, cancel_check=None, *, verify_audio=False):
        seen.append(verify_audio)
        raise ValueError("kein Vorschlag")

    def finish(dialog):
        dialog.worker.wait(5000)
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(transition_repair, "propose_transition_repair", search)
    monkeypatch.setattr(transition_repair.TransitionRepairDialog, "exec", finish)
    window._on_transition_repair_requested(1, "insert")
    assert seen == [expected]


@pytest.mark.parametrize("verify_audio", [False, True])
def test_insert_search_stops_at_the_total_time_limit(monkeypatch, tracks, verify_audio):
    fake_render_session(monkeypatch, audible=True)
    monkeypatch.setattr(verified_playlist, "MAX_TOTAL_SEARCH_SECONDS", 0.)
    original = make_set(*(tracks[name] for name in "ACB"))
    with pytest.raises(ValueError, match="Zeitlimit"):
        verified_playlist.propose_transition_repair(
            original, 1, "insert", tracks.values(), verify_audio=verify_audio)


def test_insert_cancel_during_result_build(monkeypatch, tracks):
    original = make_set(*(tracks[name] for name in "ACB"))
    cancelled = False

    def build(**kwargs):
        nonlocal cancelled
        result = _build_generation_result(**kwargs)
        cancelled = True
        return result

    monkeypatch.setattr(verified_playlist, "_build_generation_result", build)
    with pytest.raises(InterruptedError):
        verified_playlist.propose_transition_repair(
            original, 1, "insert", tracks.values(), lambda: cancelled)


def test_insert_time_limit_includes_bridge_ranking(monkeypatch, tracks):
    from types import SimpleNamespace

    original = make_set(*(tracks[name] for name in "ACB"))
    now = 0.
    score = verified_playlist.calculate_compatibility

    def slow_score(*args, **kwargs):
        nonlocal now
        now += 2.
        return score(*args, **kwargs)

    monkeypatch.setattr(verified_playlist, "MAX_TOTAL_SEARCH_SECONDS", 1.)
    monkeypatch.setattr(verified_playlist, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(verified_playlist, "calculate_compatibility", slow_score)
    with pytest.raises(ValueError, match="Zeitlimit"):
        verified_playlist.propose_transition_repair(original, 1, "insert", tracks.values())


def test_insert_search_still_honours_user_cancel(tracks):
    original = make_set(*(tracks[name] for name in "ACB"))
    with pytest.raises(InterruptedError):
        verified_playlist.propose_transition_repair(original, 1, "insert", tracks.values(), lambda: True)


def test_repair_without_a_bridge_proposes_nothing(tracks):
    original = make_set(*(tracks[name] for name in "ACB"))
    with pytest.raises(ValueError, match="passenden"):
        verified_playlist.propose_transition_repair(original, 1, "insert", original.tracks)


def test_audio_verified_repair_skips_a_missing_bridge(monkeypatch, tmp_path, tracks):
    from concurrent.futures import Future
    from pathlib import Path

    replacement = make_track(filePath=str(tmp_path / "Z.wav"), fileName="Z", bpm=128)
    for track in tracks.values():
        track.filePath = str(tmp_path / f"{track.fileName}.wav")
        if track.fileName != "X":
            Path(track.filePath).touch()
    Path(replacement.filePath).touch()
    submitted = []

    class Executor:
        def submit(self, _render, arguments):
            spec, destination, *_ = arguments
            paths = (Path(spec.track_a_path), Path(spec.track_b_path))
            submitted.append(tuple(path.stem for path in paths))
            future = Future()
            if any(not path.is_file() for path in paths):
                future.set_exception(FileNotFoundError("Testquelle fehlt"))
            else:
                verified_playlist.sf.write(destination, [.5, -.5], 44100)
                future.set_result(None)
            return future

        def shutdown(self, **_kwargs):
            pass

    monkeypatch.setattr(verified_playlist, "ProcessPoolExecutor", lambda **_kwargs: Executor())
    original = make_set(*(tracks[name] for name in "ACB"))
    proposal = verified_playlist.propose_transition_repair(
        original, 1, "insert", [tracks["X"], replacement], verify_audio=True)

    assert "".join(track.fileName for track in proposal.tracks) == "ACZB"
    assert submitted == [("C", "Z"), ("Z", "B")]


@pytest.mark.parametrize("apply", [False, True])
def test_dialog_shows_inserted_track_before_accept_or_discard(qtbot, tracks, apply):
    from PyQt6.QtWidgets import QDialog
    from hpg_core.ui.transition_repair import TransitionRepairDialog

    original = make_set(*(tracks[name] for name in "ACB"))
    dialog = TransitionRepairDialog(original, 1, "insert", tuple(tracks.values()))
    qtbot.addWidget(dialog)
    with qtbot.waitSignal(dialog.worker.finished, timeout=5000):
        dialog.worker.start()
    assert "X (eingefügt)" in dialog.preview.toPlainText()
    assert dialog.apply_button.isEnabled()
    assert len(original.tracks) == 3
    if apply:
        dialog.apply_button.click()
        assert dialog.result() == QDialog.DialogCode.Accepted
    else:
        dialog.reject()
        assert dialog.result() == QDialog.DialogCode.Rejected


@pytest.mark.parametrize("apply", [False, True])
def test_transition_card_publishes_only_after_accept(qtbot, monkeypatch, tmp_path, tracks, apply):
    from PyQt6.QtCore import QSettings, QTimer
    from PyQt6.QtWidgets import QPushButton
    from hpg_core.ui.transition_repair import TransitionRepairDialog
    from main import MainWindow

    monkeypatch.setattr(MainWindow, "check_dependencies_and_warn", lambda self: None)
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    window.library_panel.verify_audio_box.setChecked(False)  # Testtitel ohne Audiodatei
    original = make_set(*(tracks[name] for name in "ACB"))
    window.analyzed_raw_tracks = list(tracks.values())
    window._publiziere_generation_result(original)
    buttons = [button for button in window.mix_tips_panel.findChildren(QPushButton)
               if button.text() == "Übergang reparieren"]
    assert len(buttons) == 1
    actions = buttons[0].menu().actions()
    assert len(actions) == 3
    seen = []

    def decide():
        dialog = window.findChild(TransitionRepairDialog)
        if dialog is not None and dialog.apply_button.isEnabled():
            seen.append(window.current_generation_result)
            (dialog.apply_button if apply else dialog.discard_button).click()

    timer = QTimer(window)
    timer.timeout.connect(decide)
    timer.start(10)
    fallback = QTimer(window)
    fallback.setSingleShot(True)
    fallback.timeout.connect(lambda: window.findChild(TransitionRepairDialog).reject())
    fallback.start(3000)
    try:
        actions[0].trigger()
    finally:
        timer.stop()
        fallback.stop()
    assert seen == [original]
    assert "".join(track.fileName for track in window.playlist) == ("ACXB" if apply else "ACB")
