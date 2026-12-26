"""Späte start()-Ausnahmen dürfen die Qt-Signalzustellung nicht ersetzen."""

from threading import Event
from unittest.mock import Mock

import pytest

import main
from tests.test_collection_main_integration import window
from tests.test_leitung12_t159 import _abschluss, _set, sichtbar
from tests.test_main_workers import _deliver_current_analysis


@pytest.mark.parametrize("beendet", [False, True], ids=["laufend", "Signale-ausstehend"])
@pytest.mark.parametrize("klasse,attribut,phase", [
    (main.PlaylistGenerationWorker, "playlist_worker", main.RunState.PLAYLIST),
    (main.AIAnalysisWorker, "ai_worker", main.RunState.AI),
    (main.VerifiedPlaylistEditWorker, "_verified_edit_worker", main.RunState.PLAYLIST),
])
def test_spaete_startausnahme_belaesst_abschluss_beim_thread(
    window, sichtbar, qtbot, tmp_path, monkeypatch, klasse, attribut, phase, beendet
):
    neu = _set(tmp_path, "BA")
    erreicht, freigabe = Event(), Event()
    gestartet = []
    original_start = klasse.start
    publish = Mock(wraps=window._publiziere_generation_result)
    finish = Mock(wraps=window._finish_run)
    monkeypatch.setattr(window, "_publiziere_generation_result", publish)
    monkeypatch.setattr(window, "_finish_run", finish)
    monkeypatch.setattr("hpg_core.saved_set.missing_source_paths", lambda result: [])

    def playlist(worker):
        worker.generation_done.emit(neu)

    def run(worker):
        erreicht.set()
        if not freigabe.wait(5):
            return
        if klasse is main.PlaylistGenerationWorker:
            playlist(worker)
        elif klasse is main.VerifiedPlaylistEditWorker:
            worker.result = neu
            worker.audio_evidence = {"fully_confirmed": True}
        # KI übergibt regulär über QThread.finished an den Playlistworker.

    def start(worker):
        gestartet.append(worker)
        original_start(worker)
        if beendet:
            worker.wait(3000)
        else:
            erreicht.wait(3)
        raise RuntimeError("Ausnahme nach Threadübernahme")

    if beendet:
        freigabe.set()
    monkeypatch.setattr(main.PlaylistGenerationWorker, "run", playlist)
    monkeypatch.setattr(klasse, "run", run)
    monkeypatch.setattr(klasse, "start", start)
    try:
        if klasse is main.AIAnalysisWorker:
            window._run_settings.update(ai_enabled=True, ai_provider="Ollama",
                                        ai_model="isoliert", ai_base_url="")
            window._set_run_state(main.RunState.AUDIO)
            window.toolbar.set_generate_enabled(False)
            _deliver_current_analysis(window, list(neu.tracks))
            window._cleanup_analysis_worker(window.worker)
            assert window.playlist_worker is None
        elif klasse is main.VerifiedPlaylistEditWorker:
            window.library_panel.verify_audio_box.setChecked(True)
            window._on_playlist_reordered(tuple(
                item.occurrence_id for item in reversed(sichtbar.occurrences)
            ))
        else:
            # Ctrl+R liest die Oberfläche neu. Das synthetische Set hat keine Messdaten.
            window.library_panel.verify_audio_box.setChecked(False)
            assert window.regenerate_loaded_playlist()

        assert erreicht.is_set() and len(gestartet) == 1
        worker = gestartet[0]
        assert worker.isFinished() is beendet
        assert worker.isRunning() is not beendet
        assert getattr(window, attribut) is worker
        assert window.run_state == phase and window._run_is_active()
        assert window.current_generation_result is sichtbar
        assert not window.regenerate_loaded_playlist()
        publish.assert_not_called()
        finish.assert_not_called()
    finally:
        freigabe.set()
        for thread in gestartet:
            assert thread.wait(3000)

    qtbot.waitUntil(lambda: not window._run_is_active() and window.playlist_worker is None,
                    timeout=5000)
    _abschluss(window, main.RunState.SUCCESS, neu, None)
    publish.assert_called_once_with(neu)
    finish.assert_called_once()
