"""Keep Numba's separately cached functions and gufunc wrappers together."""

import logging
import multiprocessing
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading


_lock = threading.Lock()
_owner = None
_directory = None
_warmup = None


def ensure_private_jit_cache():
    """Use one fresh directory per process, including spawned render workers."""
    global _owner, _directory
    pid = os.getpid()
    with _lock:
        if _owner == pid:
            return
        # The app owns the outer directory so even terminated pool workers
        # leave no cache behind when the app exits. Standalone tools can
        # start directly in a worker without an app-owned directory.
        parent = multiprocessing.parent_process()
        root = os.environ.get("HPG_JIT_ROOT") if parent is not None else None
        def fresh():
            return tempfile.TemporaryDirectory(
                prefix=f"hpg-jit-{pid}-", dir=root, ignore_cleanup_errors=True,
            )

        directory = fresh()
        # Never copy a work in progress. The seed appears in one rename
        # only after both the compiled function and its wrapper ran.
        if root and (Path(root) / "ready").is_dir():
            try:
                shutil.copytree(Path(root) / "ready", directory.name, dirs_exist_ok=True)
            except OSError:
                # A partial copy can contain just one half of a gufunc pair.
                directory.cleanup()
                directory = fresh()
                logging.getLogger(__name__).warning("JIT-Kopie unvollständig, kompiliere lokal", exc_info=True)
        os.environ["NUMBA_CACHE_DIR"] = directory.name
        if "numba" in sys.modules:
            from numba import config
            config.reload_config()
        os.environ["HPG_JIT_ROOT"] = directory.name
        _directory = directory
        _owner = pid


def check_render_pitch():
    """Exercise the real interpolation path in a fresh spawned process."""
    import numpy as np
    from .transition_renderer import _measure_local_key

    inherited = os.environ.get("NUMBA_CACHE_DIR")
    sr = 22050
    phase = 2 * np.pi * np.arange(7 * sr) / sr
    tone = np.column_stack((np.sin(442 * phase), np.sin(663 * phase))).astype(np.float32)
    pitch = _measure_local_key(tone, sr)
    from numba import config
    if (config.CACHE_DIR != os.environ["NUMBA_CACHE_DIR"]
            or config.CACHE_DIR == inherited or pitch["key"] != "11B"
            or pitch["signal_status"] != "harmonic_measured"):
        raise RuntimeError("Isolierte Tonhöhenprüfung fehlgeschlagen")
    return pitch["key"]


def _prepare_seed(root):
    from .parallel_analyzer import _lower_own_priority
    _lower_own_priority()
    check_render_pitch()
    Path(_directory.name).rename(Path(root) / "ready")


def start_render_warmup():
    """Overlap compilation with the library scan, outside the search budget."""
    global _warmup
    if _owner != os.getpid() or multiprocessing.parent_process() is not None:
        return
    if (_warmup is not None and _warmup.is_alive()) or (Path(_directory.name) / "ready").is_dir():
        return
    try:
        process = multiprocessing.get_context("spawn").Process(
            target=_prepare_seed, args=(_directory.name,), daemon=True,
        )
        process.start()
        _warmup = process
    except (OSError, RuntimeError):
        logging.getLogger(__name__).warning("Tonprüfung startet ohne Vorwärmung", exc_info=True)
