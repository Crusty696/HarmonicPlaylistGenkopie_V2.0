"""Regression for cross-process mixing of Numba gufunc cache files."""
import multiprocessing
import os
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor

import pytest

from hpg_core import jit_cache


def _probe(root):
    import numba
    from hpg_core.jit_cache import ensure_private_jit_cache

    inherited = numba.config.CACHE_DIR
    ensure_private_jit_cache()
    cache = Path(numba.config.CACHE_DIR)
    assert cache.parent == root
    assert str(cache) == os.environ["NUMBA_CACHE_DIR"] != inherited
    assert (cache / "pair").read_bytes() == b"complete"
    (cache / "pair").write_bytes(b"private")
    ensure_private_jit_cache()
    assert numba.config.CACHE_DIR == str(cache)
    return cache


def test_spawned_renderers_copy_only_published_cache(tmp_path, monkeypatch):
    ready = tmp_path / "ready"
    ready.mkdir()
    (ready / "pair").write_bytes(b"complete")
    monkeypatch.setenv("HPG_JIT_ROOT", str(tmp_path))
    monkeypatch.setenv("NUMBA_CACHE_DIR", str(tmp_path / "old"))
    ctx = multiprocessing.get_context("spawn")
    with (ProcessPoolExecutor(1, mp_context=ctx) as a,
          ProcessPoolExecutor(1, mp_context=ctx) as b):
        futures = [pool.submit(_probe, tmp_path) for pool in (a, b)]
        first, second = [future.result(timeout=60) for future in futures]
        assert first != second
    assert (ready / "pair").read_bytes() == b"complete"
    assert os.environ["NUMBA_CACHE_DIR"] == str(tmp_path / "old")


@pytest.mark.parametrize("partial", [True, False])
def test_incomplete_seed_never_used(tmp_path, monkeypatch, partial):
    import numba

    def interrupted_copy(src, dst, **kwargs):
        (Path(dst) / "half").touch()
        raise OSError("copy interrupted")

    (tmp_path / ("ready" if partial else "unfinished")).mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(jit_cache, "_owner", None)
        patch.setattr(jit_cache, "_directory", None)
        patch.setattr(multiprocessing, "parent_process", lambda: object())
        patch.setattr(jit_cache.shutil, "copytree", interrupted_copy)
        patch.setenv("HPG_JIT_ROOT", str(tmp_path))
        patch.setenv("NUMBA_CACHE_DIR", str(tmp_path / "old"))
        jit_cache.ensure_private_jit_cache()
        cache = Path(numba.config.CACHE_DIR)
        assert cache.parent == tmp_path
        assert not list(cache.iterdir())
        jit_cache._directory.cleanup()
    numba.config.reload_config()
