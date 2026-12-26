"""M9 – Wartungsstart ohne App-Schleife, Worker-Thread oder echte Daten."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

import main
from tests.test_main_workers import _window


@pytest.fixture(scope="module")
def maintenance_branch():
    # Nur den CLI-Zweig laden. Der übrige Bootstrap öffnet produktive Ressourcen.
    tree = ast.parse(Path(main.__file__).read_text(encoding="utf-8-sig"))
    branch = next(node for node in ast.walk(tree) if isinstance(node, ast.If)
                  and "--prepare-library" in ast.unparse(node.test))
    return compile(ast.Module(body=[branch], type_ignores=[]), main.__file__, "exec")


@pytest.mark.parametrize("mode", ["--prepare-library", "--verify-library-cache"])
@pytest.mark.parametrize("scenario", ["snapshot", "folder_lost", "started", "interactive"])
def test_maintenance_start_exit(qtbot, monkeypatch, tmp_path, maintenance_branch, mode, scenario):
    win = _window(qtbot, monkeypatch)
    app = Mock()
    timers = []
    timer = SimpleNamespace(singleShot=lambda delay, callback: timers.append((delay, callback)))
    monkeypatch.setattr(main, "QTimer", timer)
    monkeypatch.setattr(main.QApplication, "exit", app.exit)
    monkeypatch.setattr(main, "get_error_reporter", Mock())
    start = Mock()
    monkeypatch.setattr(main.AnalysisWorker, "start", start)
    snapshot = Mock(return_value={})
    if scenario in ("snapshot", "interactive"):
        snapshot.side_effect = TimeoutError("snapshot locked")
    monkeypatch.setattr(main.candidate_choices, "snapshot", snapshot)
    argv = ["main.py", mode, str(tmp_path)]
    if scenario != "interactive":
        argv.append("--exit-when-done")
    exec(maintenance_branch, dict(vars(main), sys=SimpleNamespace(argv=argv), window=win, app=app))
    if scenario == "folder_lost":
        # Der Ordner war bei der CLI-Prüfung erreichbar, beim Timer nicht mehr.
        monkeypatch.setattr(main.os.path, "isdir", lambda path: False)
    delay, launch = timers.pop(0)
    assert delay == 0
    launch()
    if scenario == "interactive":
        snapshot.assert_called_once()
        app.setQuitOnLastWindowClosed.assert_not_called()
        app.exit.assert_not_called()
        assert not timers
        return
    app.setQuitOnLastWindowClosed.assert_called_once_with(False)
    if scenario == "started":
        start.assert_called_once()
        assert win._exit_when_done is True
        app.exit.assert_not_called()
        assert not timers
        return
    start.assert_not_called()
    if scenario == "snapshot":
        snapshot.assert_called_once()
    assert win._exit_when_done is False
    assert win._exit_code == 1
    assert timers == [(0, win._close_and_exit)]
    with patch.object(win, "close", side_effect=[False, True]):
        timers.pop()[1]()
        app.exit.assert_not_called()
        assert timers == [(100, win._close_and_exit)]
        timers.pop()[1]()
    app.exit.assert_called_once_with(1)
    assert not timers
