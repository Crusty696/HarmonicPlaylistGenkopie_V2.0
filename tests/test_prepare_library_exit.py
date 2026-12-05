"""Unbeaufsichtigte Bibliotheksvorbereitung beendet die App mit passendem Exitcode."""

from unittest.mock import MagicMock

import pytest

import main
from main import MainWindow, RunState


@pytest.mark.parametrize(
    "state,code",
    [(RunState.SUCCESS, 0), (RunState.PARTIAL, 2), (RunState.ERROR, 1)],
)
def test_abschluss_plant_beenden_mit_exitcode(monkeypatch, state, code):
    timer = MagicMock()
    monkeypatch.setattr(main, "QTimer", timer)
    window = MagicMock()
    window._hearing_refresh_worker = None
    window._exit_when_done = True

    MainWindow._finish_run(window, state, "fertig")

    assert window._exit_code == code
    assert window._exit_when_done is False
    timer.singleShot.assert_called_once_with(0, window._close_and_exit)


def test_abschluss_ohne_schalter_laesst_app_offen(monkeypatch):
    timer = MagicMock()
    monkeypatch.setattr(main, "QTimer", timer)
    window = MagicMock()
    window._hearing_refresh_worker = None
    window._exit_when_done = False

    MainWindow._finish_run(window, RunState.SUCCESS, "fertig")

    timer.singleShot.assert_not_called()


@pytest.mark.parametrize("closed", [True, False])
def test_beenden_wartet_auf_geschlossenes_fenster(monkeypatch, closed):
    timer, application = MagicMock(), MagicMock()
    monkeypatch.setattr(main, "QTimer", timer)
    monkeypatch.setattr(main, "QApplication", application)
    window = MagicMock()
    window.close.return_value = closed
    window._exit_code = 2

    MainWindow._close_and_exit(window)

    if closed:
        application.exit.assert_called_once_with(2)
        timer.singleShot.assert_not_called()
    else:
        application.exit.assert_not_called()
        timer.singleShot.assert_called_once_with(100, window._close_and_exit)
