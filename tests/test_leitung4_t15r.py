"""Hörtestaktionen beim Lauf- und Ergebniswechsel."""

from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QThread

import main
from tests.test_collection_main_integration import window
from tools import hoertest_server


def _publish(window):
    views = window._prepare_uebergangs_views([], {}, [], 2.0, None)
    window._commit_uebergangs_views(views, [], {}, None)


def test_server_stop_bleibt_beim_panelwechsel_erkennbar(window, monkeypatch, tmp_path):
    process = Mock()
    process.state.return_value = main.QProcess.ProcessState.Running
    monkeypatch.setattr(window, "_hearing_process", process)
    window._hearing_set_path = str(tmp_path)
    monkeypatch.setattr(window, "_probe_hearing_server", Mock())
    stop = Mock()
    monkeypatch.setattr(window, "_stop_hearing_server", stop)
    window._on_hearing_server_started(process, "http://127.0.0.1")
    window._set_run_state(main.RunState.PLAYLIST)
    _publish(window)
    button = window.analytics_panel.hearing_server_button
    assert button.text() == "Server beenden"
    assert button.isEnabled()
    button.click()
    stop.assert_called_once_with(process)


def _states(window):
    panel = window.analytics_panel
    return tuple(getattr(panel, f"hearing_{name}_button").isEnabled()
                 for name in ("prepare", "csv_fit", "blind_check", "fit", "audit"))


def test_lauf_ohne_satz_sperrt_nur_betroffene_aktionen(window):
    window._set_run_state(main.RunState.AUDIO)
    assert not any(_states(window))
    panel = window.analytics_panel
    assert panel.hearing_open_button.isEnabled()
    assert panel.hearing_discovery_button.isEnabled()
    assert panel.hearing_blind_button.isEnabled()
    window._set_run_state(main.RunState.SUCCESS)
    assert _states(window) == (True, True, True, False, False)


@pytest.mark.parametrize("complete", [True, False])
def test_laufwechsel_ohne_zusaetzliche_csv_pruefung(window, monkeypatch, tmp_path, complete):
    schema = Mock(return_value=hoertest_server.BEWERTUNG_KANDIDATEN_SPALTEN)
    check = Mock(return_value=complete)
    monkeypatch.setattr(hoertest_server, "bewertungsschema", schema)
    monkeypatch.setattr(window, "_hearing_ratings_complete", check)
    window._hearing_set_path = str(tmp_path)
    window._update_hearing_buttons()
    assert _states(window) == (True, True, True, complete, True)
    window._set_run_state(main.RunState.PLAYLIST)
    assert not any(_states(window))
    _publish(window)
    window._set_run_state(main.RunState.CANCELLING)
    assert not any(_states(window))
    window._set_run_state(main.RunState.CANCELLED)
    assert _states(window) == (True, True, True, complete, True)
    schema.assert_called_once()
    check.assert_called_once()


def test_neue_satzfreigabe_waehrend_lauf_wird_erst_danach_wirksam(window, tmp_path):
    window._set_run_state(main.RunState.PREVIEW)
    (tmp_path / "bewertung.csv").write_text("pair_id,clip,bewertung\np1,a,5\n")
    window._hearing_set_path = str(tmp_path)
    window._update_hearing_buttons()
    assert not any(_states(window))
    window._set_run_state(main.RunState.SUCCESS)
    assert _states(window) == (True, True, True, True, False)


@pytest.mark.parametrize("attribute, state", [
    ("worker", main.RunState.ERROR),
    ("worker", main.RunState.PARTIAL),
    ("playlist_worker", main.RunState.SUCCESS),
    ("playlist_worker", main.RunState.ERROR),
])
def test_hoeraktionen_nach_echtem_threadende(window, qtbot, monkeypatch, tmp_path, attribute, state):
    schema = Mock(return_value=hoertest_server.BEWERTUNG_KANDIDATEN_SPALTEN)
    check = Mock(return_value=True)
    monkeypatch.setattr(hoertest_server, "bewertungsschema", schema)
    monkeypatch.setattr(window, "_hearing_ratings_complete", check)
    window._hearing_set_path = str(tmp_path)
    window._update_hearing_buttons()
    thread = QThread(window)
    setattr(window, attribute, thread)
    analysis = attribute == "worker"
    cleanup = window._cleanup_analysis_worker if analysis else window._cleanup_playlist_worker
    thread.finished.connect(lambda: cleanup(thread))
    window._set_run_state(main.RunState.AUDIO if analysis else main.RunState.PLAYLIST)
    thread.start()
    try:
        qtbot.waitUntil(thread.isRunning)
        window._finish_run(state, "Ergebnis liegt vor")
        assert not any(_states(window))
    finally:
        thread.quit()
        assert thread.wait(3000)
    qtbot.waitUntil(lambda: getattr(window, attribute) is None)
    assert _states(window) == (True,) * 5
    assert window.run_state == state
    schema.assert_called_once()
    check.assert_called_once()


@pytest.mark.parametrize("retired", [False, True])
def test_letzter_renderer_gibt_hoeraktionen_frei(window, retired):
    panel = main.MixTipsPanel() if retired else window.mix_tips_panel
    if retired:
        window._retired_mix_tips_panels.add(panel)
    renderer = Mock(selection=None)
    renderer.isRunning.return_value = True
    renderer.get_temp_dir.return_value = None
    renderer.get_temp_files.return_value = []
    panel._render_workers = [renderer]
    worker = Mock()
    worker.isRunning.return_value = True
    window.playlist_worker = worker
    window._finish_run(main.RunState.SUCCESS, "Playlist fertig")
    worker.isRunning.return_value = False
    window._cleanup_playlist_worker(worker)
    assert not any(_states(window))
    renderer.isRunning.return_value = False
    panel._on_preview_worker_finished(renderer)
    if retired:
        window._finish_retired_mix_tips_panel(panel)
    assert _states(window) == (True, True, True, False, False)
    assert window.run_state == main.RunState.SUCCESS


def test_altes_cleanup_entsperrt_keinen_folgelauf(window):
    worker = Mock()
    window.worker = worker
    window._finish_run(main.RunState.ERROR, "Alte Analyse")
    window._set_run_state(main.RunState.PLAYLIST)
    worker.isRunning.return_value = False
    window._cleanup_analysis_worker(worker)
    assert not any(_states(window))
