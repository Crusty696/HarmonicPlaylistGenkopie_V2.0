"""
Zentrale Test-Konfiguration und Fixtures fuer HPG Tests.
Bietet Audio-Generatoren, Track-Factories und gemeinsame Fixtures.
"""
import sys
import os
import hashlib
import shutil
import tempfile
import pytest

# Projekt-Root zum Path hinzufuegen
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

# Tests laufen ohne sichtbares Fenster. Auf einem echten Desktop verweigert
# Windows einem Testfenster den Fokus (Vordergrundsperre), dann warten
# Tastaturtests wie test_gui_einbau vergeblich auf window.isActiveWindow().
# Wer bewusst echte Fenster will, setzt QT_QPA_PLATFORM selbst (z.B. windows).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Das Offscreen-Plugin findet unter Windows die Systemschriften nicht selbst.
if sys.platform == "win32" and os.environ.get("QT_QPA_PLATFORM") == "offscreen":
  fonts = os.path.join(os.environ.get("WINDIR", ""), "Fonts")
  if os.path.isdir(fonts):
    os.environ.setdefault("QT_QPA_FONTDIR", fonts)

# Der Cache muss vor dem ersten hpg_core-Import isoliert werden. Jeder
# pytest-/xdist-Prozess erhaelt eine eigene DB; ProcessPool-Kinder erben den
# Pfad ueber die Umgebung.
_TEST_CACHE_DIR = tempfile.mkdtemp(prefix=f"hpg_pytest_{os.getpid()}_")
_TEST_CACHE_FILE = os.path.join(_TEST_CACHE_DIR, "hpg_cache_test.db")
os.environ["HPG_CACHE_FILE"] = _TEST_CACHE_FILE
# Windows-JIT-Artefakte weder aus anderen xdist-Prozessen noch aus der venv laden.
os.environ["NUMBA_CACHE_DIR"] = os.path.join(_TEST_CACHE_DIR, "numba")
os.environ["HPG_PLAYLIST_HISTORY_FILE"] = os.path.join(
  _TEST_CACHE_DIR, "playlist_export_history.json"
)
# Tests duerfen die echte Modellkopie in %LOCALAPPDATA%\HPG nie fuellen oder lesen;
# test_model_store.py lenkt den Store gezielt auf tmp_path um.
os.environ["HPG_MODEL_STORE_DIR"] = "off"

from hpg_core.caching import CACHE_VERSION
from hpg_core import logging_config

# Fehlerbericht und App-Log der Tests gehoeren nicht in das echte logs/ des
# Nutzers: error_report.json behaelt nur 200 Eintraege, Testfehler verdraengten echte.
logging_config.LOG_DIR = logging_config.Path(_TEST_CACHE_DIR) / "logs"
logging_config.LOG_FILE = logging_config.LOG_DIR / "hpg.log"

_PRODUCTION_CACHE = os.path.join(
  os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
  "HPG",
  f"hpg_cache_v{CACHE_VERSION}.db",
)


def _file_fingerprint(path: str) -> tuple[int, int, str] | None:
  """Liefert Groesse, mtime_ns und SHA256 ohne die Datei zu veraendern."""
  if not os.path.exists(path):
    return None
  digest = hashlib.sha256()
  with open(path, "rb") as handle:
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
      digest.update(chunk)
  stat = os.stat(path)
  return stat.st_size, stat.st_mtime_ns, digest.hexdigest()


_PRODUCTION_CACHE_BEFORE = _file_fingerprint(_PRODUCTION_CACHE)

from hpg_core.models import CAMELOT_MAP, Track  # noqa: E402
from tests.fixtures.audio_generators import (  # noqa: E402
  generate_click_track,
  generate_silence,
  generate_noise,
  generate_track_with_structure,
  generate_major_chord,
  generate_minor_chord,
  DEFAULT_SR,
)
from tests.fixtures.track_factories import (  # noqa: E402
  make_track,
  make_house_track,
  make_techno_track,
  make_dnb_track,
  make_minimal_track,
  make_dj_set,
)

# Import performance-optimized cached fixtures
# These provide pre-analyzed Track objects without audio file generation
pytest_plugins = ["tests.performance_fixtures"]


@pytest.fixture(autouse=True)
def embeddings_explicit_opt_in(monkeypatch):
  # Zusatz-Embeddings gehören in den isolierten Originaltrack-Lauf,
  # nicht implizit in jeden Analyse-/Cache-Unit-Test. Spezialtests setzen 1.
  monkeypatch.setenv('HPG_EMBEDDINGS', '0')


@pytest.fixture(autouse=True)
def isolated_ai_qualification_session(monkeypatch):
  # Tests sind unabhaengige App-Sessions; keine Schemafehler anderer Tests erben.
  from hpg_core import lmstudio_runtime
  monkeypatch.setattr(lmstudio_runtime, "_QUALIFICATIONS", {})
  monkeypatch.setattr(lmstudio_runtime, "_INSTANCE_QUALIFICATION_KEYS", {})


@pytest.fixture(autouse=True)
def _keine_kandidatenpruefung(request, monkeypatch):
  """Die Hintergrundprüfung misst nebenher weiteres Audio. Nur ihre eigenen
  Tests brauchen sie, sonst mischt sie sich in fremde Render-Attrappen ein.
  Der Thread startet und endet überall echt, nur ohne Messung."""
  if request.node.path.name == "test_candidate_check.py":
    return
  from hpg_core import candidate_check
  monkeypatch.setattr(candidate_check, "check_offered_candidates", lambda *_args: None)


# === Audio Fixtures ===

@pytest.fixture
def sr():
  """Standard Sample Rate."""
  return DEFAULT_SR


@pytest.fixture
def click_128bpm(sr):
  """Click-Track bei 128 BPM, 10 Sekunden."""
  return generate_click_track(128.0, 10.0, sr)


@pytest.fixture
def click_120bpm(sr):
  """Click-Track bei 120 BPM, 10 Sekunden."""
  return generate_click_track(120.0, 10.0, sr)


@pytest.fixture
def silence_10s(sr):
  """10 Sekunden Stille."""
  return generate_silence(10.0, sr)


@pytest.fixture
def noise_10s(sr):
  """10 Sekunden weisses Rauschen."""
  return generate_noise(10.0, sr)


@pytest.fixture
def structured_audio_128bpm(sr):
  """Audio mit klarem Intro/Main/Outro bei 128 BPM, 5 Minuten."""
  return generate_track_with_structure(
    bpm=128.0,
    duration=300.0,
    sr=sr,
    intro_ratio=0.10,
    outro_ratio=0.90,
    main_amplitude=0.5,
    intro_amplitude=0.02,
    outro_amplitude=0.02,
  )


@pytest.fixture
def structured_audio_short(sr):
  """Kurzes strukturiertes Audio, 30 Sekunden bei 128 BPM."""
  return generate_track_with_structure(
    bpm=128.0,
    duration=30.0,
    sr=sr,
    intro_ratio=0.15,
    outro_ratio=0.85,
  )


@pytest.fixture
def a_minor_chord(sr):
  """A-Moll Akkord (3 Sekunden) fuer Key-Detection."""
  return generate_minor_chord('A', 3.0, sr)


@pytest.fixture
def c_major_chord(sr):
  """C-Dur Akkord (3 Sekunden) fuer Key-Detection."""
  return generate_major_chord('C', 3.0, sr)


# === Track Fixtures ===

@pytest.fixture
def default_track():
  """Standard House-Track mit allen Feldern."""
  return make_track()


@pytest.fixture
def house_track():
  """Typischer House-Track."""
  return make_house_track()


@pytest.fixture
def techno_track():
  """Typischer Techno-Track."""
  return make_techno_track()


@pytest.fixture
def dnb_track():
  """Typischer D&B Track."""
  return make_dnb_track()


@pytest.fixture
def minimal_track():
  """Track nur mit Pflichtfeldern."""
  return make_minimal_track()


@pytest.fixture
def dj_set_8tracks():
  """8-Track DJ Set mit harmonischem Flow."""
  return make_dj_set(count=8)


@pytest.fixture
def dj_set_3tracks():
  """Minimales 3-Track Set."""
  return make_dj_set(count=3)


@pytest.fixture
def empty_track_list():
  """Leere Track-Liste."""
  return []


@pytest.fixture
def single_track_list():
  """Liste mit einem Track."""
  return [make_track()]


# === Camelot Fixtures ===

@pytest.fixture
def all_camelot_tracks():
  """Ein Track fuer jeden der 24 Camelot-Codes."""
  tracks = []
  for (note, mode), code in CAMELOT_MAP.items():
    track = make_track(
      keyNote=note,
      keyMode=mode,
      camelotCode=code,
      title=f"Track {code}",
      filePath=f"/test/{code}.mp3",
      fileName=f"{code}.mp3",
    )
    tracks.append(track)
  return tracks


# === Hilfsfunktionen ===

def assert_mix_points_valid(track: Track, tolerance_bars: int = 2):
  """Prueft ob Mix-Punkte eines Tracks DJ-tauglich sind.

  Validiert:
  - mix_out > mix_in
  - Beide innerhalb der Track-Dauer
  - Genuegend Abstand zwischen beiden Punkten
  - Bar-Zahlen positiv
  """
  assert track.mix_out_point > track.mix_in_point, (
    f"Mix-Out ({track.mix_out_point}s) muss nach Mix-In ({track.mix_in_point}s) liegen"
  )
  assert track.mix_in_point >= 0, "Mix-In darf nicht negativ sein"

  if track.duration > 0:
    assert track.mix_in_point <= track.duration, (
      f"Mix-In ({track.mix_in_point}s) ueber Track-Dauer ({track.duration}s)"
    )
    assert track.mix_out_point <= track.duration, (
      f"Mix-Out ({track.mix_out_point}s) ueber Track-Dauer ({track.duration}s)"
    )

  assert track.mix_in_bars >= 0, "Mix-In Bars muss >= 0 sein"
  assert track.mix_out_bars >= 0, "Mix-Out Bars muss >= 0 sein"
  assert track.mix_out_bars > track.mix_in_bars, (
    f"Mix-Out Bars ({track.mix_out_bars}) muss groesser als Mix-In Bars ({track.mix_in_bars}) sein"
  )


def assert_phrase_aligned(bars: int, bars_per_phrase: int = 8):
  """Prueft ob eine Bar-Zahl auf einer Phrasengrenze liegt."""
  assert bars % bars_per_phrase == 0, (
    f"Bar {bars} ist nicht auf einer {bars_per_phrase}-Bar Phrasengrenze "
    f"(Rest: {bars % bars_per_phrase})"
  )


# === Compatibility Test Data ===

@pytest.fixture
def compatibility_rules():
  """Expected compatibility scores for Camelot key pairs."""
  from tests.fixtures.camelot_test_data import COMPATIBILITY_RULES
  return COMPATIBILITY_RULES


@pytest.fixture
def incompatible_pairs():
  """Pairs of keys that should be incompatible."""
  from tests.fixtures.camelot_test_data import INCOMPATIBLE_PAIRS
  return INCOMPATIBLE_PAIRS


@pytest.fixture
def bpm_tolerance_cases():
  """BPM tolerance test cases."""
  from tests.fixtures.camelot_test_data import BPM_TOLERANCE_CASES
  return BPM_TOLERANCE_CASES


# === pytest configuration ===

def pytest_configure(config):
  """Add custom markers."""
  config.addinivalue_line(
    "markers", "audio: tests that require audio processing"
  )
  config.addinivalue_line(
    "markers", "slow: tests that take longer than 1 second"
  )
  config.addinivalue_line(
    "markers", "integration: integration tests requiring multiple components"
  )


def pytest_collection_modifyitems(config, items):
  """Auto-add markers based on test names."""
  for item in items:
    # Mark audio tests
    if "audio" in item.nodeid.lower() or "bpm" in item.nodeid.lower():
      item.add_marker(pytest.mark.audio)

    # Slow ist eine Laufzeiteigenschaft, keine Dateinamen-Eigenschaft.
    # Echte Audio-/Langlaeufer markieren sich explizit am Test.


def pytest_sessionfinish(session, exitstatus):
  """Schuetzt den Produktivcache und entfernt nur das eigene Testverzeichnis."""
  after = _file_fingerprint(_PRODUCTION_CACHE)
  if after != _PRODUCTION_CACHE_BEFORE:
    raise pytest.UsageError(
      f"Produktivcache hpg_cache_v{CACHE_VERSION}.db wurde waehrend der Tests veraendert"
    )
  shutil.rmtree(_TEST_CACHE_DIR, ignore_errors=True)


@pytest.fixture(autouse=True)
def _keine_kandidaten_praeferenzen(monkeypatch, tmp_path):
  """Kandidaten-Praeferenzen (Hoertest Teil 3) aus Tests heraushalten: weder die
  mitgelieferte noch eine Override-Datei darf das Scoring in Tests aendern."""
  from hpg_core import candidate_preferences as cp
  monkeypatch.setattr(cp, "_MITGELIEFERT", tmp_path / "keine_praeferenzen.json")
  monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(tmp_path / "kein_override.json"))
  cp.reset_cache()
  yield
  cp.reset_cache()
