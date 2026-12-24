"""Isolierte Regressionen für Veröffentlichung, Sammlung und Hörtest."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

import main
from hpg_core import playlist, playlist_selection, saved_set
from hpg_core.models import Track
from tests.test_main_workers import _window
from tools import hoertest_server as server, rate_transitions


@pytest.fixture
def window(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(main, "get_error_reporter", Mock())
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HPG_PLAYLIST_HISTORY_FILE", str(tmp_path / "history.json"))
    return _window(qtbot, monkeypatch)


@pytest.mark.parametrize("kind", ["xml", "m3u8", "sidecar", "fallback"])
def test_export_snapshot(window, monkeypatch, tmp_path, kind):
    old = NS(mode="A")
    window.playlist = ["A"]
    window.current_generation_result = old
    window.playlist_panel.transition_recommendations = ["A"]

    def replace(*args):
        window.playlist[:] = ["B"]
        window.current_generation_result = NS(mode="B")
        window.playlist_panel.transition_recommendations[:] = ["B"]
        return True

    def dialog(*args):
        if kind != "sidecar":
            replace()
        return str(tmp_path / ("a.xml" if kind in ("xml", "fallback") else "a.m3u8")), ""

    monkeypatch.setattr(main.QFileDialog, "getSaveFileName", dialog)
    monkeypatch.setattr(window, "_confirm_derived_export", replace)
    monkeypatch.setattr(main.QMessageBox, "information", Mock())
    monkeypatch.setattr(main.QMessageBox, "critical", Mock(side_effect=AssertionError))
    if kind == "fallback":
        monkeypatch.setattr(main, "RekordboxXMLExporter", Mock(side_effect=ImportError))
        monkeypatch.setattr(main.QMessageBox, "critical", Mock())
    exporter = Mock()
    exporter.export.return_value.status = "success"
    monkeypatch.setattr(main, "RekordboxXMLExporter" if kind == "xml" else "M3U8Exporter", lambda: exporter)
    monkeypatch.setattr(saved_set, "save_result", Mock())
    monkeypatch.setattr(saved_set, "missing_source_paths", lambda result: ())
    monkeypatch.setattr(playlist_selection, "record_successful_export", Mock())
    window.export_playlist()
    assert exporter.export.call_args.args[::2] == (["A"], "HPG - A")
    if kind == "xml":
        assert exporter.export.call_args.kwargs["transitions"] == ["A"]
    else:
        assert saved_set.save_result.call_args.args[1] is old
    assert playlist_selection.record_successful_export.call_args.args[1] == ["A"]


@pytest.mark.parametrize("end", ["success", "error", "cancel", "history_error"])
def test_collection(window, monkeypatch, tmp_path, end):
    pictures = tmp_path / "Pictures" / "HPG Gesamtsammlung"
    pictures.mkdir(parents=True)
    existing = pictures / "A-15-007.png"
    existing.write_bytes(b"old")
    export = Mock(return_value=NS(status="success"))
    monkeypatch.setattr(main.M3U8Exporter, "export", export)
    monkeypatch.setattr(saved_set, "save_result", Mock())
    history = Mock(side_effect=OSError("gesperrt") if end == "history_error" else None)
    monkeypatch.setattr(playlist_selection, "record_successful_export", history)
    monkeypatch.setattr(main.QTimer, "singleShot", Mock())
    grab = Mock()
    monkeypatch.setattr(window, "grab", grab)
    monkeypatch.setattr(window.playlist_panel.table, "rowAt", lambda y: -1)
    window._run_settings = {"collection_set_length": 15}
    for length in (15, 30, 100):
        result = NS(mode="A", tracks=list(range(length)), path_stats=NS(planned=length-1))
        window._save_collection_set(result)
        if length == 15:
            assert " (2)" in Path(export.call_args.args[1]).stem
            assert " (2)" in saved_set.save_result.call_args.args[0].stem
            assert " (2)" in grab.return_value.save.call_args.args[0]
            assert existing.read_bytes() == b"old"
        if length != 100:
            history.assert_not_called()
        if end in ("error", "cancel"):
            window._finish_run(main.RunState.ERROR if end == "error" else main.RunState.CANCELLED, end)
            break
    assert [len(c.args[1]) for c in history.call_args_list] == ([15] if length == 15 else [15, 30, 100])
    if end == "history_error":
        assert "Rotationshistorie nicht aktualisiert" in window.status_bar.status_label.text()
    if length == 15:
        start = Mock()
        monkeypatch.setattr(window, "on_ai_worker_finished", start)
        main.QTimer.singleShot.call_args.args[1]()
        start.assert_not_called()


@pytest.mark.parametrize("ext", [".m3u8", ".hpgset"])
def test_collection_existing_set(window, monkeypatch, tmp_path, ext):
    folder = tmp_path / "Music" / "HPG Gesamtsammlung"
    folder.mkdir(parents=True)
    for suffix in ("", " (2)"):
        (folder / f"A - 100 Tracks{suffix}{ext}").write_text("original")
    window._run_settings = {"collection_set_length": 100}
    result = NS(mode="A", tracks=list(range(100)), path_stats=NS(planned=99))
    export = Mock(return_value=NS(status="success"))
    monkeypatch.setattr(main.M3U8Exporter, "export", export)
    monkeypatch.setattr(saved_set, "save_result", Mock())
    monkeypatch.setattr(playlist_selection, "record_successful_export", Mock())
    monkeypatch.setattr(window, "grab", Mock())
    monkeypatch.setattr(window.playlist_panel.table, "rowAt", lambda y: -1)
    window._save_collection_set(result)
    assert Path(export.call_args.args[1]).stem == "A - 100 Tracks (3)"
    assert saved_set.save_result.call_args.args[0].stem == "A - 100 Tracks (3)"
    assert Path(window.grab.return_value.save.call_args.args[0]).name == "A-100 (3)-001.png"


def test_collection_history_on_followup_failure(window, monkeypatch, tmp_path):
    window._run_settings = {"collection_set_length": 15}
    tracks = [NS(track_id=str(i)) for i in range(15)]
    result = NS(mode="A", tracks=tracks, path_stats=NS(planned=14))
    monkeypatch.setattr(main.M3U8Exporter, "export", Mock(return_value=NS(status="success")))
    monkeypatch.setattr(saved_set, "save_result", Mock())
    monkeypatch.setattr(window, "grab", Mock())
    monkeypatch.setattr(window.playlist_panel.table, "rowAt", lambda y: -1)
    monkeypatch.setattr(main.QTimer, "singleShot", Mock())
    monkeypatch.setattr(window, "on_ai_worker_finished", Mock(side_effect=RuntimeError("Startfehler")))
    window._save_collection_set(result)
    assert not (tmp_path / "history.json").exists()
    main.QTimer.singleShot.call_args.args[1]()
    assert window.run_state == main.RunState.ERROR
    assert playlist_selection.load_history(tmp_path / "history.json")["last_set"] == [t.track_id for t in tracks]


@pytest.mark.parametrize("verified", [False, True])
@pytest.mark.parametrize("wrong", ["bars", "out", "in", "gap", None])
def test_rebuilt_choice(window, monkeypatch, verified, wrong):
    candidate = NS(key=(1,), rang=1, t_out=90, t_in=30, blend_bars=16, overlap_sec=32)
    boundary = NS(index=0, selected=None, snapshots=[candidate], from_occurrence_id="A", to_occurrence_id="B")
    old = NS(boundaries=[boundary], path_stats=NS(planned=2), candidate_choice_snapshot_dict=dict,
             occurrences=[NS(occurrence_id=x, track=NS(filePath=x, bpm=120)) for x in "AB"])
    window.current_generation_result = old
    window.library_panel.verify_audio_box.setChecked(verified)
    plan = NS(mix_out_a=95 if wrong == "out" else 90, mix_in_b=35 if wrong == "in" else 30)
    selected = NS(blend_bars=8 if wrong == "bars" else 16, t_out=90, t_in=30)
    new = NS(path_stats=NS(planned=1 if wrong == "gap" else 2), boundaries=[NS(index=0, selected=selected, recommendation=NS(plan=plan))])
    monkeypatch.setattr(playlist, "rebuild_result_for_order", Mock(return_value=new))
    monkeypatch.setattr(main.candidate_choices, "merke", Mock())
    monkeypatch.setattr(window, "_publiziere_generation_result", Mock())
    monkeypatch.setattr(window.mix_tips_panel, "restore_candidate_selection", Mock())
    monkeypatch.setattr(window, "_start_verified_playlist_edit",
                        lambda a, b, c, commit, selection: window.status_bar.set_status(commit(new)))
    window._on_result_candidate_chosen(0, (1,))
    if wrong:
        main.candidate_choices.merke.assert_not_called()
        window._publiziere_generation_result.assert_not_called()
        window.mix_tips_panel.restore_candidate_selection.assert_called_once_with(0, None)
        assert "nicht" in window.status_bar.status_label.text()
        assert window.current_generation_result is old
    else:
        main.candidate_choices.merke.assert_called_once()
        window._publiziere_generation_result.assert_called_once_with(new)


@pytest.mark.parametrize("three", [False, True])
@pytest.mark.parametrize("variant", ["legacy", "cluster", "swapped", "foreign"])
def test_fit_schema(window, tmp_path, monkeypatch, three, variant):
    schema = server.BEWERTUNG_DREINOTEN_SPALTEN if three else server.BEWERTUNG_KANDIDATEN_SPALTEN
    if variant != "legacy":
        schema += ("foreign" if variant == "foreign" else "mix_cluster_id",)
    if variant == "swapped":
        schema = (*schema[:-2], schema[-1], schema[-2])
    row = ",".join("1" for _ in schema)
    (tmp_path / "bewertung.csv").write_text(",".join(schema) + "\n" + row)
    window._hearing_set_path = str(tmp_path)
    validator = Mock(wraps=rate_transitions.validiere_vollstaendige_dreinotenbewertung)
    monkeypatch.setattr(rate_transitions, "validiere_vollstaendige_dreinotenbewertung", validator)
    valid = variant in ("legacy", "cluster")
    window._update_hearing_buttons()
    assert window.analytics_panel.hearing_fit_button.isEnabled() is valid
    assert validator.called == (valid and three)


def test_open_single_csv_keeps_direct_fit(window, tmp_path):
    (tmp_path / "bewertung.csv").write_text("pair_id,clip,bewertung\np1,a,5\n")
    window._hearing_set_path = str(tmp_path)
    window._update_hearing_buttons()
    assert window.analytics_panel.hearing_fit_button.isEnabled()
    assert window.analytics_panel.hearing_csv_fit_button.isEnabled()


def _apply_done(window, hearing):
    window._hearing_completed(
        dict(ok=True, apply_state=dict(persisted=True, effective_reload=True, error="")), "apply", hearing)
    window._cleanup_hearing_worker(hearing)


def test_resort_is_locked_during_apply_and_refresh_uses_new_weights(window, monkeypatch):
    window.analyzed_raw_tracks = [Track(filePath="A.wav", fileName="A.wav", bpm=120)]
    window.playlist = list(window.analyzed_raw_tracks)
    monkeypatch.setattr(main.candidate_choices, "snapshot", dict)
    monkeypatch.setattr(main, "resolve_run_scoring_context", Mock(return_value="new"))
    starts = []
    monkeypatch.setattr(main.PlaylistGenerationWorker, "start", lambda worker: starts.append(worker.scoring_context))
    window._hearing_worker = hearing = Mock()
    window._hearing_action = "apply"
    assert window.regenerate_loaded_playlist() is False
    assert starts == []
    _apply_done(window, hearing)
    assert starts == ["new"]
    assert window._hearing_refresh_worker is window.playlist_worker
    window._finish_run(main.RunState.ERROR, "Testende")
    window.playlist_worker.finished.emit()
    main.QApplication.processEvents()
    assert starts == ["new"]


def test_apply_during_preview_reports_old_ranking_without_later_run(window, monkeypatch):
    window.analyzed_raw_tracks = [object()]
    start = Mock()
    monkeypatch.setattr(window, "on_ai_worker_finished", start)
    preview = Mock()
    preview.isRunning.return_value = True
    monkeypatch.setattr(window.mix_tips_panel, "_render_workers", [preview])
    window._hearing_worker = hearing = Mock()
    window._hearing_action = "apply"
    _apply_done(window, hearing)
    assert "Ctrl+R" in window.analytics_panel.hearing_status.text()
    preview.isRunning.return_value = False
    window._finish_run(main.RunState.SUCCESS, "Vorschau bereit")
    main.QApplication.processEvents()
    start.assert_not_called()


def test_apply_without_tracks_never_reorders_a_later_set(window, monkeypatch):
    start = Mock()
    monkeypatch.setattr(window, "on_ai_worker_finished", start)
    window.analyzed_raw_tracks = []
    window._hearing_worker = hearing = Mock()
    window._hearing_action = "apply"
    _apply_done(window, hearing)
    window.analyzed_raw_tracks = [object()]
    window._finish_run(main.RunState.SUCCESS, "Vorschau bereit")
    main.QApplication.processEvents()
    start.assert_not_called()


def test_apply_does_not_start_while_run_is_active(window):
    window._set_run_state(main.RunState.PLAYLIST)
    worker = Mock()
    assert window._start_hearing_worker(worker, "apply") is False
    worker.start.assert_not_called()


def test_unexpected_collection_error_releases_the_app(window, monkeypatch):
    window._run_settings = {"collection_set_length": 15}
    result = NS(mode="A", tracks=[NS(track_id=str(i)) for i in range(15)], path_stats=NS(planned=14))
    monkeypatch.setattr(main.M3U8Exporter, "export", Mock(return_value=NS(status="success")))
    monkeypatch.setattr(saved_set, "save_result", Mock())
    monkeypatch.setattr(window, "grab", Mock())
    monkeypatch.setattr(window.playlist_panel.table, "rowAt", lambda y: -1)
    monkeypatch.setattr(main.QTimer, "singleShot", Mock())
    monkeypatch.setattr(window, "on_ai_worker_finished", Mock(side_effect=KeyError("x")))
    window._save_collection_set(result)
    assert window._run_is_active()
    main.QTimer.singleShot.call_args.args[1]()
    assert not window._run_is_active()


@pytest.mark.parametrize("stelle", ["start", "finished.connect"])
def test_failed_hearing_start_does_not_lock_the_app(window, stelle):
    worker = Mock(**{f"{stelle}.side_effect": RuntimeError("Startfehler")})
    assert window._start_hearing_worker(worker, "apply") is False
    assert window._hearing_worker is None and window._hearing_action is None
    assert not window._run_is_active()
    assert "Startfehler" in window.analytics_panel.hearing_status.text()
    assert window.analytics_panel.hearing_open_button.isEnabled()


def test_accepted_weights_during_a_run_are_reported(window, monkeypatch):
    from hpg_core import hearing_panel

    class Dialog:
        def __init__(self, *args, **kwargs):
            pass

        def exec(self):
            window._set_run_state(main.RunState.PLAYLIST)
            return main.QDialog.DialogCode.Accepted

    monkeypatch.setattr(hearing_panel, "HearingCalibrationResultDialog", Dialog)
    start = Mock()
    monkeypatch.setattr(window, "_start_hearing_worker", start)
    window._show_hearing_proposal({"candidate_report": None})
    start.assert_not_called()
    assert "nicht übernommen" in window.analytics_panel.hearing_status.text()
