"""Wartungszweig mit echtem Qt-Exit und isoliertem, synthetischem Analysepool."""
import ast
import errno
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def _run_maintenance():
    import main
    from PyQt6.QtCore import QSettings
    from hpg_core.models import Track

    root = Path(sys.argv[2])
    scenario = os.environ["HPG_TEST_MAINTENANCE_CASE"]
    observed = {"denied": [], "requested": []}
    scandir = os.scandir

    def scan(path):
        if (scenario.startswith("denied") and isinstance(path, (str, os.PathLike))
                and Path(path) == root / "nested"):
            observed["denied"].append(str(path))
            raise PermissionError(errno.EACCES, "Zugriff verweigert", str(path))
        return scandir(path)

    class Pool:
        def __init__(self, **kwargs):
            pass

        def analyze_files(self, files, *, cache_policy, **kwargs):
            observed["policy"] = cache_policy
            observed["requested"] = sorted(Path(path).name for path in files)
            result = []
            for path in files:
                if scenario == "missing_result" and Path(path).name == "inside.wav":
                    continue
                track = Track(path, Path(path).name, bpm=128., duration=120.,
                              analysis_mode="librosa_full_or_tail")
                track.analysis_origin = "cache"
                result.append(track)
            return result

    # Nur den aktuellen CLI-Zweig samt sys.exit(app.exec()) ausführen.
    # Der übrige Bootstrap würde den Cache und native Dienste initialisieren.
    tree = ast.parse(Path(main.__file__).read_text(encoding="utf-8-sig"))
    # A separate __main__ guard initializes the private JIT directory.
    # Select the unique CLI branch, independent of the order of those guards.
    (startup, index), = [
        (guard, i)
        for guard in tree.body if isinstance(guard, ast.If)
        and ast.unparse(guard.test) == "__name__ == '__main__'"
        for i, node in enumerate(guard.body) if isinstance(node, ast.If)
        and "--prepare-library" in ast.unparse(node.test)
        and "--verify-library-cache" in ast.unparse(node.test)
    ]
    cli = ast.Module(body=startup.body[index:], type_ignores=[])
    main.ParallelAnalyzer = Pool
    main.MainWindow.check_dependencies_and_warn = lambda self: None
    app = main.QApplication([sys.argv[0]])
    window = main.MainWindow(settings=QSettings(
        str(root.parent / "ui.ini"), QSettings.Format.IniFormat))
    os.scandir = scan

    def report():
        observed.update(state=window.run_state.value, status=window.status_bar.status_label.text(),
                        issues=[issue.code for issue in window._analysis_issues])
        print("MAINTENANCE " + json.dumps(observed), flush=True)

    app.aboutToQuit.connect(report)
    exec(compile(cli, main.__file__, "exec"), dict(vars(main), app=app, window=window))


@pytest.mark.parametrize("mode,policy", [
    ("--prepare-library", "reuse"), ("--verify-library-cache", "only")])
@pytest.mark.parametrize("scenario", ["denied_sibling", "readable", "missing_result", "denied_only"])
def test_maintenance_process_exit(tmp_path, capsys, mode, policy, scenario):
    root = tmp_path / "selection"
    nested = root / "nested"
    nested.mkdir(parents=True)
    (nested / "inside.wav").touch()
    if scenario != "denied_only":
        (root / "visible.wav").touch()
    env = dict(os.environ, HPG_TEST_MAINTENANCE_CASE=scenario, HPG_DISABLE_REKORDBOX="1",
               QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8",
               LOCALAPPDATA=str(tmp_path), APPDATA=str(tmp_path),
               HPG_CACHE_DIR=str(tmp_path), HPG_CACHE_FILE=str(tmp_path / "cache.db"),
               HPG_CANDIDATE_CHOICES_FILE=str(tmp_path / "choices.json"),
               HPG_CANDIDATE_PREFERENCES_FILE=str(tmp_path / "preferences.json"),
               HPG_TOLERANCES_FILE=str(tmp_path / "tolerances.json"))
    run = subprocess.run(
        [sys.executable, "-m", "tests.test_leitung10_t15n", mode, str(root), "--exit-when-done"],
        cwd=Path(__file__).resolve().parents[1], env=env, timeout=40,
        capture_output=True, encoding="utf-8", errors="replace")
    records = [json.loads(line.removeprefix("MAINTENANCE ")) for line in run.stdout.splitlines()
               if line.startswith("MAINTENANCE ")]
    assert len(records) == 1, (run.returncode, run.stderr[-1500:])
    data = records[0]
    with capsys.disabled():
        print(mode, scenario, run.returncode, data["state"], data["issues"], data["status"])
    assert data["denied"] == ([str(nested)] if scenario.startswith("denied") else [])
    if scenario == "denied_only":
        assert not data["requested"]
        assert (data["state"], run.returncode) == ("error", 1)
        return
    assert data["policy"] == policy
    if scenario == "denied_sibling":
        assert data["requested"] == ["visible.wav"]
        assert (data["state"], run.returncode) == ("partial", 2)
        assert data["issues"] == ["scan_directory_error"]
        assert "1/1 Titel bereit" in data["status"]
        assert "Nicht lesbare Ordner: 1" in data["status"]
        assert "Bestand unvollständig" in data["status"]
    else:
        assert data["requested"] == ["inside.wav", "visible.wav"]
        if scenario == "missing_result":
            assert data["issues"] == ["analysis_result_missing"]
            assert (data["state"], run.returncode) == ("partial", 2)
        else:
            assert "2/2" in data["status"]
            assert (data["state"], run.returncode) == ("success", 0)


if __name__ == "__main__":
    _run_maintenance()
