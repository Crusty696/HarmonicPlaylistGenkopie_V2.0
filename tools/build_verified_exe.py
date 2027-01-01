"""Publish a Windows build only after its own native smoke test succeeds."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


EXE = "HarmonicPlaylistGenerator.exe"


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def _build_environment(stage):
    env = dict(os.environ, PYINSTALLER_CONFIG_DIR=str(stage / "pyinstaller"))
    if sys.platform == "win32":
        # PyInstaller imports Qt before ONNX in isolated children. Set up the
        # loader there only, leaving the app, smoke test and parent untouched.
        support = Path(__file__).resolve().with_name("pyinstaller_support")
        if not (support / "sitecustomize.py").is_file():
            raise RuntimeError("PyInstaller-Laufzeitvorbereitung fehlt")
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(support), env.get("PYTHONPATH"))))
    return env


def build_and_publish(root):
    root = root.resolve(strict=True)
    target = root / EXE
    previous = _digest(target) if target.exists() else None
    # Same volume for atomic publication. Never clean an existing build or dist.
    with tempfile.TemporaryDirectory(prefix=".hpg-build-", dir=root) as temporary:
        stage = Path(temporary)
        output = stage / "dist"
        subprocess.run(
            [sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm",
             "--workpath", str(stage / "work"), "--distpath", str(output), "HPG.spec"],
            cwd=root, check=True,
            env=_build_environment(stage),
        )
        candidate = output / EXE
        if not candidate.is_file() or candidate.is_symlink() or not candidate.stat().st_size:
            raise RuntimeError("Neue EXE fehlt oder ist leer")
        built = _digest(candidate)
        smoke = stage / "smoke"
        smoke.mkdir()
        report = smoke / "native.json"
        environment = dict(os.environ, HPG_SMOKE_ROOT=str(smoke), HPG_DISABLE_REKORDBOX="1",
                           LOCALAPPDATA=str(stage / "local"), APPDATA=str(stage / "roaming"))
        test = subprocess.run([str(candidate), "--hpg-native-smoke", str(report)],
                              cwd=stage, env=environment, timeout=360)
        result = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else {}
        checks = result.get("checks", {})
        if (test.returncode or result.get("format") != "hpg_native_smoke"
                or result.get("ok") is not True or not checks.get("offbeat_model")
                or not checks.get("spawn_ram_render")
                or checks.get("analysis_runtime", {}).get("local_key") != "11B"):
            raise RuntimeError(f"EXE-Laufzeitprüfung fehlgeschlagen: {result.get('error', test.returncode)}")
        current = _digest(target) if target.exists() else None
        if _digest(candidate) != built or current != previous:
            raise RuntimeError("EXE wurde während des Builds geändert")
        os.replace(candidate, target)
        return result


if __name__ == "__main__":
    build_and_publish(Path(__file__).resolve().parents[1])
