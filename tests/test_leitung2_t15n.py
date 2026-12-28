"""Quellbindung der geprüften Reparatur bis zum Klick auf Übernehmen."""
from dataclasses import asdict, replace

import pytest

from hpg_core import verified_playlist as verified
from hpg_core.transition_renderer import TransitionSourceError
from hpg_core.ui.transition_repair import TransitionRepairWorker
from tests.fixtures.track_factories import make_track
from tests.test_transition_repair import fake_render_session, make_set


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("HPG_TOLERANCES_FILE", str(tmp_path / "tolerances.json"))
    fake_render_session(monkeypatch, audible=True)
    tracks = {}
    for name, bpm in zip("ACBXY", (124, 126, 130, 128, 130)):
        path = tmp_path / f"{name}.wav"
        path.write_bytes(b"synthetic source")
        # Beim Einfügen bleiben beide Anschlüsse und die Folge X–B–Y zulässig.
        e_minor = name in ("C", "X")
        tracks[name] = make_track(filePath=str(path), fileName=name, title=name, artist=f"DJ {name}", bpm=bpm,
                                  keyNote="E" if e_minor else "A", camelotCode="9A" if e_minor else "8A")
    return tracks


def repair(library, action, before, verify=True):
    base = make_set(*(library[name] for name in before))
    worker = TransitionRepairWorker(base, 1, action, library.values(), None, verify)
    worker.run()
    return worker


@pytest.mark.parametrize("action,before", [("insert", "ACBY"), ("reorder", "ACBX"), ("replace", "ACBY")])
@pytest.mark.parametrize("changed", ["C", "X", "B"])
def test_repair_rechecks_sources_on_accept(library, tmp_path, action, before, changed):
    worker = repair(library, action, before)
    assert worker.proposal is not None, worker.error
    result = worker.proposal
    assert "".join(t.fileName for t in result.tracks) == ("ACXBY" if action == "insert" else "ACXB")
    assert len(worker.proofs) == len(result.boundaries)
    assert [i for i, proof in enumerate(worker.proofs) if proof] == [1, 2]
    for i in (1, 2):
        assert worker.proofs[i]["plan_snapshot"] == asdict(result.recommendations[i].plan)
    verified._assert_current_observations(result, worker.proofs)
    (tmp_path / f"{changed}.wav").write_bytes(b"changed")
    with pytest.raises(TransitionSourceError, match=f"{changed}.wav"):
        verified._assert_current_observations(result, worker.proofs)


def test_insert_rechecks_first_edge_after_second_render(library, tmp_path, monkeypatch):
    render = verified._renders_audibly

    def change_previous_source(renderer, clip, plan, first, second):
        passed = render(renderer, clip, plan, first, second)
        if second.fileName == "B":
            (tmp_path / "C.wav").write_bytes(b"changed")
        return passed

    monkeypatch.setattr(verified, "_renders_audibly", change_previous_source)
    worker = repair(library, "insert", "ACB")
    assert worker.proposal is None and "C.wav" in worker.error
    assert not worker.proofs


@pytest.mark.parametrize("action,before", [("reorder", "ACBX"), ("replace", "ACBY")])
def test_rebuilt_plan_must_match_measurement(library, monkeypatch, action, before):
    build = verified._build_generation_result

    def change_final_plan(**kwargs):
        result = build(**kwargs)
        if kwargs["run_id"] == "repair" and result.recommendations[1].plan is not None:
            recs = list(result.recommendations)
            recs[1] = replace(recs[1], plan=replace(recs[1].plan, curve="changed"))
            edges = list(result.boundaries)
            edges[1] = replace(edges[1], recommendation=recs[1])
            return replace(result, recommendations=tuple(recs), boundaries=tuple(edges))
        return result

    monkeypatch.setattr(verified, "_build_generation_result", change_final_plan)
    worker = repair(library, action, before)
    assert worker.proposal is None and "Plan" in worker.error
    assert not worker.proofs


def test_unverified_repair_keeps_empty_proofs(library):
    worker = repair(library, "insert", "ACB", verify=False)
    assert worker.proposal is not None and not worker.proofs


@pytest.mark.parametrize("action,before", [("insert", "ACB"), ("reorder", "ACBX"), ("replace", "ACBY")])
@pytest.mark.parametrize("verify,change", [(True, True), (False, True), (True, False)])
def test_qt_accept_rejects_changed_source(qtbot, tmp_path, monkeypatch, library, action, before, verify, change):
    from unittest.mock import Mock
    from PyQt6.QtCore import QSettings
    from PyQt6.QtWidgets import QDialog, QMessageBox
    from hpg_core.ui.transition_repair import TransitionRepairDialog
    from main import MainWindow

    monkeypatch.setattr(MainWindow, "check_dependencies_and_warn", lambda self: None)
    window = MainWindow(settings=QSettings(str(tmp_path / "ui.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window)
    window.library_panel.verify_audio_box.setChecked(verify)
    original = make_set(*(library[name] for name in before))
    window.analyzed_raw_tracks = list(library.values())
    window._publiziere_generation_result(original)
    monkeypatch.setattr(window, "_songs_before", lambda _: frozenset())
    monkeypatch.setattr(window, "_transition_history", dict)
    remember = Mock()
    monkeypatch.setattr(window, "_remember_songs", remember)
    monkeypatch.setattr(window, "_count_new_transitions", Mock())
    warning = Mock()
    monkeypatch.setattr(QMessageBox, "warning", warning)

    def accept(dialog):
        assert dialog.worker.wait(5000)
        assert dialog.worker.proposal is not None, dialog.worker.error
        if verify:
            assert dialog.worker.proofs[1]["source_state_after"]
        else:
            assert not dialog.worker.proofs
        if change:
            (tmp_path / "X.wav").write_bytes(b"changed during preview")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(TransitionRepairDialog, "exec", accept)
    window._on_transition_repair_requested(1, action)
    if not (verify and change):
        assert "".join(t.fileName for t in window.current_generation_result.tracks) == "ACXB"
        remember.assert_called_once()
        warning.assert_not_called()
        return
    assert window.current_generation_result is original
    remember.assert_not_called()
    warning.assert_called_once()
    assert "X.wav" in warning.call_args.args[2]
