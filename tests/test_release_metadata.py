"""Konsistenztests fuer Dokumentation und reproduzierbare Release-Metadaten."""

import re
from pathlib import Path

import pytest

import hpg_core
from hpg_core.app_metadata import APP_VERSION, MIN_PYTHON
from hpg_core.caching import CACHE_VERSION
from hpg_core.playlist import STRATEGIES
from tools import release_manifest


ROOT = Path(__file__).resolve().parents[1]


def _exact_requirement_pins(path):
  pins = {}
  for raw_line in path.read_text(encoding="utf-8").splitlines():
    requirement = raw_line.partition("#")[0].strip()
    if "==" not in requirement:
      continue
    package, version = requirement.split("==", 1)
    normalized_package = re.sub(r"[-_.]+", "-", package.strip()).casefold()
    pins[normalized_package] = version.strip()
  return pins


def test_version_is_consistent_across_user_facing_release_files():
  assert f"v{APP_VERSION}" in (ROOT / "README.md").read_text(encoding="utf-8")
  installer = (ROOT / "installer.iss").read_text(encoding="utf-8")
  assert "#ifndef AppVersion" in installer
  assert "#error AppVersion must be supplied" in installer
  assert f"ProductVersion', u'{APP_VERSION}'" in (
    ROOT / "version_info.txt"
  ).read_text(encoding="utf-8")
  assert f"v{APP_VERSION}" in (ROOT / "build.bat").read_text(encoding="utf-8")
  installer = (ROOT / "installer.iss").read_text(encoding="utf-8")
  assert "AppVersion={#AppVersion}" in installer
  assert "OutputBaseFilename=HPG_v{#AppVersion}_Setup" in installer
  assert "v{#AppVersion} Setup" in installer
  installer_build = (ROOT / "build_installer.bat").read_text(encoding="utf-8")
  assert 'from hpg_core.app_metadata import APP_VERSION' in installer_build
  assert '"/DAppVersion=!APP_VERSION!"' in installer_build
  assert 'HPG_v!APP_VERSION!_Setup.exe' in installer_build


def test_package_version_mirrors_single_metadata_source():
  # Verhindert das Auseinanderlaufen der frueher doppelten Versionsquellen.
  assert hpg_core.__version__ == APP_VERSION


def test_readme_strategy_count_and_python_floor_match_source():
  readme = (ROOT / "README.md").read_text(encoding="utf-8")
  assert f"{len(STRATEGIES)} sorting strategies" in readme
  assert f"Python {MIN_PYTHON}+" in readme


def test_living_docs_reference_current_cache_contract():
  expected_version = f"CACHE_VERSION {CACHE_VERSION}"
  expected_path = f"hpg_cache_v{CACHE_VERSION}.db"
  # docs/TRACKAUSWAHL-... nannte bis 2026-09-04 v44, ohne dass ein Test das
  # meldete (D13). Jetzt erzwingt der naechste Bump die Korrektur dort.
  for relative_path in (
    "docs/PROJECT_KNOWLEDGE.md",
    # Der Schnellstart ist seit der Dokumentkonsolidierung Teil der README.
    "README.md",
    "docs/TRACKAUSWAHL-UND-MIXPOINT-FLUSS.md",
  ):
    content = (ROOT / relative_path).read_text(encoding="utf-8")
    # Projektwissen darf den Code verlinken, ohne veränderliche Versionszahlen zu
    # duplizieren. Vorhandene konkrete Angaben müssen dagegen aktuell sein.
    versions = re.findall(r'CACHE_VERSION \d+', content)
    paths = re.findall(r'hpg_cache_v\d+\.db', content)
    assert all(value == expected_version for value in versions), relative_path
    assert all(value == expected_path for value in paths), relative_path

  production_status = (ROOT / "PRODUCTION_STATUS.md").read_text(encoding="utf-8")
  assert f"Cache-Version {CACHE_VERSION}" in production_status


def test_pyinstaller_embeds_windows_version_resource():
  assert "version='version_info.txt'" in (ROOT / "HPG.spec").read_text(encoding="utf-8")


def test_pyinstaller_excludes_old_qt_vc_runtime_copies():
  import ast
  tree = ast.parse((ROOT / "HPG.spec").read_text(encoding="utf-8"))
  function = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                  and node.name == "_without_qt_vc_runtime")
  namespace = {"Path": Path}
  exec(compile(ast.Module(body=[function], type_ignores=[]), "HPG.spec", "exec"), namespace)
  binaries = [
    (r"PyQt6\Qt6\bin\MSVCP140.dll", "old", "BINARY"),
    (r"PyQt6\Qt6\bin\MSVCP140_1.dll", "old", "BINARY"),
    (r"PyQt6\Qt6\bin\MSVCP140_2.dll", "old", "BINARY"),
    (r"PyQt6\Qt6\bin\VCRUNTIME140.dll", "old", "BINARY"),
    (r"PyQt6\Qt6\bin\VCRUNTIME140_1.dll", "old", "BINARY"),
    (r"VCRUNTIME140.dll", "python", "BINARY"),
    (r"another\MSVCP140.dll", "other", "BINARY"),
  ]
  assert namespace["_without_qt_vc_runtime"](binaries) == binaries[-2:]


def test_isolated_collector_imports_onnx_after_qt(tmp_path):
  """Reproduce PyInstaller's Qt-first import order in a real isolated child."""
  import os
  import subprocess
  import sys
  from tools import build_verified_exe as builder
  if sys.platform != "win32":
    pytest.skip("Windows loader and DirectML only")
  previous = os.environ.get("PYTHONPATH")
  env = builder._build_environment(tmp_path)
  assert os.environ.get("PYTHONPATH") == previous
  if previous:
    assert env["PYTHONPATH"].endswith(os.pathsep + previous)
  probe = """
from PyInstaller import isolated
from PyInstaller.config import CONF
CONF.setdefault("pathex", [])
def check():
    import ctypes, os
    from PyQt6 import QtCore
    import onnxruntime
    dll = ctypes.WinDLL("msvcp140.dll")
    buf = ctypes.create_unicode_buffer(2048)
    assert ctypes.windll.kernel32.GetModuleFileNameW(ctypes.c_void_p(dll._handle), buf, len(buf))
    assert os.path.samefile(buf.value, os.path.join(os.environ["SystemRoot"], "System32", "msvcp140.dll"))
    return QtCore.QT_VERSION_STR, onnxruntime.__version__
assert all(isolated.call(check))
"""
  subprocess.run([sys.executable, "-c", probe], env=env, cwd=tmp_path, check=True, timeout=90)


def test_pyinstaller_bundles_hpg_core_data_json():
  """tolerances.py / candidate_preferences.py lesen Path(__file__).parent / 'data';
  der gefrorene Build muss hpg_core/data/*.json mitbringen."""
  spec = (ROOT / "HPG.spec").read_text(encoding="utf-8")
  assert "os.path.join(SPECPATH, 'hpg_core', 'data')" in spec and "f.endswith('.json')" in spec
  vorhanden = sorted(p.name for p in (ROOT / "hpg_core" / "data").glob("*.json"))
  assert vorhanden == ["candidate_preferences.json", "transition_tolerances.json"]


def test_pyinstaller_bundles_the_analysis_runtimes_and_their_versions(monkeypatch):
  """Fehlt eine Version, gilt keine gespeicherte Analyse; fehlt ein Paket, wird keine gespeichert."""
  import ast
  from hpg_core.ai_models import cue_service
  tree = ast.parse((ROOT / "HPG.spec").read_text(encoding="utf-8"))
  values = {target.id: node.value for node in tree.body if isinstance(node, ast.Assign)
            for target in node.targets if isinstance(target, ast.Name)}
  bundled = set(ast.literal_eval(values["_HPG_RUNTIME_DISTRIBUTIONS"]))
  asked = []
  monkeypatch.setattr(cue_service.metadata, "version", lambda name: asked.append(name) or "1")
  cue_service._runtime_versions()
  assert set(asked) == bundled
  # Ein neuer indirekter Decoder verändert die Kennung sämtlicher Analysen.
  pins = _exact_requirement_pins(ROOT / "requirements.txt")
  assert pins.get("soxr") == "1.1.0"
  assert pins.get("audioread") == "3.1.0"
  # tensorflow-cpu zieht unter Windows tensorflow-intel derselben Version nach.
  assert bundled - {"tensorflow-intel"} <= pins.keys()
  assert {"onnxruntime", "tensorflow"} <= set(ast.literal_eval(values["hidden_imports"]))
  assert "datas += copy_metadata(_hpg_distribution)" in (ROOT / "HPG.spec").read_text(encoding="utf-8")


def test_pyinstaller_source_fingerprint_mapping_is_exact_and_recursive():
  import ast
  source = (ROOT / "HPG.spec").read_text(encoding="utf-8")
  tree = ast.parse(source)
  function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_hpg_source_datas")
  namespace = {"Path": Path}
  exec(compile(ast.Module(body=[function], type_ignores=[]), "HPG.spec", "exec"), namespace)
  mapped = namespace["_hpg_source_datas"](ROOT)
  expected = [(str(path), path.relative_to(ROOT).parent.as_posix()) for path in sorted(
    [ROOT / "tools/rate_transitions.py", *ROOT.glob("hpg_core/**/*.py")],
    key=lambda path: path.relative_to(ROOT).as_posix(),
  )]
  assert mapped == expected
  assert len(mapped) > 1
  assert all(Path(path).suffix == ".py" for path, _destination in mapped)
  assert any(destination != "hpg_core" and destination.startswith("hpg_core/") for _, destination in mapped)
  assert "datas += _hpg_source_datas(SPECPATH)" in source


def _build_path_helper():
  # Fuehrt den echten Spec-Helper aus, ohne einen PyInstaller-Build zu starten.
  import ast
  import os
  tree = ast.parse((ROOT / "HPG.spec").read_text(encoding="utf-8"))
  functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)
               and node.name == "_hpg_build_path"]
  assert len(functions) == 1, "Deterministische Build-PATH-Allowlist fehlt"
  namespace = {"Path": Path, "os": os}
  exec(compile(ast.Module(body=functions, type_ignores=[]), "HPG.spec", "exec"), namespace)
  return namespace["_hpg_build_path"]


@pytest.fixture
def build_path_fixture(tmp_path):
  windows = tmp_path / "Windows"
  interpreter = tmp_path / "venv" / "Scripts" / "python.exe"
  base = tmp_path / "Python312"
  qt = tmp_path / "venv" / "Lib" / "site-packages" / "PyQt6" / "Qt6" / "bin"
  for directory in (windows / "System32", interpreter.parent, base / "DLLs", qt):
    directory.mkdir(parents=True)
  interpreter.write_bytes(b"synthetic interpreter identity")
  return windows, interpreter, base, qt


def test_build_path_has_only_validated_allowlist_and_ignores_inherited_path(build_path_fixture, monkeypatch):
  import os
  windows, interpreter, base, qt = build_path_fixture
  inherited = r"E:\AI\foreign\poppler;E:\AI\foreign\libheif;.;;relative"
  monkeypatch.setenv("PATH", inherited)
  actual = _build_path_helper()(windows, interpreter, base, qt)
  assert actual.split(os.pathsep) == [str(windows / "System32"), str(windows),
    str(interpreter.parent), str(base), str(base / "DLLs"), str(qt)]
  assert os.environ["PATH"] == inherited  # Der Helper mutiert weder Prozess noch System.


@pytest.mark.parametrize("argument", [0, 1, 2, 3])
@pytest.mark.parametrize("invalid", ["relative", "missing", "file", "separator"])
def test_build_path_rejects_invalid_trusted_inputs(build_path_fixture, tmp_path, argument, invalid):
  import os
  inputs = list(build_path_fixture)
  if invalid == "relative":
    inputs[argument] = Path("relative")
  elif invalid == "missing":
    inputs[argument] = tmp_path / "missing"
  elif invalid == "separator":
    inputs[argument] = str(inputs[argument]) + os.pathsep + str(tmp_path)
  else:
    wrong = tmp_path / "wrong-type"
    if argument == 1:
      wrong.mkdir()
    else:
      wrong.write_bytes(b"not a directory")
    inputs[argument] = wrong
  with pytest.raises(ValueError):
    _build_path_helper()(*inputs)


def test_build_path_deduplicates_in_first_occurrence_order(build_path_fixture):
  import os
  windows, interpreter, base, qt = build_path_fixture
  actual = _build_path_helper()(windows, interpreter, base, base / "DLLs")
  assert actual.split(os.pathsep) == [str(windows / "System32"), str(windows),
    str(interpreter.parent), str(base), str(base / "DLLs")]


def test_build_path_requires_system32_and_base_dll_directory(build_path_fixture):
  windows, interpreter, base, qt = build_path_fixture
  (windows / "System32").rmdir()
  with pytest.raises(ValueError):
    _build_path_helper()(windows, interpreter, base, qt)
  (windows / "System32").mkdir()
  (base / "DLLs").rmdir()
  with pytest.raises(ValueError):
    _build_path_helper()(windows, interpreter, base, qt)


def test_spec_sanitizes_process_path_before_any_collection(build_path_fixture, monkeypatch):
  import ast
  import os
  import sys
  from types import SimpleNamespace
  windows, interpreter, base, qt = build_path_fixture
  monkeypatch.setenv("SystemRoot", str(windows))
  monkeypatch.setenv("PATH", "foreign-native-runtime")
  monkeypatch.setattr(sys, "executable", str(interpreter))
  monkeypatch.setattr(sys, "base_prefix", str(base))
  import importlib.util
  original_find_spec = importlib.util.find_spec
  monkeypatch.setattr(importlib.util, "find_spec", lambda name, *args, **kwargs:
    SimpleNamespace(submodule_search_locations=[str(qt.parents[1])]) if name == "PyQt6"
    else original_find_spec(name, *args, **kwargs))
  # Echte Top-Level-Ausfuehrung bis zum ersten Collector; an dieser Grenze
  # muss die Umgebungs-Aenderung bereits wirksam sein.
  tree = ast.parse((ROOT / "HPG.spec").read_text(encoding="utf-8"))
  prefix = []
  for node in tree.body:
    if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "binaries" for t in node.targets):
      break
    prefix.append(node)
  exec(compile(ast.Module(body=prefix, type_ignores=[]), "HPG.spec", "exec"), {})
  assert os.environ["PATH"].split(os.pathsep) == [str(windows / "System32"), str(windows),
    str(interpreter.parent), str(base), str(base / "DLLs"), str(qt)]


def test_build_and_ci_use_pinned_pyinstaller_and_hard_release_gates():
  requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
  build = (ROOT / "build.bat").read_text(encoding="utf-8")
  release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
  installer_ci = (
    ROOT / ".github/workflows/tests.yml"
  ).read_text(encoding="utf-8")

  assert "pyinstaller==6.21.0" in requirements.casefold()
  assert '"!PYTHON_EXE!" tools\\build_verified_exe.py' in build
  assert "sys.version_info >= (3, 12, 1)" in build
  assert "Run release test gate" in release
  assert "Verify tag matches application version" in release
  assert "$APP_VERSION = $VERSION.TrimStart('v')" in release
  assert "steps.get_version.outputs.APP_VERSION" in release
  assert "Create release manifest" in release
  assert "build_installer.bat" in release
  assert "HPG_${{ github.ref_name }}_Setup.exe" in release
  assert f"HPG_v{APP_VERSION}_Setup.exe" not in release
  assert "Silent install, frozen worker, GUI, and uninstall smoke" in installer_ci
  assert 'installer_output/HPG_v$($appVersion)_Setup.exe' in installer_ci
  assert "Get-ChildItem -Recurse" not in installer_ci
  assert '"HarmonicPlaylistGenerator.exe"' in installer_ci
  assert "dist/HarmonicPlaylistGenerator.exe" not in installer_ci


@pytest.mark.parametrize("outcome", ["build_error", "missing", "native_error", "invalid_report",
                                     "changed_candidate", "changed_target", "success"])
def test_build_preserves_existing_executable_until_new_build_is_published(tmp_path, monkeypatch, outcome):
  import json
  import subprocess
  from types import SimpleNamespace
  from tools import build_verified_exe as builder

  build = (ROOT / "build.bat").read_text(encoding="utf-8")
  assert "rmdir /s" not in build.lower()
  assert 'del /q HarmonicPlaylistGenerator.exe' not in build
  assert 'if errorlevel 1 (' in build.split('tools\\build_verified_exe.py', 1)[1]
  target = tmp_path / builder.EXE
  target.write_bytes(b"previous")
  for name in ("dist", "build"):
    (tmp_path / name).mkdir()
    (tmp_path / name / builder.EXE).write_bytes(b"unrelated")
  calls = []
  def run(args, **options):
    assert target.read_bytes() == b"previous"
    calls.append(args)
    if len(calls) == 1:
      assert args[1:5] == ["-m", "PyInstaller", "--clean", "--noconfirm"]
      assert args[-1] == "HPG.spec" and options["check"]
      if outcome == "build_error":
        raise subprocess.CalledProcessError(1, args)
      if outcome != "missing":
        dist = Path(args[args.index("--distpath") + 1])
        dist.mkdir()
        (dist / builder.EXE).write_bytes(b"built")
      return
    assert args[1] == "--hpg-native-smoke"
    candidate = Path(args[0])
    assert candidate.read_bytes() == b"built"
    report = Path(args[2])
    assert report.parent == Path(options["env"]["HPG_SMOKE_ROOT"])
    if outcome == "changed_candidate":
      candidate.write_bytes(b"other")
    if outcome == "changed_target":
      target.write_bytes(b"concurrent")
    report.write_text(json.dumps({"format": "hpg_native_smoke", "ok": True, "checks": {
        "spawn_ram_render": {"frames": 16000}, "offbeat_model": True,
        "analysis_runtime": {"local_key": "11B" if outcome != "invalid_report" else None},
    }}), encoding="utf-8")
    return SimpleNamespace(returncode=int(outcome == "native_error"))

  monkeypatch.setattr(builder.subprocess, "run", run)
  if outcome == "success":
    builder.build_and_publish(tmp_path)
    assert target.read_bytes() == b"built"
  else:
    with pytest.raises((RuntimeError, subprocess.CalledProcessError)):
      builder.build_and_publish(tmp_path)
    assert target.read_bytes() == (b"concurrent" if outcome == "changed_target" else b"previous")
  assert len(calls) == (1 if outcome in {"build_error", "missing"} else 2)
  assert not list(tmp_path.glob(".hpg-build-*"))
  for name in ("dist", "build"):
    assert (tmp_path / name / builder.EXE).read_bytes() == b"unrelated"


def test_release_and_main_ci_share_one_strong_installer_runtime_gate():
  release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
  installer_ci = (
    ROOT / ".github/workflows/tests.yml"
  ).read_text(encoding="utf-8")
  smoke = (
    ROOT / ".github/scripts/test_installer_runtime.ps1"
  ).read_text(encoding="utf-8")
  script_path = ".github/scripts/test_installer_runtime.ps1"

  assert release.count(script_path) == 1
  assert installer_ci.count(script_path) == 1
  assert "/VERYSILENT" not in release
  assert "/VERYSILENT" not in installer_ci
  for marker in (
    "/VERYSILENT",
    "--worker-smoke",
    "Frozen worker smoke cache track rows:",
    "version_markers",
    "worker-localappdata",
    "gui-localappdata",
    "Worker log was not created",
    "GUI log was not created",
    "SELECT COUNT(*) FROM cache WHERE key <> ?",
    "Installed application exited",
    "MainWindowHandle",
    "MainWindowTitle",
    "Installed application did not create a main window with a title",
    "Uninstaller missing after successful installation",
    "process tree did not stop",
    "Installed executable differs from standalone release executable",
  ):
    assert marker in smoke


def test_release_publishes_only_verified_sha_bound_candidate():
  release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")

  assert "permissions:\n  contents: read" in release
  assert "publish:\n    needs: build-and-verify" in release
  publish = release.split("\n  publish:\n", 1)[1]
  assert "contents: write" in publish
  assert "contents: write" not in release.split("\n  publish:\n", 1)[0]
  assert release.count("hpg-release-candidate-${{ github.sha }}") == 2
  assert "HarmonicPlaylistGenerator.exe" in release
  assert "dist/HarmonicPlaylistGenerator.exe" not in release
  assert "installer_output/HPG_${{ github.ref_name }}_Setup.exe" in release
  assert release.index("test_installer_runtime.ps1") < release.index(
    "Upload verified release candidate"
  )
  assert publish.index("Verify candidate boundary and manifest") < publish.index(
    "softprops/action-gh-release@v"
  )
  for marker in (
    "Manifest commit does not match release commit",
    "Manifest source was not clean",
    "Manifest integrity mismatch",
    "Release candidate boundary mismatch",
  ):
    assert marker in publish


def test_release_notes_do_not_link_to_missing_changelog():
  release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")

  assert "CHANGELOG.md" not in release
  assert "generate_release_notes: true" in release


def test_optional_performance_requirements_do_not_conflict_with_main_pins():
  main_pins = _exact_requirement_pins(ROOT / "requirements.txt")
  performance_pins = _exact_requirement_pins(ROOT / "requirements-performance.txt")

  shared_packages = main_pins.keys() & performance_pins.keys()
  conflicts = {
    package: (main_pins[package], performance_pins[package])
    for package in shared_packages
    if main_pins[package] != performance_pins[package]
  }
  assert conflicts == {}


def test_custom_installer_dialogs_are_disabled_in_silent_mode():
  installer = (ROOT / "installer.iss").read_text(encoding="utf-8")

  assert "if not WizardSilent then" in installer
  assert "if (CurStep = ssPostInstall) and (not WizardSilent) then" in installer


def test_auto_merge_cleanup_is_limited_to_confirmed_merged_heads():
  workflow = (
    ROOT / ".github/workflows/auto-merge-all-prs.yml"
  ).read_text(encoding="utf-8")

  assert "if not result.merged" in workflow
  assert "merged_heads.append" in workflow
  assert "for branch_name in sorted(set(merged_heads))" in workflow
  assert "for branch in branches" not in workflow


def test_auto_merge_requires_completed_ci_and_binds_checked_head_sha():
  workflow = (
    ROOT / ".github/workflows/auto-merge-all-prs.yml"
  ).read_text(encoding="utf-8")

  assert "checks: read" in workflow
  assert "statuses: read" in workflow
  assert "pr = repo.get_pull(pr.number)" in workflow
  assert "if pr.draft" in workflow
  assert "pr.mergeable is not True" in workflow
  assert "pr.mergeable_state != 'clean'" in workflow
  assert "check_runs = list(head_commit.get_check_runs())" in workflow
  assert "if not check_runs" in workflow
  assert "check.status != 'completed'" in workflow
  assert "{'success', 'neutral', 'skipped'}" in workflow
  assert "combined_status.statuses and combined_status.state != 'success'" in workflow
  assert workflow.count("sha=head_sha") == 3
  trigger_block = workflow.split("\non:\n", 1)[1].split("\npermissions:\n", 1)[0]
  top_level_triggers = re.findall(
    r"^  ([A-Za-z_][\w-]*):", trigger_block, re.MULTILINE
  )
  assert top_level_triggers == ["workflow_dispatch"]


def test_release_manifest_contains_commit_size_and_sha256(tmp_path, monkeypatch):
  artifact = tmp_path / "artifact.bin"
  artifact.write_bytes(b"verified artifact")
  monkeypatch.setattr(release_manifest, "git_commit", lambda: "abc123")
  monkeypatch.setattr(release_manifest, "git_is_clean", lambda: True)

  manifest = release_manifest.build_manifest([str(artifact)])

  assert manifest["version"] == APP_VERSION
  assert manifest["commit"] == "abc123"
  assert manifest["source_clean"] is True
  assert manifest["artifacts"][0]["size"] == len(b"verified artifact")
  assert len(manifest["artifacts"][0]["sha256"]) == 64


def test_release_manifest_rejects_dirty_source(tmp_path, monkeypatch):
  artifact = tmp_path / "artifact.bin"
  artifact.write_bytes(b"dirty artifact")
  monkeypatch.setattr(release_manifest, "git_is_clean", lambda: False)

  with pytest.raises(RuntimeError, match="dirty Worktree"):
    release_manifest.build_manifest([str(artifact)])
