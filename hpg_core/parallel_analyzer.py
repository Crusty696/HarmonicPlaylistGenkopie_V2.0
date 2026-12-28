"""
Multi-core audio analysis engine for Harmonic Playlist Generator

Provides parallel processing capabilities using ProcessPoolExecutor for
CPU-intensive audio analysis tasks with smart multi-core scaling (up to 50% of cores).
"""

import logging
import os
import multiprocessing as mp
import time
import tempfile
import shutil
import uuid
from collections import deque
from functools import partial
from pathlib import Path
from .ai_models import cue_service
from contextlib import ExitStack
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from typing import List, Callable, Optional
from .models import Track
from . import config
from . import logging_config

logger = logging.getLogger(__name__)


def _cleanup_warning(message, *args) -> None:
    # Cleanup darf die urspruengliche Exception auch bei Logging-Fehlern nicht maskieren.
    try:
        logger.warning(message, *args)
    except BaseException:
        pass


def _remove_owned_cache(root: Path, identity) -> None:
    try:
        stat = root.lstat()
        if (root.is_symlink() or root.is_junction() or root.resolve() != root
                or (stat.st_dev, stat.st_ino) != identity):
            _cleanup_warning("Cache-Wurzel ersetzt; bleibt erhalten: %s", root)
            return
        shutil.rmtree(root)
    except FileNotFoundError:
        pass
    except BaseException as error:
        _cleanup_warning("Cache-Cleanup fehlgeschlagen (%s): %s", root, error)


def _create_executor(max_workers: int, cue_owner=None, *, use_rekordbox=True) -> ProcessPoolExecutor:
    # Nur der Parent besitzt diese frische, exakte Pool-Wurzel, nicht fremde Caches.
    root = Path(tempfile.mkdtemp(prefix="hpg-jit-pool-")).resolve()
    stat = root.lstat()
    identity = (stat.st_dev, stat.st_ino)
    cue_client = cue_owner.register_generation() if cue_owner else None
    log_bridge = logging_config.WorkerLogBridge()
    log_bridge.start()
    try:
        executor = ProcessPoolExecutor(
            max_workers=max_workers,
            initializer=_worker_init,
            initargs=(str(root), cue_client, use_rekordbox, log_bridge.queue),
        )
    except BaseException:
        # Der Executor-Konstruktor startet noch keine Worker; Submit tut dies erst.
        log_bridge.stop()
        _remove_owned_cache(root, identity)
        raise
    executor._hpg_cue_owner = cue_owner
    executor._hpg_cue_generation = cue_client.generation if cue_client else None
    executor._hpg_cache_root = root
    executor._hpg_cache_identity = identity
    executor._hpg_log_bridge = log_bridge
    return executor


def _shutdown_executor(executor: ProcessPoolExecutor) -> None:
    cue_owner = getattr(executor, '_hpg_cue_owner', None)
    if cue_owner is not None:
        cue_owner.cancel_generation(executor._hpg_cue_generation)
    # Refs VOR shutdown sichern: CPython setzt danach _processes auf None.
    try:
        inventory = getattr(executor, "_processes", None)
        if inventory is not None:
            executor._hpg_process_refs = tuple(inventory.values())
        processes = getattr(executor, "_hpg_process_refs", None)
    except BaseException as error:
        _cleanup_warning("Child-Prozessliste nicht lesbar: %s", error)
        processes = None
    try:
        executor.shutdown(wait=False, cancel_futures=True)
    finally:
        ended = processes is not None
        for process in processes or ():
            joined = False
            for action in (None, "terminate", "kill"):
                try:
                    if action is not None:
                        getattr(process, action)()
                    process.join(timeout=1.0)
                    joined = True
                except BaseException as error:
                    _cleanup_warning("Child-Reaping fehlgeschlagen: %s", error)
                try:
                    if not process.is_alive() and joined:
                        break
                except BaseException as error:
                    _cleanup_warning("Child-Status nicht lesbar: %s", error)
            else:
                ended = False
        log_bridge = getattr(executor, "_hpg_log_bridge", None)
        if log_bridge is not None:
            executor._hpg_log_bridge = None
            log_bridge.stop()
        root = getattr(executor, "_hpg_cache_root", None)
        if root is not None:
            if ended:
                _remove_owned_cache(root, executor._hpg_cache_identity)
            else:
                _cleanup_warning("Cache bleibt erhalten; Worker-Ende unbestaetigt: %s", root)


def _terminate_executor_processes(executor: ProcessPoolExecutor) -> None:
    """Begrenztes Best-effort-Reaping, ohne die urspruengliche Exception zu maskieren."""
    try:
        _shutdown_executor(executor)
    except BaseException as error:
        _cleanup_warning("Executor-Cleanup ohne Wait fehlgeschlagen: %s", error)


def _is_successful_analysis_result(track: Track | None) -> bool:
    """Akzeptiert nur belastbare Track-Ergebnisse, keine Decode-Platzhalter."""
    # caching importiert Analyse-Abhaengigkeiten: erst nach dem Worker-Initializer.
    from .caching import VALID_ANALYSIS_MODES
    return (
        track is not None
        and getattr(track, "analysis_mode", None) in VALID_ANALYSIS_MODES
    )


def get_optimal_worker_count(file_count: Optional[int] = None) -> int:
    """
    Determines optimal number of worker processes based on CPU count and workload.

    Uses smart dynamic allocation:
    - Small CPUs (≤12 cores): Up to 6 cores
    - Large CPUs (>12 cores): Up to 50% of cores, capped at four stable
      audio-decoder workers for Windows native-library safety

    Args:
        file_count: Number of files to process (optional)

    Returns:
        int: Optimal number of workers (minimum 1, scales with CPU)
    """
    cpu_count = mp.cpu_count()

    # M3 Audit-Fix: Konfigurierbar ueber config.py (config.PARALLEL_MAX_WORKERS)
    if config.PARALLEL_MAX_WORKERS is not None:
        return min(cpu_count, max(1, int(config.PARALLEL_MAX_WORKERS)))

    # Smart scaling: use the better of the two strategies
    # - Small CPU strategy: min(6, cpu_count)
    # - Large CPU strategy: cpu_count // 2
    max_workers = min(
        max(min(6, cpu_count), cpu_count // 2),
        config.PARALLEL_AUTO_MAX_WORKERS,
    )

    if file_count:
        # Scale workers based on workload to avoid process overhead
        if file_count < 5:
            return 1  # Force single worker to avoid spawn overhead on Windows
        elif file_count < 10:
            return min(2, max_workers)  # Small workload: minimal parallelism
        elif file_count < 20:
            # Medium workload: half capacity — gegen cpu_count klemmen, sonst
            # liefert max(4, ...) auf 2-Kern-Maschinen 4 Worker (Oversubscription).
            return min(cpu_count, max(4, max_workers // 2))
        # For 20+ files, use full capacity

    return max_workers


def _free_ram_bytes() -> Optional[int]:
    """Freier physischer Speicher unter Windows, sonst None."""
    if os.name != "nt":
        return None
    import ctypes

    class MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [
            (name, ctypes.c_ulonglong)
            for name in ("total", "available", "total_page", "free_page",
                         "total_virtual", "free_virtual", "free_extended")
        ]

    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return status.available


def adaptive_worker_target(
    current: int, free_ram: Optional[int], ceiling: int, floor: int
) -> int:
    """Ein Schritt mehr oder weniger je nach freiem RAM, nie unter den Startwert.

    Ruhende Prozesse behalten ihren Speicher: Drosseln unter den Startwert
    gibt nichts frei und bremst nur.
    """
    if free_ram is None:
        return min(current, ceiling)
    spare = free_ram - config.PARALLEL_ADAPTIVE_RAM_RESERVE
    if spare >= config.PARALLEL_ADAPTIVE_RAM_PER_WORKER:
        current += 1
    elif spare < 0:
        current -= 1
    return max(floor, min(current, ceiling))


def _lower_own_priority() -> None:
    """Analyseprozesse weichen ComfyUI und der Oberflaeche aus."""
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), 0x4000)  # BELOW_NORMAL


def _worker_init(cache_root: str, cue_client=None, use_rekordbox=True, log_queue=None) -> None:
    """AUDIT-FIX P-01 (2026-07-24): Prozess-Initializer — waermt die
    Rekordbox-Importer-Singleton (kompletter master.db-Scan) EINMAL pro
    Worker-Prozess statt bei jedem ersten analyze_track-Aufruf. Zusammen mit
    groesseren Batches (weniger Pool-Neustarts) spart das bei grossen
    Rekordbox-Libraries einen Grossteil der Anlaufzeit."""
    _lower_own_priority()
    if log_queue is not None:
        logging_config.configure_worker_logging(log_queue)
    cache = tempfile.mkdtemp(
        prefix=f"worker-{os.getpid()}-{uuid.uuid4().hex}-", dir=cache_root
    )
    cue_service.install_client(cue_client)
    os.environ["NUMBA_CACHE_DIR"] = cache
    from numba import config as numba_config
    numba_config.reload_config()
    if not use_rekordbox:
        return
    try:
        from .rekordbox_importer import get_rekordbox_importer
        get_rekordbox_importer()
    except Exception:
        # Rekordbox optional — Fehler hier darf den Worker nicht kippen
        pass


def _analyze_track_wrapper(file_path: str, deadline: float | None = None,
                          cache_policy: str = "reuse", *, use_rekordbox=True) -> Track | None:
    """
    Wrapper function for analyze_track() that can be pickled for multiprocessing.

    This function must be at module level for Windows multiprocessing compatibility.

    Args:
        file_path: Path to audio file

    Returns:
        Track object or None if analysis failed
    """
    with logging_config.track_log_context(file_path):
        try:
            from .analysis import analyze_track
            with cue_service.request_deadline(deadline):
                if not use_rekordbox:
                    return analyze_track(file_path, cache_policy=cache_policy, use_rekordbox=False)
                return analyze_track(file_path, cache_policy=cache_policy)
        except Exception as e:
            logger.error(f"Worker fehlgeschlagen fuer {os.path.basename(file_path)}: {e}")
            return None


class ParallelAnalyzer:
    """
    Multi-core audio analysis engine using ProcessPoolExecutor.

    Provides:
    - Intelligent worker count selection
    - Progress callbacks for GUI integration
    - Robust error handling with graceful degradation
    - Timeout protection for corrupted files
    - Memory optimization for large playlists
    """

    def __init__(self, max_workers: Optional[int] = None):
        """
        Initialize parallel analyzer.

        Args:
            max_workers: Maximum number of worker processes (default: auto-detect, smart scaling)
        """
        cpu_count = mp.cpu_count()
        # Use smart allocation if max_workers not explicitly provided
        default_workers = get_optimal_worker_count()
        self._explicit_max_workers = max_workers is not None
        self.max_workers = min(max_workers or default_workers, cpu_count)
        logger.info(f"Initialisiert mit {self.max_workers} Workers (CPU: {cpu_count} Kerne)")

    def analyze_files(
        self,
        file_paths: List[str],
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        cancel_callback: Optional[Callable[[], bool]] = None,
        *,
        cache_policy: str = "reuse",
        result_callback: Optional[Callable[[str, Track | None, str], None]] = None,
        use_rekordbox: bool = True,
    ) -> List[Track]:
        """
        Analyze multiple audio files in parallel, with robust recovery from C-level worker crashes.

        Args:
            file_paths: List of file paths to analyze
            progress_callback: Optional callback(current, total, status_message)

        Returns:
            Successful tracks in input order, omitting failed analyses.
        """
        if type(cache_policy) is not str or cache_policy not in {"reuse", "fresh", "only"}:
            raise ValueError("cache_policy muss 'reuse', 'fresh' oder 'only' sein")
        if not file_paths:
            return []
        if cancel_callback and cancel_callback():
            raise InterruptedError("Analysis cancelled by user")

        create_pool = _create_executor
        analyze = _analyze_track_wrapper
        if not use_rekordbox:
            create_pool = partial(create_pool, use_rekordbox=False)
            analyze = partial(analyze, use_rekordbox=False)
        total_files = len(file_paths)
        analyzed_tracks = [None] * total_files  # Pre-allocate result list
        finished_count = 0
        completed_count = 0

        worker_count = (
            min(self.max_workers, total_files)
            if self._explicit_max_workers
            else get_optimal_worker_count(total_files)
        )
        # Nur "Automatisch" waechst im Lauf; feste Vorgaben bleiben fest.
        adaptive = (
            not self._explicit_max_workers
            and config.PARALLEL_MAX_WORKERS is None
            and total_files >= 20
        )
        in_flight = worker_count
        if adaptive:
            worker_count = max(
                worker_count,
                min(config.PARALLEL_ADAPTIVE_MAX_WORKERS, mp.cpu_count() - 2),
            )
        start_count = in_flight
        task_timeout = config.analysis_timeout_seconds(worker_count)
        # Batch mindestens 2 Tasks pro Worker, sonst laufen Prozesse leer
        # (Pool-Start ist teuer: Spawn + librosa-Import + Rekordbox-DB-Scan pro
        # Prozess). AUDIT-FIX P-01 (2026-07-24): Obergrenze 48 -> 200 angehoben.
        # Bei 1000 Tracks fielen vorher ~21 Pool-Neustarts an (je Neustart:
        # librosa-Import + kompletter master.db-Scan in JEDEM Worker); jetzt
        # ~5 Pools. Track-Objekte halten kein Audio -> Memory unkritisch.
        BATCH_SIZE = min(200, max(worker_count * 2, total_files // 4))

        if progress_callback:
            progress_callback(0, total_files, f"Analyse startet mit {worker_count} Prozessen …")

        logger.info(f"Verarbeite {total_files} Dateien mit {worker_count} Workers in Batches von {BATCH_SIZE}...")

        from concurrent.futures.process import BrokenProcessPool

        # Ein Pool bleibt ueber Batches bestehen, bis er BATCH_SIZE Titel wirklich
        # neu gerechnet hat. Geladene Analysen wachsen im Speicher nicht an; ihr
        # Pool-Neustart alle 200 Titel kostete nur Zeit.
        executor = None
        fresh_in_pool = 0

        with (cue_service.CueServiceOwner(max_workers=min(worker_count, 2)) as cue_owner,
              ExitStack() as pool_guard):
            # Auch ein Abbruch zwischen zwei Batches beendet den laufenden Pool.
            pool_guard.callback(
                lambda: executor is not None and _terminate_executor_processes(executor))
            # Process in batches
            batches = deque(
                list(range(start, min(start + BATCH_SIZE, total_files)))
                for start in range(0, total_files, BATCH_SIZE)
            )
            while batches:
                if cancel_callback and cancel_callback():
                    raise InterruptedError("Analysis cancelled by user")
                batch_indices = batches.popleft()
                batch_paths = [file_paths[idx] for idx in batch_indices]

                logger.info(f"Starte Batch ab Datei {batch_indices[0] + 1} ({len(batch_paths)} Dateien)...")

                pool_broken = False
                restart_pool = False
                adjusted_at = time.monotonic()
                batch_results = {}  # index -> Track or None

                try:
                    # Use ProcessPoolExecutor for true parallel processing (bypasses GIL)
                    # AUDIT-FIX P-01: initializer waermt die Rekordbox-Singleton
                    # einmal pro Worker-Prozess statt bei jedem ersten Task.
                    if executor is None:
                        executor = create_pool(worker_count, cue_owner)
                        fresh_in_pool = 0

                    def terminate_executor() -> None:
                        nonlocal executor
                        if executor is not None:
                            stopping, executor = executor, None
                            _terminate_executor_processes(stopping)

                    try:
                        # M10-Fix + AUDIT-FIX N-04 (2026-07-26): Haenger-Deadline
                        # haengt jetzt an worker_count statt an der Batch-Groesse.
                        # Vorher wuchs die Gesamt-Deadline proportional zur
                        # Batch-Groesse (bei 200er-Batches bis ~2,8 h, bevor ein
                        # haengender Worker erkannt wurde). Jetzt ist sie eine
                        # INAKTIVITAETS-Deadline pro Wartezyklus: solange
                        # ueberhaupt Futures fertig werden, darf der Batch
                        # beliebig lange laufen — erst wenn laenger als
                        # hang_timeout KEIN einziges Future fertig wird, gelten
                        # die Worker als haengend. Zusaetzlich gedeckelt auf
                        # config.PARALLEL_HANG_DEADLINE_MAX (~24.5 min).
                        hang_timeout = min(
                            config.PARALLEL_HANG_DEADLINE_MAX,
                            task_timeout * worker_count + 30,
                        )
                        try:
                            # Hoechstens ein Task pro Worker bleibt gleichzeitig
                            # aktiv. Dadurch ist der per-Task-Timeout wirklich
                            # messbar; ein voller Batch mit bereits eingereihten
                            # Futures konnte zuvor nur ueber die globale
                            # Haenger-Deadline erkannt werden.
                            future_to_idx = {}
                            submitted_at = {}
                            pending_futures = set()
                            next_batch_offset = 0

                            def submit_available() -> None:
                                nonlocal next_batch_offset
                                while (
                                    next_batch_offset < len(batch_paths)
                                    and len(pending_futures) < in_flight
                                ):
                                    idx = batch_indices[next_batch_offset]
                                    submitted = time.monotonic()
                                    deadline = submitted + task_timeout
                                    future = executor.submit(
                                        analyze, batch_paths[next_batch_offset],
                                        deadline, cache_policy,
                                    )
                                    future_to_idx[future] = idx
                                    submitted_at[future] = submitted
                                    pending_futures.add(future)
                                    next_batch_offset += 1

                            submit_available()
                            no_progress_since = time.monotonic()
                            while pending_futures and not pool_broken:
                                now = time.monotonic()
                                overdue_futures = {
                                    future
                                    for future in pending_futures
                                    if now - submitted_at[future]
                                    >= task_timeout
                                }
                                # Bereits fertige Ergebnisse zuerst abholen, auch wenn
                                # der Parent erst nach ihrer Frist wieder pollt.
                                done_futures, _ = wait(
                                    pending_futures,
                                    timeout=0 if overdue_futures else min(0.5, hang_timeout),
                                    return_when=FIRST_COMPLETED,
                                )
                                if cancel_callback and cancel_callback():
                                    terminate_executor()
                                    raise InterruptedError("Analysis cancelled by user")
                                if overdue_futures and not done_futures:
                                    logger.warning(
                                        "Per-Task-Timeout bei %d Analyse(n) — Pool wird beendet",
                                        len(overdue_futures),
                                    )
                                    for future in overdue_futures:
                                        idx = future_to_idx[future]
                                        batch_results[idx] = None
                                        finished_count += 1
                                        if result_callback:
                                            result_callback(file_paths[idx], None, "[TIMEOUT]")
                                        if progress_callback:
                                            progress_callback(
                                                finished_count,
                                                total_files,
                                                f"[TIMEOUT] {os.path.basename(file_paths[idx])}",
                                            )
                                    # Haengenden Worker nur durch Pool-Ende loswerden.
                                    # Kein Absturz: Rest laeuft mit vollem Pool weiter.
                                    restart_pool = True
                                    terminate_executor()
                                    break

                                if not done_futures:
                                    # Kurze Polling-Intervalle halten den Cancel
                                    # responsiv; die grosse Deadline bleibt die
                                    # eigentliche Haenger-Erkennung.
                                    if time.monotonic() - no_progress_since >= hang_timeout:
                                        raise TimeoutError()
                                    continue

                                no_progress_since = time.monotonic()
                                pending_futures.difference_update(done_futures)

                                for future in done_futures:
                                    idx = future_to_idx[future]
                                    file_path = file_paths[idx]
                                    status_msg = ""

                                    try:
                                        # W5: Konfigurierbarer Timeout (schuetzt gegen korrupte Dateien)
                                        track = future.result(timeout=task_timeout)
                                        batch_results[idx] = track
                                        finished_count += 1
                                        if _is_successful_analysis_result(track):
                                            completed_count += 1
                                            action = "Aus Analyse-Cache geladen" if getattr(track, "analysis_origin", None) == "cache" else "Neu analysiert"
                                            status_msg = f"{action}: {os.path.basename(file_path)}"
                                        else:
                                            logger.warning(
                                                "Analyse fehlgeschlagen: %s",
                                                os.path.basename(file_path),
                                            )
                                            track = None
                                            batch_results[idx] = None
                                            status_msg = f"[FAILED] {os.path.basename(file_path)}"
                                    except TimeoutError:
                                        logger.warning(f"Timeout bei Analyse von {os.path.basename(file_path)}")
                                        status_msg = f"[TIMEOUT] {os.path.basename(file_path)}"
                                        batch_results[idx] = None
                                        finished_count += 1
                                    except (BrokenProcessPool, RuntimeError) as e:
                                        # Process pool crashed abruptly!
                                        logger.error(f"Worker-Crash (Pool beschaedigt) bei {os.path.basename(file_path)}: {e}")
                                        pool_broken = True
                                        # Break out to trigger recovery for unprocessed files in this batch
                                        break
                                    except Exception as e:
                                        logger.error(f"Fehler bei {os.path.basename(file_path)}: {e}")
                                        status_msg = f"[ERROR] {os.path.basename(file_path)}"
                                        batch_results[idx] = None
                                        finished_count += 1

                                    if result_callback and status_msg:
                                        result_callback(file_path, batch_results[idx], status_msg)
                                    if not pool_broken and progress_callback and status_msg:
                                        # H7-Fix: Cancel (InterruptedError) aus dem Callback darf
                                        # nicht als Pool-Crash interpretiert werden
                                        try:
                                            progress_callback(finished_count, total_files, status_msg)
                                        except InterruptedError:
                                            terminate_executor()
                                            raise
                                if adaptive and (
                                    time.monotonic() - adjusted_at
                                    >= config.PARALLEL_ADAPTIVE_INTERVAL_SECONDS
                                ):
                                    adjusted_at = time.monotonic()
                                    target = adaptive_worker_target(
                                        in_flight, _free_ram_bytes(), worker_count, start_count
                                    )
                                    if target != in_flight:
                                        logger.info("Analyseprozesse angepasst: %d -> %d", in_flight, target)
                                        in_flight = target
                                if not pool_broken and overdue_futures.isdisjoint(pending_futures):
                                    submit_available()
                        except TimeoutError:
                            # M10-Fix: Haenger-Deadline gerissen (haengender C-Level-Worker,
                            # den wait() nie als fertig meldet). Restliche Futures verwerfen und
                            # Worker-Prozesse hart beenden — sonst blockiert der
                            # Executor-Shutdown beim Verlassen des with-Blocks endlos.
                            skipped = [idx for idx in batch_indices if idx not in batch_results]
                            logger.error(
                                "Batch-Timeout: haengender Worker erkannt — Dateien uebersprungen: %s",
                                ", ".join(os.path.basename(file_paths[idx]) for idx in skipped),
                            )
                            for future in pending_futures:
                                future.cancel()
                            batch_results.update(dict.fromkeys(skipped))
                            finished_count += len(skipped)
                            terminate_executor()
                            if result_callback:
                                for idx in skipped:
                                    result_callback(file_paths[idx], None, "[TIMEOUT]")

                        if pool_broken:
                            # Abort execution of pending tasks in this broken pool
                            terminate_executor()

                    except BaseException:
                        # KeyboardInterrupt/SystemExit duerfen nie zuerst durch
                        # ProcessPoolExecutor.__exit__ -> shutdown(wait=True) laufen.
                        terminate_executor()
                        raise
                    else:
                        fresh_in_pool += sum(
                            getattr(track, "analysis_origin", None) != "cache"
                            for track in batch_results.values()
                        )
                        if executor is not None and (not batches or fresh_in_pool >= BATCH_SIZE):
                            try:
                                _shutdown_executor(executor)
                            except BaseException:
                                terminate_executor()
                                raise
                            executor = None

                except InterruptedError:
                    # H7-Fix: sauberer User-Abbruch — nach oben durchreichen,
                    # KEINE Safe-Mode-Reanalyse ausloesen
                    logger.info("Analyse durch Benutzer abgebrochen")
                    raise
                except Exception as pool_err:
                    logger.error(f"Genereller Pool-Fehler in Batch: {pool_err}")
                    pool_broken = True

                # Recovery mode for unprocessed files in this batch if the pool crashed
                if pool_broken:
                    if adaptive:
                        # Absturz: nicht weiter hochregeln, Rest wie bisher.
                        adaptive = False
                        worker_count = in_flight = start_count
                    unprocessed_indices = [idx for idx in batch_indices if idx not in batch_results]
                    logger.warning(f"Prozess-Pool abgestuerzt. Starte sicheren Recovery-Modus fuer {len(unprocessed_indices)} Dateien...")

                    # AUDIT-FIX PA-01 (2026-07-24): Executor MANUELL verwalten.
                    # Vorher stand das `future.result(timeout=...)` in einem
                    # `with ProcessPoolExecutor(...)`-Block — bei Timeout warf
                    # result() INNERHALB des with, sodass __exit__ =
                    # shutdown(wait=True) auf den haengenden Worker wartete und
                    # unbegrenzt blockierte (GUI-Freeze). Der terminate-Aufruf
                    # im except war unerreichbar. Jetzt: expliziter Executor,
                    # Cleanup garantiert im finally mit wait=False.
                    # AUDIT-FIX N-04 (2026-07-26): EIN Recovery-Executor fuer ALLE
                    # restlichen Dateien statt ein neuer Pool PRO Datei (vorher bei
                    # BrokenProcessPool spaet im 200er-Batch bis zu 199 Pool-Starts,
                    # je Start: Prozess-Spawn + librosa-Import + Rekordbox-Scan).
                    # Der Pool wird lazy angelegt und nur nach Crash/Timeout des
                    # Recovery-Workers fuer die naechste Datei neu erzeugt.
                    recovery_executor = None
                    try:
                        for idx in unprocessed_indices:
                            if cancel_callback and cancel_callback():
                                if recovery_executor is not None:
                                    _terminate_executor_processes(recovery_executor)
                                    recovery_executor = None
                                raise InterruptedError("Analysis cancelled by user")

                            file_path = file_paths[idx]
                            logger.info(f"Analysiere im Safe-Modus: {os.path.basename(file_path)}")

                            track = None
                            status_msg = ""
                            try:
                                if recovery_executor is None:
                                    recovery_executor = create_pool(1, cue_owner)
                                deadline = time.monotonic() + config.analysis_timeout_seconds(1)
                                future = recovery_executor.submit(
                                    analyze, file_path, deadline, cache_policy
                                )
                                while True:
                                    if cancel_callback and cancel_callback():
                                        _terminate_executor_processes(recovery_executor)
                                        recovery_executor = None
                                        raise InterruptedError("Analysis cancelled by user")
                                    done, _ = wait(
                                        {future}, timeout=0.5, return_when=FIRST_COMPLETED
                                    )
                                    if done:
                                        track = future.result()
                                        break
                                    if time.monotonic() >= deadline:
                                        raise TimeoutError()
                                if _is_successful_analysis_result(track):
                                    completed_count += 1
                                    action = "Aus Analyse-Cache geladen" if getattr(track, "analysis_origin", None) == "cache" else "Neu analysiert"
                                    status_msg = f"{action} (Wiederherstellung): {os.path.basename(file_path)}"
                                else:
                                    logger.warning(
                                        "Analyse im Safe-Modus fehlgeschlagen: %s",
                                        os.path.basename(file_path),
                                    )
                                    track = None
                                    status_msg = f"[FAILED] {os.path.basename(file_path)}"
                            except (BrokenProcessPool, RuntimeError) as e:
                                # Ein einzelner Worker-Crash beweist keine Dateikorruption:
                                # Auch der eingefrorene Prozessstart oder eine native Bibliothek
                                # kann vor der eigentlichen Analyse abgestuerzt sein.
                                logger.error(f"CRITICAL: C-Level Worker-Absturz im Safe-Modus; Datei wird uebersprungen: {os.path.basename(file_path)}: {e}")
                                status_msg = f"[CRASHED/SKIPPED] {os.path.basename(file_path)}"
                                track = None
                                # Pool ist beschaedigt — fuer die naechste Datei neu anlegen
                                if recovery_executor is not None:
                                    _terminate_executor_processes(recovery_executor)
                                    recovery_executor = None
                            except TimeoutError:
                                logger.warning(f"Timeout im Safe-Modus bei {os.path.basename(file_path)}")
                                # Haengender Worker blockiert den Pool — hart beenden
                                # und fuer die naechste Datei neu anlegen
                                if recovery_executor is not None:
                                    _terminate_executor_processes(recovery_executor)
                                    recovery_executor = None
                                status_msg = f"[TIMEOUT] {os.path.basename(file_path)}"
                                track = None
                            except InterruptedError:
                                raise
                            except Exception as e:
                                # Normaler Fehler kam als Ergebnis zurueck — der Pool
                                # ist intakt und wird weiterverwendet
                                logger.error(f"Fehler im Safe-Modus bei {os.path.basename(file_path)}: {e}")
                                status_msg = f"[ERROR] {os.path.basename(file_path)}"
                                track = None

                            batch_results[idx] = track
                            finished_count += 1
                            if result_callback:
                                result_callback(file_path, track, status_msg)
                            if progress_callback and status_msg:
                                progress_callback(finished_count, total_files, status_msg)
                    except BaseException:
                        if recovery_executor is not None:
                            _terminate_executor_processes(recovery_executor)
                            recovery_executor = None
                        raise
                    finally:
                        # Cleanup garantiert — auch bei InterruptedError aus dem Callback
                        if recovery_executor is not None:
                            executor_to_shutdown = recovery_executor
                            recovery_executor = None
                            try:
                                _shutdown_executor(executor_to_shutdown)
                            except BaseException:
                                _terminate_executor_processes(executor_to_shutdown)
                                raise

                # Apply batch results to master list
                for idx, track in batch_results.items():
                    analyzed_tracks[idx] = track

                if restart_pool:
                    # Jeder Neustart erledigt mindestens einen Titel: endliche Schleife.
                    remaining = [idx for idx in batch_indices if idx not in batch_results]
                    if remaining:
                        if cancel_callback and cancel_callback():
                            raise InterruptedError("Analysis cancelled by user")
                        batches.appendleft(remaining)

        # Filter out None values (failed analyses)
        successful_tracks = [
            track for track in analyzed_tracks
            if _is_successful_analysis_result(track)
        ]

        if cancel_callback and cancel_callback():
            raise InterruptedError("Analysis cancelled by user")
        logger.info(f"Analyse fertig: {len(successful_tracks)}/{total_files} erfolgreich")

        return successful_tracks
