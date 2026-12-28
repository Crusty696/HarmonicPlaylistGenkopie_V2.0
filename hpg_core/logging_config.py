"""
Zentrales Logging-Setup fuer HPG.

Verwendung in jedem Modul:
    import logging
    logger = logging.getLogger(__name__)

Einmalig beim App-Start:
    from hpg_core.logging_config import setup_logging
    setup_logging()          # INFO-Level, Konsole + Datei
    setup_logging("DEBUG")   # Volle Debug-Ausgabe
"""

from contextlib import contextmanager
import logging
import logging.handlers
import multiprocessing as mp
import os
import queue
import sys
import threading
from pathlib import Path

# === Konfiguration ===
def _resolve_default_log_dir():
  """Liefert ein dauerhaftes, schreibbares Log-Verzeichnis."""
  if getattr(sys, "frozen", False):
    local_app_data = os.environ.get("LOCALAPPDATA")
    base_dir = (
      Path(local_app_data)
      if local_app_data
      else Path.home() / "AppData" / "Local"
    )
    return base_dir / "HPG" / "logs"
  return Path(__file__).resolve().parent.parent / "logs"


LOG_DIR = _resolve_default_log_dir()
LOG_FILE = LOG_DIR / "hpg.log"
LOG_MAX_BYTES = 5 * 1024 * 1024  # 5 MB pro Datei
LOG_BACKUP_COUNT = 3  # 3 Backup-Dateien behalten
DEFAULT_LEVEL = "INFO"

# Module mit eigenem Log-Level (fuer gezielte Diagnose)
MODULE_LEVELS = {
  "hpg_core.analysis": "INFO",
  "hpg_core.caching": "INFO",
  "hpg_core.parallel_analyzer": "INFO",
  "hpg_core.genre_classifier": "INFO",
  "hpg_core.structure_analyzer": "INFO",
  "hpg_core.dj_brain": "INFO",
  "hpg_core.playlist": "INFO",
  "hpg_core.rekordbox_importer": "INFO",
  "hpg_core.exporters": "INFO",
}


class _CompactFormatter(logging.Formatter):
  """Kompaktes Format: [LEVEL] modul: nachricht"""

  LEVEL_TAGS = {
    "DEBUG": "[DEBUG]",
    "INFO": "[INFO]",
    "WARNING": "[WARN]",
    "ERROR": "[ERROR]",
    "CRITICAL": "[CRIT]",
  }

  def format(self, record):
    # Kurzname: hpg_core.analysis -> analysis
    short_name = record.name.removeprefix("hpg_core.")

    tag = self.LEVEL_TAGS.get(record.levelname, f"[{record.levelname}]")
    msg = record.getMessage()

    if record.exc_info and not record.exc_text:
      record.exc_text = self.formatException(record.exc_info)

    result = f"{tag} {short_name}: {msg}"
    if record.exc_text:
      result += f"\n{record.exc_text}"
    return result


class _FileFormatter(logging.Formatter):
  """Ausfuehrliches Format fuer Logdatei mit Zeitstempel."""

  def __init__(self):
    super().__init__(
      fmt="%(asctime)s %(levelname)-8s [%(name)s] %(message)s",
      datefmt="%Y-%m-%d %H:%M:%S",
    )


def setup_logging(level=None, log_to_file=True, log_to_console=True):
  """
  Initialisiert das Logging-System.

  Args:
      level: Log-Level als String ("DEBUG", "INFO", "WARNING", "ERROR")
             oder None fuer DEFAULT_LEVEL
      log_to_file: Ob in Datei geloggt wird (RotatingFileHandler)
      log_to_console: Ob auf stderr geloggt wird
  """
  level = level or DEFAULT_LEVEL
  numeric_level = getattr(logging, level.upper(), logging.INFO)

  # Root-Logger konfigurieren
  root = logging.getLogger()
  root.setLevel(logging.DEBUG)  # Niedrigstes Level, Handler filtern

  # Alte Handler entfernen (bei wiederholtem Aufruf)
  for handler in root.handlers[:]:
    root.removeHandler(handler)
    handler.close()

  # Konsolen-Handler (stderr, damit stdout frei bleibt)
  if log_to_console and sys.stderr is not None:
    # Umlaute/CJK in Log-Meldungen (z.B. Track-Titel) duerfen die Ausgabe nicht
    # still verschlucken — bei cp1252-stderr wirft StreamHandler.emit sonst einen
    # UnicodeEncodeError, den handleError() verschluckt. backslashreplace escaped
    # statt zu crashen; der Datei-Handler ist bereits utf-8.
    try:
      sys.stderr.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
      pass  # umgeleiteter/gepatchter Stream ohne reconfigure
    console = logging.StreamHandler(sys.stderr)
    console.setLevel(numeric_level)
    console.setFormatter(_CompactFormatter())
    root.addHandler(console)

  # Datei-Handler (mit Rotation)
  if log_to_file:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    file_handler = logging.handlers.RotatingFileHandler(
      LOG_FILE,
      maxBytes=LOG_MAX_BYTES,
      backupCount=LOG_BACKUP_COUNT,
      encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG)  # Alles in die Datei
    file_handler.setFormatter(_FileFormatter())
    root.addHandler(file_handler)

  # Modul-spezifische Levels setzen
  for module_name, module_level in MODULE_LEVELS.items():
    mod_logger = logging.getLogger(module_name)
    mod_level = getattr(logging, module_level.upper(), numeric_level)
    if numeric_level < mod_level:
      mod_level = numeric_level
    mod_logger.setLevel(mod_level)

  # Externe Bibliotheken ruhigstellen
  logging.getLogger("librosa").setLevel(logging.WARNING)
  logging.getLogger("numba").setLevel(logging.WARNING)
  logging.getLogger("audioread").setLevel(logging.WARNING)
  logging.getLogger("matplotlib").setLevel(logging.WARNING)
  logging.getLogger("PIL").setLevel(logging.WARNING)
  logging.getLogger("requests").setLevel(logging.WARNING)

  logger = logging.getLogger(__name__)
  logger.info(f"Logging initialisiert (Level: {level})")
  if log_to_file:
    logger.debug(f"Log-Datei: {LOG_FILE}")

  return root


def set_module_level(module_name, level):
  """
  Aendert den Log-Level eines einzelnen Moduls zur Laufzeit.

  Beispiel:
      set_module_level("hpg_core.analysis", "DEBUG")
  """
  mod_logger = logging.getLogger(module_name)
  mod_logger.setLevel(getattr(logging, level.upper(), logging.INFO))


def get_debug_logger(name):
  """
  Shortcut fuer Module: Erstellt Logger und gibt ihn zurueck.

  Verwendung:
      from hpg_core.logging_config import get_debug_logger
      logger = get_debug_logger(__name__)
  """
  return logging.getLogger(name)


# === Worker-Logging-Bruecke (Analyseprozesse -> Hauptprozess -> hpg.log) ===
_track_log_state = threading.local()
_track_log_lock = threading.Lock()
_process_track_name = None


@contextmanager
def track_log_context(file_path):
  """Bindet den aktuellen Dateinamen (nie den vollen Pfad) an Warnungen/Fehler dieses Workers."""
  global _process_track_name
  previous_thread = getattr(_track_log_state, "track_name", None)
  name = os.path.basename(os.fspath(file_path)) if file_path else None
  resolved = name or None
  _track_log_state.track_name = resolved
  with _track_log_lock:
    previous_process = _process_track_name
    _process_track_name = resolved
  try:
    yield
  finally:
    _track_log_state.track_name = previous_thread
    with _track_log_lock:
      _process_track_name = previous_process


class _WorkerQueueHandler(logging.handlers.QueueHandler):
  """Sendet nur WARNING+ aus Analyseprozessen an den Hauptprozess; nie blockierend."""

  def __init__(self, log_queue):
    super().__init__(log_queue)
    self.setLevel(logging.WARNING)

  def prepare(self, record):
    # Nachricht und Traceback vor dem Picklen im Worker aufloesen.
    msg = record.getMessage()
    if record.exc_info and not record.exc_text:
      record.exc_text = logging.Formatter().formatException(record.exc_info)
    track_name = getattr(_track_log_state, "track_name", None)
    if not track_name:
      with _track_log_lock:
        track_name = _process_track_name
    if track_name and f"[{track_name}]" not in msg:
      msg = f"[{track_name}] {msg}"
    prepared = logging.LogRecord(
      name=record.name,
      level=record.levelno,
      pathname=record.pathname,
      lineno=record.lineno,
      msg=msg,
      args=None,
      exc_info=None,
      func=record.funcName,
      sinfo=record.stack_info,
    )
    prepared.created = record.created
    prepared.msecs = record.msecs
    prepared.relativeCreated = record.relativeCreated
    prepared.exc_text = record.exc_text
    return prepared

  def enqueue(self, record):
    try:
      self.queue.put_nowait(record)
    except Exception:
      pass


def configure_worker_logging(log_queue):
  """Konfiguriert das Logging eines Analyse-Worker-Prozesses (nur WARNING+ ueber Queue)."""
  root = logging.getLogger()
  for handler in root.handlers[:]:
    root.removeHandler(handler)
    try:
      handler.close()
    except Exception:
      pass
  root.setLevel(logging.WARNING)
  root.addHandler(_WorkerQueueHandler(log_queue))


class WorkerLogBridge:
  """Empfaengt WARNING+-Records eines Worker-Pools und schreibt sie im Hauptprozess in hpg.log."""

  def __init__(self):
    self.queue = mp.Queue()
    self._stop_event = threading.Event()
    self._thread = None

  def start(self):
    if self._thread is not None:
      return
    self._thread = threading.Thread(
      target=self._run, daemon=True, name="hpg-worker-log-bridge"
    )
    self._thread.start()

  @staticmethod
  def _dispatch(record):
    if not isinstance(record, logging.LogRecord) or record.levelno < logging.WARNING:
      return
    root = logging.getLogger()
    for handler in tuple(root.handlers):
      try:
        if record.levelno >= handler.level:
          handler.handle(record)
      except Exception:
        pass

  _MAX_CONSECUTIVE_DECODE_ERRORS = 20

  def _run(self):
    consecutive_errors = 0
    while True:
      try:
        if self._stop_event.is_set():
          record = self.queue.get_nowait()
        else:
          record = self.queue.get(timeout=0.05)
      except queue.Empty:
        if self._stop_event.is_set():
          break
        continue
      except (OSError, EOFError):
        break
      except Exception:
        consecutive_errors += 1
        if consecutive_errors >= self._MAX_CONSECUTIVE_DECODE_ERRORS:
          break
        continue
      consecutive_errors = 0
      self._dispatch(record)

  def stop(self):
    self._stop_event.set()
    thread = self._thread
    if thread is not None:
      thread.join(timeout=2.0)
      if thread.is_alive():
        return
      self._thread = None
    try:
      self.queue.close()
    except Exception:
      pass
    try:
      self.queue.cancel_join_thread()
    except Exception:
      pass
