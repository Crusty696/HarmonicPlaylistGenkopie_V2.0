"""Regression: ein Per-Task-Timeout darf den Restlauf nicht auf einen Worker drosseln."""

from concurrent.futures.process import BrokenProcessPool

import pytest

from hpg_core import parallel_analyzer as pa


class _Track:
  analysis_mode = next(iter(__import__("hpg_core.caching").caching.VALID_ANALYSIS_MODES))

  def __init__(self, path):
    self.filePath = path


class _Future:
  def __init__(self, path, broken=False):
    self.path = path
    self.broken = broken

  def result(self, timeout=None):
    if self.broken:
      raise BrokenProcessPool("synthetisch")
    return _Track(self.path)


def _run(monkeypatch, files, hanging=(), crashing=(), cancel_callback=None, progress=None, pools=None):
  """Fake-Pool mit Fake-Uhr: haengende Futures werden nie fertig."""
  pools = [] if pools is None else pools
  clock = [0.0]

  class Executor:
    def __init__(self, workers):
      self.workers = workers
      self.submitted = []
      pools.append(self)

    def submit(self, _fn, path, _deadline, _policy):
      self.submitted.append(path)
      return _Future(path, broken=path in crashing and self.workers > 1)

    def shutdown(self, **_kwargs):
      pass

  def fake_wait(futures, timeout=None, return_when=None):
    done = {future for future in futures if future.path not in hanging}
    if not done:
      clock[0] += 100.0
    return done, set(futures) - done

  monkeypatch.setattr(pa, "_create_executor", lambda workers, owner=None: Executor(workers))
  monkeypatch.setattr(pa, "wait", fake_wait)
  monkeypatch.setattr(pa.time, "monotonic", lambda: clock[0])
  monkeypatch.setattr(pa.mp, "cpu_count", lambda: 8)
  monkeypatch.setattr(pa.config, "analysis_timeout_seconds", lambda _workers: 180)
  tracks = pa.ParallelAnalyzer(max_workers=2).analyze_files(
    files,
    progress_callback=(lambda done, total, msg: progress.append((done, msg))) if progress is not None else None,
    cancel_callback=cancel_callback,
  )
  return pools, [track.filePath for track in tracks]


def test_timeout_keeps_parallel_pool_for_healthy_tracks(monkeypatch):
  files = [f"t{i}.wav" for i in range(8)]
  progress = []
  pools, done = _run(monkeypatch, files, hanging={"t1.wav"}, progress=progress)

  assert done == [path for path in files if path != "t1.wav"]
  assert [pool.workers for pool in pools] == [2] * len(pools)
  submitted = [path for pool in pools for path in pool.submitted]
  assert submitted.count("t1.wav") == 1
  assert [msg for _, msg in progress].count("[TIMEOUT] t1.wav") == 1
  assert [count for count, _ in progress if count] == list(range(1, 9))


def test_several_hanging_tracks_terminate_and_keep_workers(monkeypatch):
  files = [f"t{i}.wav" for i in range(8)]
  hanging = {"t0.wav", "t1.wav", "t5.wav"}
  pools, done = _run(monkeypatch, files, hanging=hanging)

  assert done == [path for path in files if path not in hanging]
  assert {pool.workers for pool in pools} == {2}


def test_broken_pool_still_uses_serial_recovery(monkeypatch):
  files = [f"t{i}.wav" for i in range(6)]
  pools, done = _run(monkeypatch, files, crashing={"t2.wav"})

  assert done == files
  assert 1 in [pool.workers for pool in pools]


def test_cancel_after_timeout_starts_no_new_pool(monkeypatch):
  files = [f"t{i}.wav" for i in range(6)]
  progress = []
  pools = []

  def cancel():
    return any(msg.startswith("[TIMEOUT]") for _, msg in progress)

  with pytest.raises(InterruptedError):
    _run(
      monkeypatch, files, hanging={"t0.wav", "t1.wav"},
      cancel_callback=cancel, progress=progress, pools=pools,
    )
  assert len(pools) == 1
  assert pools[0].submitted == ["t0.wav", "t1.wav"]


def test_healthy_inflight_track_is_resubmitted_once(monkeypatch):
  pools = []
  progress = []
  clock = [0.0]

  class Executor:
    def __init__(self):
      self.submitted = []
      pools.append(self)

    def submit(self, _fn, path, _deadline, _policy):
      self.submitted.append(path)
      future = _Future(path)
      future.pool = len(pools)
      return future

    def shutdown(self, **_kwargs):
      pass

  def fake_wait(futures, timeout=None, return_when=None):
    # Pool 1: t0 haengt, t1 wird fertig, t2 (spaeter gestartet) laeuft noch.
    done = {
      future for future in futures
      if future.pool > 1 or future.path == "t1.wav"
    }
    clock[0] += 100.0
    return done, set(futures) - done

  monkeypatch.setattr(pa, "_create_executor", lambda workers, owner=None: Executor())
  monkeypatch.setattr(pa, "wait", fake_wait)
  monkeypatch.setattr(pa.time, "monotonic", lambda: clock[0])
  monkeypatch.setattr(pa.mp, "cpu_count", lambda: 8)
  monkeypatch.setattr(pa.config, "analysis_timeout_seconds", lambda _workers: 180)

  tracks = pa.ParallelAnalyzer(max_workers=2).analyze_files(
    ["t0.wav", "t1.wav", "t2.wav"],
    progress_callback=lambda count, total, msg: progress.append((count, msg)),
  )

  assert [pool.submitted for pool in pools] == [
    ["t0.wav", "t1.wav", "t2.wav"], ["t2.wav"],
  ]
  assert [track.filePath for track in tracks] == ["t1.wav", "t2.wav"]
  assert [msg for _, msg in progress if "t2.wav" in msg] == ["Neu analysiert: t2.wav"]
  assert [count for count, _ in progress] == [0, 1, 2, 3]
