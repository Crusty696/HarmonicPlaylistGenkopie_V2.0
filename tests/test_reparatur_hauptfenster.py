"""Regressionen der Hauptfenster-Reparatur vom 26.12.2026."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

import main
from hpg_core import hearing_managed, hearing_panel, saved_set
from tests.test_main_workers import _window, _rec_mit_kandidaten


@pytest.fixture
def win(qtbot, monkeypatch):
    monkeypatch.setattr(main.QMessageBox, "warning", Mock())
    monkeypatch.setattr(main.QMessageBox, "information", Mock())
    return _window(qtbot, monkeypatch)


def test_settings(win, qtbot, monkeypatch):
    win.library_panel.verify_audio_box.setChecked(False)
    win.library_panel.analysis_workers_box.setValue(1)
    restored = _window(qtbot, monkeypatch, win._settings)
    assert not restored.library_panel.verify_audio_box.isChecked()
    assert restored.library_panel.analysis_workers_box.value() == 1
    assert win._validated_ui_state({"version": 1, "playlist_length": 15}) == {"playlist_length": 15}


def test_hearing_cache(win, tmp_path, monkeypatch):
    config = NS(source_roots=[tmp_path])
    dialog = NS(config=config, exec=lambda: main.QDialog.DialogCode.Accepted)
    monkeypatch.setattr(hearing_panel, "HearingPrepareDialog", Mock(return_value=dialog))
    monkeypatch.setattr(win.library_panel, "set_folder_path", Mock())
    monkeypatch.setattr(win, "start_analysis", Mock(return_value=True))
    win._prepare_hearing_set()
    win.start_analysis.assert_called_once_with(cache_policy="reuse", _hearing_config=config)


def test_snapshot(win, tmp_path, monkeypatch):
    worker = NS(folder_path=tmp_path)
    monkeypatch.setattr(win, "worker", worker)
    win._hearing_analysis_pending = (None, worker, 0)
    freeze = Mock(return_value=("cache",))
    monkeypatch.setattr(hearing_managed, "freeze_tracks", freeze)
    win._capture_hearing_analysis([1], worker)
    freeze.assert_called_once_with([1], str(tmp_path.resolve()))


@pytest.mark.parametrize("method", ["_open_hearing_set", "_discover_hearing_sets"])
def test_managed_root(win, method, monkeypatch):
    choose = Mock(return_value="")
    monkeypatch.setattr(main.QFileDialog, "getExistingDirectory", choose)
    getattr(win, method)()
    assert choose.call_args.args[-1] == str(hearing_managed.managed_root())


def test_genres_wait(win, tmp_path, monkeypatch, qtbot):
    panel = win.library_panel
    panel.current_folder = str(tmp_path)
    panel._genre_want = (str(tmp_path), False, False)
    panel._genre_read = (Mock(is_alive=Mock(side_effect=[True, False])), [[]], panel._genre_want)
    worker = Mock(side_effect=AssertionError("zu früh"))
    monkeypatch.setattr(main, "AnalysisWorker", worker)
    win.start_analysis()
    assert not worker.called
    monkeypatch.setattr(panel.track_filter, "mixed_worlds", lambda: ["Techno", "Psytrance"])
    panel._poll_genre_read()
    qtbot.waitUntil(lambda: main.QMessageBox.information.called, timeout=500)
    assert not worker.called


def test_three_filter(win, tmp_path, monkeypatch):
    panel = win.library_panel
    panel.current_folder = str(tmp_path)
    panel.three_sets_box.setChecked(True)
    monkeypatch.setattr(panel.track_filter, "selected_genres", lambda: ["Psytrance"])
    monkeypatch.setattr(main, "AnalysisWorker", Mock(side_effect=AssertionError("zu früh")))
    assert not win.start_analysis()
    assert main.QMessageBox.information.called


def test_three_active(win, monkeypatch):
    win._run_settings = {"collection_set_length": 15}
    win._set_run_state(main.RunState.PLAYLIST)
    worker = NS(verify_audio=True, audio_evidence={"technically_confirmed": True})
    win.playlist_worker = worker
    monkeypatch.setattr(win, "_publiziere_generation_result", Mock())
    monkeypatch.setattr(win, "_save_collection_set", Mock())
    monkeypatch.setattr(saved_set, "missing_source_paths", lambda result: [])
    try:
        win._on_playlist_generation_done(NS(tracks=[1, 2]), worker)
        win._save_collection_set.assert_called_once()
        assert win.run_state == main.RunState.PLAYLIST
    finally:
        win.playlist_worker = None
        win.run_state = main.RunState.IDLE


def test_no_folder(win):
    win._finish_run(main.RunState.ERROR, "Fehler")
    assert not win.library_panel.start_button.isEnabled()


def test_export_busy(win, monkeypatch):
    win.playlist = [1]
    choose = Mock(return_value=("", ""))
    monkeypatch.setattr(main.QFileDialog, "getSaveFileName", choose)
    monkeypatch.setattr(win, "_export_snapshot", Mock())
    win._set_run_state(main.RunState.AUDIO)
    win.export_playlist()
    win._set_run_state(main.RunState.IDLE)
    assert not choose.called


def test_export_refresh(win):
    win.playlist_panel.export_button.setEnabled(True)
    win._hearing_refresh_worker = object()
    win._finish_run(main.RunState.ERROR, "Fehler")
    assert not win.playlist_panel.export_button.isEnabled()


def test_open_playlist(win, monkeypatch):
    monkeypatch.setattr(saved_set, "load_result", lambda path: NS(tracks=[1]))
    monkeypatch.setattr(saved_set, "missing_source_paths", lambda result: [])
    monkeypatch.setattr(win, "_publiziere_generation_result", Mock())
    win.open_saved_set("a.hpgset")
    assert win.content_stack.currentWidget() is win.playlist_panel


def test_restart(win):
    win._run_settings = {"verify_audio": True}
    win._replacement_excluded.add("x")
    win._analysis_issues = (1,)
    win.library_panel.strategy_combo.setCurrentText("Peak-Time")
    win.restart_app()
    assert not win._run_settings and not win._replacement_excluded and not win._analysis_issues
    assert win.current_playlist_mode == win.library_panel.strategy_combo.currentText()


def test_restart_busy(win):
    win.playlist = [1]
    win._hearing_native_active = True
    win.restart_app()
    win._hearing_native_active = False
    assert win.playlist == [1]


def test_server_failure(win):
    win._hearing_process = Mock()
    win._hearing_port_attempts = 4
    win.analytics_panel.hearing_open_button.setEnabled(False)
    win._hearing_server_failed(win._hearing_process)
    assert win.analytics_panel.hearing_open_button.isEnabled()


def test_empty_hearing_path(win, monkeypatch):
    schema = Mock()
    monkeypatch.setattr("tools.hoertest_server.bewertungsschema", schema)
    win._update_hearing_buttons()
    assert not schema.called


def test_warning(win):
    win._on_dependencies_checked(False, False, True, "Ollama")
    win.status_bar.set_status("Bereit")
    assert not win.status_bar.toolTip()
    assert "#2b1f1a" not in win.status_bar.styleSheet()


def test_drop(win):
    event = Mock()
    event.mimeData.return_value.urls.return_value = [main.QUrl("https://example.org")]
    win.library_panel.dropEvent(event)
    assert not win.library_panel.current_folder


def test_direction(win):
    panel = win.library_panel.advanced_params
    panel.apply_strategy_support("Context Flow")
    panel.energy_direction.setCurrentIndex(panel.energy_direction.findData("Build Up"))
    assert not panel.peak_position_slider.isEnabled()
    assert "Position des Höhepunkts" not in panel.energy_strategy_hint.text()
    panel.energy_direction.setCurrentIndex(panel.energy_direction.findData("Auto"))
    assert panel.peak_position_slider.isEnabled()


def test_timeline_peak(win, monkeypatch):
    from hpg_core.playlist_results import GraphStats, PathStats, PlaylistGenerationResult

    win._published_settings = {"strategy": "Peak-Time", "advanced_params": {"peak_position": 40}}
    capture = Mock()
    monkeypatch.setattr(main.TimelinePanel, "set_timeline", capture)
    result = PlaylistGenerationResult(
        run_id="peak-test",
        mode="Peak-Time",
        tracks=(),
        occurrences=(),
        boundaries=(),
        metrics=(),
        recommendations=(),
        quality=(),
        scoring_context=(),
        candidate_choice_snapshot=(),
        graph_stats=GraphStats(0, 0, 0, 0, 0, 0, 0, 0),
        path_stats=PathStats(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0.0),
        bpm_tolerance=2.0,
    )
    views = win._prepare_uebergangs_views([], {}, [], 2, {}, result)
    for view in views:
        view.deleteLater()
    assert capture.call_args.args[2]["peak_position"] == 40


def test_disconnect(win, monkeypatch):
    called = Mock()
    monkeypatch.setattr(win, "_replace_marked_tracks", called)
    views = win._prepare_uebergangs_views([], {}, [], 2, {})
    win._disconnect_publication_signals(views[0], views[1], views[-1])
    views[0].replace_requested.emit()
    for view in views:
        view.deleteLater()
    assert not called.called


def test_lazy_cards(win):
    panel = win.mix_tips_panel
    recs = [_rec_mit_kandidaten(i) for i in range(5)]
    panel.set_recommendations(recs)
    panel.setup_transition_previews(recs)
    assert len(panel._kandidaten_tabellen) == 1
    panel.select_transition(4)
    assert 4 in panel._kandidaten_tabellen and panel._preview_buttons[4].parent() is panel._detail_cards[4]


def test_wheel_gap(qtbot, monkeypatch):
    wheel = main.CamelotWheelWidget()
    qtbot.addWidget(wheel)
    tracks = [NS(camelotCode=key) for key in ("8A", "", "9A", "10A", "8A")]
    wheel.set_playlist(tracks)
    edges = []
    monkeypatch.setattr(wheel, "_edge_color", lambda a, b, i: edges.append(i) or main.QColor("red"))
    wheel.grab()
    assert edges == [2, 3]


def test_wheel_repeat(qtbot):
    wheel = main.CamelotWheelWidget()
    qtbot.addWidget(wheel)
    wheel.set_playlist([NS(camelotCode=k) for k in ("8A", "9A", "8A")])
    assert not wheel.toolTip()


def test_index(win, monkeypatch):
    import hpg_core.ui.transition_display as display
    calls = Mock(wraps=display.recommendations_by_index)
    monkeypatch.setattr(display, "recommendations_by_index", calls)
    rec = _rec_mit_kandidaten()
    win.playlist_panel.set_playlist_data([rec.from_track, rec.to_track], {}, [rec])
    assert calls.call_count <= 1


def test_eviction(win):
    panel = win.mix_tips_panel
    panel._preview_cache_limit = 1
    panel._preview_widgets[0] = Mock()
    button = panel._preview_buttons[0] = main.QPushButton()
    button.setEnabled(False)
    panel._on_clip_ready(0, "", source_signature=(1, 2))
    panel._on_clip_ready(1, "", source_signature=(2, 3))
    assert button.isEnabled() and "geladen" not in button.text()
    assert 0 not in panel._preview_widgets


@pytest.mark.parametrize("changed", [True, False])
def test_queue_failure(win, monkeypatch, changed):
    panel = win.mix_tips_panel
    base = win.current_generation_result = object()
    selected = NS(boundary_index=0, playlist=object())
    monkeypatch.setattr(panel, "_preview_source_signature", lambda i: 2 if changed else 1)
    monkeypatch.setattr(win, "_publiziere_generation_result", Mock(side_effect=ValueError("Fehler")))
    button = panel._preview_buttons[1] = main.QPushButton()
    button.setEnabled(False)
    win._on_render_reserve_ready((base, selected, [], 0, (1,), 1))
    assert button.isEnabled()


@pytest.mark.parametrize("action", ["insert", "replace", "positions"])
def test_loaded_pool(win, monkeypatch, action):
    from hpg_core.playlist_selection import song_key
    tracks = [_rec_mit_kandidaten().from_track]
    win.current_generation_result = NS(tracks=tracks)
    win._repair_library = tracks
    win._replacement_from_cache = True
    dialog = Mock()
    constructor = Mock(return_value=dialog)
    monkeypatch.setattr("hpg_core.ui.transition_repair.TransitionRepairDialog", constructor)
    monkeypatch.setattr(win, "_transition_history", lambda: {})
    win._on_transition_repair_requested(0, action)
    assert constructor.call_args.args[3] is None
    assert song_key(tracks[0]) in dialog.worker.excluded


def test_loaded_history(win, monkeypatch):
    win._replacement_from_cache = True
    path = Mock(side_effect=AssertionError("Historie eines fremden Sets"))
    monkeypatch.setattr(win, "_last_songs_file", path)
    assert not win._songs_before([])
    win._remember_songs([], replacing=[])


def test_membership(win, monkeypatch):
    win._run_settings = {"preserve_playlist_membership": True}
    win.playlist = [NS(track_id="a"), NS(track_id="b")]
    publish = Mock(side_effect=AssertionError("Titel verloren"))
    monkeypatch.setattr(win, "_publiziere_generation_result", publish)
    monkeypatch.setattr(win, "_finish_run", Mock())
    win._on_playlist_generation_done(NS(tracks=win.playlist[:1]))
    assert not publish.called


def test_audio_reorder(win, monkeypatch):
    win.library_panel.verify_audio_box.setChecked(False)
    win._run_settings = {"verify_audio": True}
    rec = _rec_mit_kandidaten()
    win.current_generation_result = NS(
        tracks=(rec.from_track, rec.to_track), candidate_choice_snapshot_dict=lambda: {}
    )
    start = Mock()
    monkeypatch.setattr(win, "_start_verified_playlist_edit", start)
    monkeypatch.setattr("hpg_core.playlist.rebuild_result_for_order", Mock())
    monkeypatch.setattr(win, "_publiziere_generation_result", Mock())
    monkeypatch.setattr("hpg_core.verified_playlist.weak_transition_count", lambda result: 0)
    win._on_playlist_reordered((("run", 1), ("run", 0)))
    start.assert_called_once()


def test_cached_hearing_set(win, tmp_path, monkeypatch):
    from tests.hearing_e2e_fixtures import producer_fixture

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "app"))
    fixture, tracks, _ = producer_fixture(tmp_path, count=1)
    root = fixture.source_roots[0]
    config = hearing_managed.managed_config(root, mode="einzel", count=1, seed=fixture.seed)
    for track in tracks:
        track.analysis_origin = "cache"
    source = Mock(folder_path=str(root))
    win.worker = source
    win._hearing_analysis_pending = (config, source, win._run_id)
    win._set_run_state(main.RunState.AUDIO)
    win.analysis_finished(tracks, {}, source)
    win.worker = None
    start = Mock()
    monkeypatch.setattr(win, "_start_hearing_worker", start)
    win._resume_hearing_analysis(source)
    worker, action = start.call_args.args
    assert action == "prepare"
    results = []
    worker.completed.connect(results.append)
    worker.run()
    assert results[0]["ok"], results[0]["output"]
    assert results[0]["analysis_origin"] == "cache"
    assert (config.output_dir / "hearing_source_manifest.json").is_file()


def test_history_error_stops_repair(win, monkeypatch, tmp_path):
    file = tmp_path / "bad.json"
    file.write_text("{", encoding="utf8")
    monkeypatch.setattr(win, "_last_songs_file", lambda: file)
    win.current_generation_result = NS(tracks=[_rec_mit_kandidaten().from_track])
    win._repair_library = ()
    dialog = Mock()
    monkeypatch.setattr("hpg_core.ui.transition_repair.TransitionRepairDialog", dialog)
    monkeypatch.setattr(win, "_transition_history", lambda: {})
    win._on_transition_repair_requested(0, "insert")
    assert not dialog.called
    assert "Titelliste" in win.status_bar.status_label.text()


def test_collection_restores_settings(win, monkeypatch, tmp_path):
    panel = win.library_panel
    panel.current_folder = str(tmp_path)
    panel.verify_audio_box.setChecked(False)
    panel.playlist_length_box.setValue(62)
    panel.three_sets_box.setChecked(True)
    monkeypatch.setattr(main.AnalysisWorker, "start", Mock())
    assert win.start_analysis()
    assert win._run_settings["playlist_length"] == 15
    assert win._run_settings["verify_audio"]
    win._finish_run(main.RunState.CANCELLED, "Abgebrochen")
    assert win._run_settings["playlist_length"] == panel.playlist_length_box.value() == 62
    assert win._run_settings["verify_audio"] is panel.verify_audio_box.isChecked() is False
    assert "collection_set_length" not in win._run_settings


def test_ram_eviction(win, monkeypatch):
    panel = win.mix_tips_panel
    monkeypatch.setattr("hpg_core.hearing_playback.MAX_PLAYBACK_BYTES", 5)
    for index in (0, 1):
        panel._preview_widgets[index] = Mock()
        panel._preview_buttons[index] = main.QPushButton()
        panel._show_ram_preview(index, b"123", (), 1, None, source_signature=(1, 2))
    assert 0 not in panel._preview_widgets and 0 not in panel._ram_preview_sources
    assert panel._preview_buttons[0].isEnabled()
    assert "geladen" not in panel._preview_buttons[0].text()
    assert 1 in panel._preview_widgets


def test_audio_candidate(win, monkeypatch):
    win.library_panel.verify_audio_box.setChecked(False)
    win._published_settings = {"verify_audio": True}
    candidate = NS(key=(1,), rang=1, t_out=90, t_in=30, blend_bars=16, overlap_sec=32)
    boundary = NS(index=0, selected=None, snapshots=[candidate], from_occurrence_id="A", to_occurrence_id="B")
    win.current_generation_result = NS(
        boundaries=[boundary], candidate_choice_snapshot_dict=dict,
        occurrences=[NS(occurrence_id=x, track=NS(filePath=x, bpm=120)) for x in "AB"])
    monkeypatch.setattr(win, "_start_verified_playlist_edit", Mock())
    monkeypatch.setattr(win, "_commit_result_candidate_choice", Mock())
    win._on_result_candidate_chosen(0, (1,))
    win._start_verified_playlist_edit.assert_called_once()
    win._commit_result_candidate_choice.assert_not_called()


def test_cancel_pending_genres(win, tmp_path, monkeypatch):
    panel = win.library_panel
    panel.current_folder = str(tmp_path)
    panel._genre_want = (str(tmp_path), False, False)
    panel._genre_read = (Mock(is_alive=Mock(return_value=True)), [], panel._genre_want)
    worker = Mock()
    monkeypatch.setattr(main, "AnalysisWorker", worker)
    assert win.start_analysis()
    assert win.run_state == main.RunState.AUDIO
    win.cancel_analysis()
    panel.genres_ready.emit(str(tmp_path))
    assert win.run_state == main.RunState.CANCELLED and not worker.called


@pytest.fixture
def locked_wav(tmp_path, monkeypatch):
    directory = tmp_path / "preview"
    directory.mkdir()
    clip = directory / "locked.wav"
    clip.write_bytes(b"test")
    gate = NS(locked=True, attempts=0)
    remove = main.os.remove

    def guarded(path, *args, **kwargs):
        if str(path) == str(clip):
            gate.attempts += 1
            if gate.locked:
                raise PermissionError("Player hält WAV offen")
        return remove(path, *args, **kwargs)

    monkeypatch.setattr(main.os, "remove", guarded)
    return clip, gate


def test_locked_wav_worker(win, locked_wav, qtbot):
    clip, gate = locked_wav
    panel = win.mix_tips_panel
    worker = main.TransitionRenderWorker([])
    worker._temp_dir = str(clip.parent)
    worker._temp_files = [str(clip)]
    panel._render_worker = worker
    panel._render_workers = [worker]
    panel._on_preview_worker_finished(worker)
    assert gate.attempts and clip.exists()
    gate.locked = False
    qtbot.waitUntil(lambda: not clip.parent.exists(), timeout=1500)


def test_locked_wav_active(win, locked_wav, qtbot):
    clip, gate = locked_wav
    panel = win.mix_tips_panel
    panel._preview_temp_dirs.add(str(clip.parent))
    panel._remove_preview_path(str(clip))
    panel._preview_cache[1] = str(clip)
    gate.locked = False
    qtbot.wait(400)
    panel._remove_preview_path(str(clip))
    assert clip.exists() and gate.attempts == 1
    panel._cleanup_existing_previews()
    assert not clip.parent.exists()


def test_locked_wav_close_after_swap(win, locked_wav):
    clip, gate = locked_wav
    panel = win.mix_tips_panel
    panel._preview_temp_dirs.add(str(clip.parent))
    panel._preview_cache[0] = str(clip)
    win._verteile_uebergaenge([], 2, {})
    assert panel is not win.mix_tips_panel and clip.exists()
    gate.locked = False
    win.close()
    assert not clip.parent.exists()


@pytest.mark.skipif(main.os.name != "nt", reason="Windows-Dateifreigabe")
def test_locked_wav_windows_handle(win, tmp_path, qtbot):
    directory = tmp_path / "player"
    directory.mkdir()
    clip = directory / "preview.wav"
    clip.write_bytes(b"temporary preview")
    panel = win.mix_tips_panel
    panel._preview_temp_dirs.add(str(directory))
    with clip.open("rb"):
        panel._remove_preview_path(str(clip))
        assert clip.exists()
        qtbot.wait(350)
        assert clip.exists()
    qtbot.waitUntil(lambda: not directory.exists(), timeout=2500)


@pytest.mark.parametrize("action", ["positions", "replace"])
@pytest.mark.parametrize("available, reload_failed", [(True, False), (False, False), (True, True)])
def test_review_export_after_repair(win, tmp_path, monkeypatch, action, available, reload_failed):
    from tests.fixtures.track_factories import make_track
    from tests.test_transition_repair import make_set

    def track(name):
        return make_track(filePath=str(tmp_path / name), fileName=name, bpm=128.)

    first, missing, replacement = map(track, ("first.wav", "missing.wav", "replacement.wav"))
    (tmp_path / "first.wav").write_bytes(b"source")
    if available:
        (tmp_path / "replacement.wav").write_bytes(b"source")
    original = make_set(first, missing)
    proposal = make_set(first, replacement)
    monkeypatch.setattr(saved_set, "load_result", lambda path: original)
    win.open_saved_set("original.hpgset")
    assert win.current_generation_result is original and win._export_blocked
    if reload_failed:
        with monkeypatch.context() as reload_patch:
            reload_patch.setattr("hpg_core.candidate_preferences.reset_cache", Mock(side_effect=ValueError("Reload")))
            win._refresh_hearing_ranking()
        assert "Reload fehlgeschlagen" in win.analytics_panel.hearing_status.text()
    dialog = Mock()
    dialog.exec.return_value = main.QDialog.DialogCode.Accepted
    dialog.worker.proposal = proposal
    dialog.worker.proofs = []
    dialog.worker.removed = set()
    dialog.worker.isRunning.return_value = False
    monkeypatch.setattr("hpg_core.ui.transition_repair.TransitionRepairDialog", Mock(return_value=dialog))
    monkeypatch.setattr("hpg_core.verified_playlist._assert_current_observations", Mock())
    monkeypatch.setattr(win, "_transition_history", dict)
    monkeypatch.setattr(win, "_count_new_transitions", Mock())
    win._on_transition_repair_requested((1,) if action == "positions" else 0, action)
    assert win.current_generation_result is proposal
    enabled = available and not reload_failed
    assert win.playlist_panel.export_button.isEnabled() == enabled
    assert win.toolbar.export_btn.isEnabled() == enabled
    choose = Mock(return_value=("", ""))
    monkeypatch.setattr(main.QFileDialog, "getSaveFileName", choose)
    win.export_playlist()
    assert choose.called == enabled


@pytest.mark.skipif(main.os.name != "nt", reason="Windows-Pfadvergleich")
def test_review_genre_case(win, tmp_path, monkeypatch):
    win._pending_genre_start = (str(tmp_path).upper(), "reuse", main.RunState.IDLE)
    win._set_run_state(main.RunState.AUDIO)
    start = Mock()
    monkeypatch.setattr(win, "start_analysis", start)
    win._resume_genre_start(str(tmp_path).lower())
    start.assert_called_once_with(cache_policy="reuse")


def test_review_restart_pending(win, tmp_path, monkeypatch):
    win._pending_genre_start = (str(tmp_path), "reuse", main.RunState.IDLE)
    win._set_run_state(main.RunState.AUDIO)
    start = Mock()
    monkeypatch.setattr(win, "start_analysis", start)
    win.restart_app()
    assert win._pending_genre_start is None and win.run_state == main.RunState.CANCELLED
    win.library_panel.genres_ready.emit(str(tmp_path))
    start.assert_not_called()


def test_review_theme_warning(win, monkeypatch):
    win._on_dependencies_checked(False, False, False, "Ollama")
    old = main.COLORS["bg_sidebar"]
    for key, value in list(main.COLORS.items()):
        if value == old:
            monkeypatch.setitem(main.COLORS, key, "#123abc")
    win._refresh_theme("Test")
    win.status_bar.set_status("Bereit")
    assert "#123abc" in win.status_bar.styleSheet()
    assert not win.status_bar.toolTip()
