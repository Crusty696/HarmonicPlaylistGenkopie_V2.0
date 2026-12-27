"""Synchrone Startfehler vor Übernahme durch den jeweiligen QThread."""

from unittest.mock import Mock

import pytest

import main
from tests.fixtures.track_factories import make_track
from tests.test_collection_main_integration import window
from tests.test_main_workers import _deliver_current_analysis, _wait_playlist_worker
from tests.test_transition_repair import make_set


class Startfehler(RuntimeError):
    pass


def _set(tmp_path, namen):
    return make_set(*(make_track(filePath=str(tmp_path / f"{name}.wav"),
                                 fileName=name, title=name, bpm=128)
                      for name in namen))


@pytest.fixture
def sichtbar(window, tmp_path):
    alt = _set(tmp_path, "AB")
    window._run_settings = dict(folder=str(tmp_path), strategy="Harmonic Flow",
                                advanced_params={}, bpm_tolerance=2.0, ai_enabled=False)
    window.analyzed_raw_tracks = list(alt.tracks)
    window._publiziere_generation_result(alt)
    window._finish_run(main.RunState.SUCCESS, "Bisheriges Set")
    _sichtbar(window, alt)
    return alt


def _gleiches_set(aktuell, erwartet, identisch=True):
    if identisch:
        return aktuell is erwartet
    return (
        aktuell is not None
        and aktuell.run_id == erwartet.run_id
        and aktuell.tracks == erwartet.tracks
        and aktuell.occurrences == erwartet.occurrences
        and aktuell.boundaries == erwartet.boundaries
        and aktuell.recommendations == erwartet.recommendations
    )


def _sichtbar(window, result, identisch=True):
    panel = window.playlist_panel
    assert _gleiches_set(window.current_generation_result, result, identisch=identisch)
    assert panel._table_stack.currentWidget() is panel.table
    assert [panel.table.item(i, 1).text() for i in range(panel.table.rowCount())] == [
        track.title for track in result.tracks
    ]


def _abschluss(window, state, result, fehler, identisch=True):
    panel = window.playlist_panel
    checks = {
        f"Zustand {window.run_state.value} statt {state.value}": window.run_state == state,
        "KI gehalten": window.ai_worker is None,
        "Playlistworker gehalten": window.playlist_worker is None,
        "Prüfworker gehalten": window._verified_edit_worker is None,
        "Lauf aktiv": not window._run_is_active(),
        "Erzeugen gesperrt": window.toolbar.generate_btn.isEnabled(),
        "anderes Set": _gleiches_set(window.current_generation_result, result, identisch=identisch),
        "Set-Tabelle verdeckt": panel._table_stack.currentWidget() is panel.table,
        "Startfehler entweicht": fehler is None,
    }
    probleme = [grund for grund, ok in checks.items() if not ok]
    assert not probleme, ", ".join(probleme)
    _sichtbar(window, result, identisch=identisch)


def _aufruf(start, action):
    fehler = None
    try:
        action()
    except Startfehler as exc:
        fehler = exc
    start.assert_called_once()
    return fehler


def test_playlist_startfehler_stellt_sichtbares_set_wieder_her(window, sichtbar, monkeypatch):
    start = Mock(side_effect=Startfehler("Playlist blockiert"))
    monkeypatch.setattr(main.PlaylistGenerationWorker, "start", start)
    fehler = _aufruf(start, window.regenerate_loaded_playlist)
    _abschluss(window, main.RunState.ERROR, sichtbar, fehler)


def test_pruefstartfehler_laesst_reihenfolge_und_freigabe(window, sichtbar, monkeypatch):
    window.library_panel.verify_audio_box.setChecked(True)
    start = Mock(side_effect=Startfehler("Prüfung blockiert"))
    monkeypatch.setattr(main.VerifiedPlaylistEditWorker, "start", start)
    ids = tuple(item.occurrence_id for item in reversed(sichtbar.occurrences))
    fehler = _aufruf(start, lambda: window._on_playlist_reordered(ids))
    _abschluss(window, main.RunState.SUCCESS, sichtbar, fehler)


@pytest.mark.parametrize("beim_start", [False, True], ids=["Lauffehler", "Startfehler"])
def test_ki_fehler_fuehrt_einmal_zur_teilweisen_playlist(
    window, sichtbar, monkeypatch, tmp_path, qtbot, beim_start
):
    neu = _set(tmp_path, "CD")
    generate = Mock(return_value=neu)
    monkeypatch.setattr("hpg_core.playlist.generate_playlist_result", generate)
    window._run_settings.update(ai_enabled=True, ai_provider="Ollama",
                                ai_model="isoliert", ai_base_url="")
    window._set_run_state(main.RunState.AUDIO)
    window.toolbar.set_generate_enabled(False)

    def ki():
        _sichtbar(window, sichtbar)
        if beim_start:
            raise Startfehler("KI blockiert")
        worker = window.ai_worker
        worker.failure_reason = "KI blockiert"
        worker.failed.emit(worker.failure_reason)
        worker.finished.emit()

    start = Mock(side_effect=ki)
    monkeypatch.setattr(main.AIAnalysisWorker, "start", start)
    fehler = _aufruf(start, lambda: _deliver_current_analysis(window, list(neu.tracks)))
    window._cleanup_analysis_worker(window.worker)
    _wait_playlist_worker(qtbot, window)
    _abschluss(window, main.RunState.PARTIAL, neu, fehler, identisch=False)
    generate.assert_called_once()
    assert "KI-Anreicherung unvollstaendig" in window.status_bar.status_label.text()
