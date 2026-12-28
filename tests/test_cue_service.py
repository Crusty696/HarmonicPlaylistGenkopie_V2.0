import json
import multiprocessing as mp
import os
import socket
import threading
import time

import numpy as np
import pytest

from hpg_core.ai_models import cue_service as cs
from hpg_core.ai_models.process_runtime import OwnedModelProcess


def test_wire_roundtrip():
    audio = np.arange(20, dtype=np.float32)
    data = cs.encode_audio(audio, 22050, [], window_start_s=0., track_duration_s=1., verified_grid=True)
    header, restored = cs.decode_audio(data)
    np.testing.assert_array_equal(audio, restored)
    assert header['sample_rate'] == 22050


def test_wire_rejects_truncated():
    data = cs.encode_audio(np.zeros(20, np.float32), 22050, [], window_start_s=0., track_duration_s=1., verified_grid=True)
    with pytest.raises(ValueError):
        cs.decode_audio(data[:-1])


def test_owner_lazy():
    with cs.CueServiceOwner() as owner:
        client = owner.register_generation()
        assert owner.model_pid is None
        assert client.score(np.ones(10, np.float32), 22050, [], window_start_s=0., track_duration_s=1., verified_grid=True) == []
        assert owner.model_pid is None


def test_parallel_broker_accepts_second_job_before_first_finishes(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    entered = threading.Barrier(2)
    active = 0
    peak = 0
    lock = threading.Lock()

    class Lane:
        pid = None

        def __init__(self, *args, **kwargs):
            pass

        def call(self, payload, **kwargs):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                entered.wait(timeout=3)
                header, _ = cs.decode_audio(payload)
                return cs._json(cs._diagnostics(header['candidates'], 'parallel_probe'))
            finally:
                with lock:
                    active -= 1

        def close(self):
            pass

    monkeypatch.setattr(cs, 'OwnedModelProcess', Lane)
    with cs.CueServiceOwner(max_workers=2) as owner:
        client = owner.register_generation()
        with ThreadPoolExecutor(4) as pool:
            jobs = [pool.submit(worker_request, client) for _ in range(4)]
            answers = [job.result(timeout=8) for job in jobs]
        assert peak == 2
        assert all(answer[0]['reason'] == 'parallel_probe' for answer in answers)


def native_parallel_probe(payload):
    from pathlib import Path
    parameters = json.loads(payload)
    started = time.perf_counter()
    Path(parameters['marker']).write_text(str(os.getpid()), encoding='ascii')
    end = time.monotonic() + 5
    while not Path(parameters['other']).exists():
        if time.monotonic() >= end:
            raise TimeoutError('second model process did not run concurrently')
        time.sleep(.01)
    if parameters.get('block'):
        time.sleep(30)
    return cs._json(dict(pid=os.getpid(), started=started, ended=time.perf_counter()))


@pytest.mark.parametrize('cancel', [False, True])
def test_path_jobs_use_two_real_processes_and_reap_them(tmp_path, monkeypatch, cancel):
    from concurrent.futures import ThreadPoolExecutor
    import psutil
    monkeypatch.setattr(cs, 'OwnedModelProcess', lambda *args, **kwargs:
                        OwnedModelProcess(__name__, 'native_parallel_probe', **kwargs))
    markers = [tmp_path / f'process-{index}' for index in range(2)]
    with cs.CueServiceOwner(max_workers=2) as owner:
        client = owner.register_generation()
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(client.deep_features,
                                dict(marker=str(markers[index]), other=str(markers[1-index]), block=cancel),
                                timeout_s=10) for index in range(2)]
            if cancel:
                deadline = time.monotonic() + 8
                while not all(path.exists() for path in markers):
                    assert time.monotonic() < deadline, 'model children did not start'
                    time.sleep(.01)
                owner.cancel_generation(client.generation)
            answers = [job.result(timeout=12) for job in jobs]
        if cancel:
            assert all(answer['status'] == 'unavailable' for answer in answers)
        else:
            assert len({answer['pid'] for answer in answers}) == 2
            assert max(answer['started'] for answer in answers) < min(answer['ended'] for answer in answers)
    assert not any(thread.is_alive() for thread in owner._threads)
    pids = [int(path.read_text(encoding='ascii')) for path in markers]
    assert all(not psutil.pid_exists(pid) for pid in pids)


@pytest.mark.parametrize('job', ['native_phrase', 'native_beat'])
def test_removed_native_jobs_are_rejected_without_starting_a_process(monkeypatch, job):
    def forbidden(*args, **kwargs):
        pytest.fail('Entfernter nativer Job darf keinen Prozess starten')

    monkeypatch.setattr(cs, 'OwnedModelProcess', forbidden)
    with cs.CueServiceOwner() as owner:
        client = owner.register_generation()
        result = client._path_job(job, {}, timeout_s=5)
    assert result['status'] == 'unavailable'
    assert not hasattr(client, 'native_phrases') and not hasattr(client, 'native_beats')


def probe_handler(payload):
    header, audio = cs.decode_audio(payload)
    if header['candidates'][0]['kind'] == 10:
        time.sleep(2)
    return cs._json(cs._diagnostics(header['candidates'], f'probe_pid:{os.getpid()}'))


def worker_request(client):
    with cs.request_deadline(time.monotonic()+10):
        return client.score(np.ones(22050, np.float32), 22050,
                            [dict(start_s=.5, kind=1, mood=1)],
                            window_start_s=0., track_duration_s=1., verified_grid=True)


@pytest.fixture
def probe_lane(monkeypatch):
    monkeypatch.setattr(cs, 'OwnedModelProcess', lambda *a, **k: OwnedModelProcess(__name__, 'probe_handler'))


def test_two_workers_recovery_reuse_idle_lane(probe_lane):
    from concurrent.futures import ProcessPoolExecutor
    with cs.CueServiceOwner() as owner:
        client = owner.register_generation()
        with ProcessPoolExecutor(2, mp_context=mp.get_context('spawn')) as pool:
            futures = [pool.submit(worker_request, client) for _ in range(2)]
            answers = [f.result(timeout=15) for f in futures]
        pid = owner.model_pid
        assert pid is not None
        assert all(a[0]['reason'] == f'probe_pid:{pid}' for a in answers)
        owner.cancel_generation(client.generation)
        recovery = owner.register_generation()
        assert worker_request(recovery)[0]['reason'] == f'probe_pid:{pid}'


def auth_socket(client, deadline=None):
    sock = socket.create_connection(client.address, timeout=1)
    sock.settimeout(.05)
    end = deadline or time.monotonic()+2
    cs._send(sock, cs._json(dict(token=client.token, generation=client.generation,
                                request=os.urandom(16).hex(), deadline=end)), end, None)
    assert cs._receive(sock, cs.MAX_HEADER, end, None) == b'READY'
    return sock


def test_interrupted_worker_write_does_not_poison_broker(probe_lane):
    with cs.CueServiceOwner() as owner:
        client = owner.register_generation()
        sock = auth_socket(client)
        sock.sendall(b'\x00\x01\x00\x00partial')
        sock.close()
        assert worker_request(client)[0]['reason'].startswith('probe_pid:')


def test_close_interrupts_partial_write(probe_lane):
    owner = cs.CueServiceOwner()
    client = owner.register_generation()
    sock = auth_socket(client)
    sock.sendall(b'\x00\x01\x00\x00partial')
    start = time.monotonic()
    owner.close()
    sock.close()
    assert time.monotonic()-start < 4
    assert not owner._thread.is_alive()
    with pytest.raises(RuntimeError):
        owner.register_generation()


def test_generation_cancel_and_unverified_do_not_start_model(probe_lane):
    with cs.CueServiceOwner() as owner:
        client = owner.register_generation()
        owner.cancel_generation(client.generation)
        assert worker_request(client)[0]['raw_score'] is None
        assert owner.model_pid is None
        answer = client.score(np.ones(10), 22050, [dict(start_s=0., kind=1, mood=1)],
                              window_start_s=0., track_duration_s=1., verified_grid=False)
        assert answer[0]['reason'] == 'unverified_grid'


def test_bad_bind_falls_back(monkeypatch):
    monkeypatch.setattr(cs.socket, 'socket', lambda: (_ for _ in ()).throw(OSError('probe')))
    with cs.CueServiceOwner() as owner:
        answer = worker_request(owner.register_generation())
        assert answer[0]['reason'].startswith('service_bind_error:')


def test_fingerprint_tracks_appearance_and_contents(tmp_path):
    config = dict(samplecnn_path=str(tmp_path/'sample'), cue_model_path=str(tmp_path/'cue'), prefer_directml=True)
    first = cs.fingerprint(config)
    (tmp_path/'sample').write_bytes(b'model1')
    second = cs.fingerprint(config)
    (tmp_path/'sample').write_bytes(b'model2')
    assert len({first, second, cs.fingerprint(config)}) == 3


def test_core_identity_is_independent_of_deep_features(monkeypatch, tmp_path):
    from hpg_core.ai_models import deep_features
    config = dict(samplecnn_path=str(tmp_path/'sample'), cue_model_path=str(tmp_path/'cue'))
    monkeypatch.setattr(deep_features, 'config_fingerprint', lambda: {'embedding': 'old'})
    before_core = cs.core_fingerprint(config)
    before_full = cs.fingerprint(config)
    monkeypatch.setattr(deep_features, 'config_fingerprint', lambda: {'embedding': 'new'})
    assert cs.core_fingerprint(config) == before_core
    assert cs.fingerprint(config) != before_full
    (tmp_path/'sample').write_bytes(b'changed-core-model')
    assert cs.core_fingerprint(config) != before_core


def test_core_identity_does_not_read_deep_feature_artifacts(monkeypatch):
    from hpg_core.ai_models import deep_features
    def forbidden():
        raise AssertionError('Zusatzmodelle gehören nicht zur Kernidentität')
    monkeypatch.setattr(deep_features, 'config_fingerprint', forbidden)
    assert len(cs.core_fingerprint()) == 64


@pytest.mark.parametrize('mutation', ['nan', 'extra', 'shape', 'kind'])
def test_strict_header(mutation):
    payload = cs.encode_audio(np.ones(20, np.float32), 22050, [dict(start_s=0., kind=1, mood=1)],
                               window_start_s=0., track_duration_s=1., verified_grid=True)
    header, audio = cs.decode_audio(payload)
    if mutation == 'nan':
        header['sample_rate'] = float('nan')
    elif mutation == 'extra':
        header['extra'] = 1
    elif mutation == 'shape':
        header['samples'] += 1
    else:
        header['candidates'][0]['kind'] = True
    with pytest.raises(ValueError):
        cs.decode_audio(cs._pack(header, audio.tobytes()))


def test_late_response_not_reused(probe_lane):
    with cs.CueServiceOwner() as owner:
        client = owner.register_generation()
        worker_request(client)
        first_pid = owner.model_pid
        with cs.request_deadline(time.monotonic()+.1):
            failed = client.score(np.ones(22050, np.float32), 22050, [dict(start_s=.5, kind=10, mood=1)],
                                  window_start_s=0., track_duration_s=1., verified_grid=True)
        assert failed[0]['raw_score'] is None
        answer = worker_request(client)
        assert owner.model_pid != first_pid
        assert answer[0]['reason'] == f'probe_pid:{owner.model_pid}'


def test_oversize_rejected_before_pcm_copy(monkeypatch):
    class Audio(np.ndarray):
        def tobytes(self, *args, **kwargs):
            pytest.fail('PCM copied before bounds check')
    audio = np.ones(30, np.float32).view(Audio)
    monkeypatch.setattr(cs, 'MAX_WIRE', 100)
    with pytest.raises(ValueError):
        cs.encode_audio(audio, 22050, [], window_start_s=0., track_duration_s=1., verified_grid=True)


def test_success_requires_measured_coverage():
    result = cs._diagnostics([{}], 'probe')[0]
    result.update(status='ok', reason=None, raw_score=-1., model_hashes=cs.MODEL_HASHES)
    with pytest.raises(ValueError):
        cs._validate_results([result])


def test_deterministic_model_unavailability_is_cacheable():
    result = cs._diagnostics([{}], 'model_hash_mismatch')[0]
    result['status'] = 'unsupported_model'
    value = dict(windows=[dict(results=[result])])
    assert not cs.transient_failure(value)
    result.update(status='model_error', reason='model_load_error: FileNotFoundError')
    assert not cs.transient_failure(value)
    result['reason'] = 'model_load_error: ModelUnavailableError'
    assert cs.transient_failure(value)


def test_real_adapter_missing_models_are_cacheable(tmp_path):
    from hpg_core.ai_models.cue_predictor import score_phrase_candidates
    results = score_phrase_candidates(
        np.zeros(44100, np.float32), 22050, [dict(start_s=1., kind=1, mood=1)],
        samplecnn_path=tmp_path/'missing-samplecnn.onnx',
        cue_model_path=tmp_path/'missing-cue.onnx', window_start_s=0.,
        track_duration_s=2., verified_grid=True,
    )
    assert results[0]['status'] == 'model_error'
    assert results[0]['raw_score'] is None
    assert results[0]['reason'] == 'model_load_error: FileNotFoundError'
    assert not cs.transient_failure(dict(windows=[dict(results=results)]))


def test_terminal_broker_prevents_new_owner(monkeypatch):
    monkeypatch.setattr(cs, '_terminal_failure', threading.Event())
    cs._terminal_failure.set()
    with cs.CueServiceOwner() as owner:
        assert worker_request(owner.register_generation())[0]['reason'] == 'service_cleanup_unconfirmed'
        assert owner._thread is None


def test_generation_accepts_more_than_max_candidates_requests(monkeypatch):
    class Lane:
        pid = None

        def __init__(self, *args, **kwargs):
            pass

        def call(self, payload, **kwargs):
            header, _ = cs.decode_audio(payload)
            return cs._json(cs._diagnostics(header['candidates'], 'limit_probe'))

        def close(self):
            pass

    monkeypatch.setattr(cs, 'OwnedModelProcess', Lane)
    monkeypatch.setattr(cs, 'MAX_GENERATION_REQUESTS', cs.MAX_CANDIDATES + 1)
    with cs.CueServiceOwner() as owner:
        client = owner.register_generation()
        generation = client.generation
        owner._seen[generation].update(f'{i:032x}' for i in range(cs.MAX_CANDIDATES))
        accepted = worker_request(client)
        assert accepted[0]['reason'] == 'limit_probe'
        rejected = worker_request(client)
        assert rejected[0]['status'] == 'unavailable'
        assert rejected[0]['reason'].startswith('service_error')


@pytest.mark.parametrize('count', [12, 24])
def test_concurrent_12_and_24_requests_all_served_without_connect_timeout(monkeypatch, count):
    """Teil A + Nachbesserung 2 Punkt 4: 12 und 24 gleichzeitige Anfragen (score, score_beats 44.1 kHz, _path_job) mit Kennung je Auftrag."""
    from concurrent.futures import ThreadPoolExecutor

    active = [0]
    peak = [0]
    lock = threading.Lock()

    class SlowLane:
        pid = None

        def __init__(self, module, *args, **kwargs):
            self.module = module

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

        def call(self, payload, **kwargs):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            try:
                time.sleep(0.08)
                if self.module == 'hpg_core.ai_models.deep_feature_worker':
                    req = cs._load(payload)
                    return cs._json({'status': 'ok', 'tag': req['tag']})
                header, _ = cs._decode_job(payload)
                idx = int(header['window_start_s'])
                if header.get('job') == 'beat':
                    return cs._json(cs._beat_failure_window(
                        header['window_start_s'], 1.0, 'missing_model', f'beat_probe_{idx}'
                    ))
                return cs._json(cs._diagnostics(header['candidates'], f'cue_probe_{idx}'))
            finally:
                with lock:
                    active[0] -= 1

        def close(self):
            pass

    monkeypatch.setattr(cs, 'OwnedModelProcess', SlowLane)
    audio_22k = np.zeros(44100, np.float32)
    audio_44k = np.zeros(44100, np.float32)
    barrier = threading.Barrier(count)

    with cs.CueServiceOwner(max_workers=2) as owner:
        client = owner.register_generation()

        def run_one(idx):
            barrier.wait(timeout=5.0)
            with cs.request_deadline(time.monotonic() + 20.0):
                kind = idx % 3
                if kind == 0:
                    res = client.score(
                        audio_22k, 22050, [dict(start_s=float(idx) + 1., kind=1, mood=1)],
                        window_start_s=float(idx), track_duration_s=float(idx + 3), verified_grid=True,
                    )
                    return ('score', idx, res[0]['reason'])
                if kind == 1:
                    res = client.score_beats(
                        audio_44k, 44100, window_start_s=float(idx), track_duration_s=float(idx + 2),
                    )
                    inner = [(item['status'], item['reason']) for item in res['results']]
                    return ('beats', idx, (res['status'], inner))
                res = client._path_job('deep_features', {'tag': f'path_probe_{idx}'}, timeout_s=10.0)
                return ('path', idx, res)

        with ThreadPoolExecutor(max_workers=count) as pool:
            outcomes = list(pool.map(run_one, range(count)))

    assert peak[0] <= 2
    assert len(outcomes) == count
    for kind, idx, val in outcomes:
        if kind == 'score':
            assert val == f'cue_probe_{idx}', outcomes
        elif kind == 'beats':
            status, inner = val
            assert status == 'evaluated', outcomes
            assert inner == [('missing_model', f'beat_probe_{idx}'), ('missing_model', f'beat_probe_{idx}')], outcomes
        else:
            assert val == {'status': 'ok', 'tag': f'path_probe_{idx}'}, outcomes


def test_dead_client_in_queue_and_owner_close_never_hang(monkeypatch):
    """Teil A: Toter Client in Warteschlange blockiert nicht; Owner-Close entsperrt Wartende sofort."""
    import socket
    from concurrent.futures import ThreadPoolExecutor

    release = threading.Event()
    entered = threading.Event()

    class BlockingLane:
        pid = None

        def __init__(self, *args, **kwargs):
            pass

        def call(self, payload, *, cancel_event=None, **kwargs):
            entered.set()
            end = time.monotonic() + 5.0
            while not release.is_set() and time.monotonic() < end:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError('cancelled')
                release.wait(timeout=0.02)
            header, _ = cs.decode_audio(payload)
            return cs._json(cs._diagnostics(header['candidates'], 'alive_ok'))

        def close(self):
            release.set()

    monkeypatch.setattr(cs, 'OwnedModelProcess', BlockingLane)
    audio = np.zeros(44100, np.float32)

    with cs.CueServiceOwner(max_workers=1) as owner:
        client = owner.register_generation()

        with ThreadPoolExecutor(max_workers=4) as pool:
            first = pool.submit(
                lambda: client.score(
                    audio, 22050, [dict(start_s=1., kind=1, mood=1)],
                    window_start_s=0., track_duration_s=2., verified_grid=True,
                )
            )
            assert entered.wait(timeout=5.0)

            # Toter Client verbindet und trennt sofort in der Warteschlange
            dead = socket.socket()
            dead.connect(client.address)
            dead.close()

            # Nachfolger warten in der Queue
            after = [
                pool.submit(
                    lambda: client.score(
                        audio, 22050, [dict(start_s=1., kind=1, mood=1)],
                        window_start_s=0., track_duration_s=2., verified_grid=True,
                    )
                )
                for _ in range(3)
            ]
            release.set()
            assert first.result(timeout=5.0)[0]['reason'] == 'alive_ok'
            for fut in after:
                assert fut.result(timeout=5.0)[0]['reason'] == 'alive_ok'

    # Owner-Close waehrend wartendem Client: sofortiges Ende (< 2 s)
    entered.clear()
    release.clear()
    owner2 = cs.CueServiceOwner(max_workers=1)
    client2 = owner2.register_generation()
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(
            lambda: client2.score(
                audio, 22050, [dict(start_s=1., kind=1, mood=1)],
                window_start_s=0., track_duration_s=2., verified_grid=True,
            )
        )
        assert entered.wait(timeout=5.0)
        f2 = pool.submit(
            lambda: client2.score(
                audio, 22050, [dict(start_s=1., kind=1, mood=1)],
                window_start_s=0., track_duration_s=2., verified_grid=True,
            )
        )
        time.sleep(0.05)
        t0 = time.monotonic()
        owner2.close()
        res2 = f2.result(timeout=3.0)
        assert (time.monotonic() - t0) < 2.5
        assert res2[0]['status'] == 'unavailable'
        f1.result(timeout=3.0)



def test_close_drains_socket_enqueued_between_stop_and_acceptor_join():
    """Nachbesserung Punkt 1 + 3: Socket, den der Acceptor waehrend close() einreiht, wird im Acceptor-finally geschlossen."""
    with cs.CueServiceOwner(max_workers=1) as owner:
        client = owner.register_generation()
        orig_put = owner._queue.put
        entered_put = threading.Event()
        release_put = threading.Event()

        def delayed_put(item, *args, **kwargs):
            entered_put.set()
            release_put.wait(timeout=2.0)
            return orig_put(item, *args, **kwargs)

        owner._queue.put = delayed_put

        raw_client = socket.create_connection(client.address, timeout=2.0)
        try:
            assert entered_put.wait(timeout=2.0), "Acceptor hat delayed_put nicht erreicht"
            closer = threading.Thread(target=owner.close)
            closer.start()
            # Warte bis close() _stop gesetzt hat, dann erst in _queue.put einreihen
            deadline = time.monotonic() + 2.0
            while not owner._stop.is_set() and time.monotonic() < deadline:
                time.sleep(0.005)
            release_put.set()
            closer.join(timeout=3.0)
            assert not closer.is_alive()
            raw_client.settimeout(0.5)
            try:
                data = raw_client.recv(16)
                assert data == b"", f"Erwartet EOF nach close(), erhalten: {data!r}"
            except ConnectionResetError:
                pass
            assert owner._queue.empty()
        finally:
            release_put.set()
            raw_client.close()



def test_acceptor_survives_transient_oserror_and_fails_visibly_on_persistent_error(monkeypatch):
    """Nachbesserung 2 Punkt 2: Einmaliger accept-OSError laesst Owner weiterlaufen; 20 in Folge schliessen ihn sichtbar."""
    class FastLane:
        pid = None
        def __init__(self, *args, **kwargs):
            pass
        def call(self, payload, **kwargs):
            header, _ = cs._decode_job(payload)
            return cs._json(cs._diagnostics(header['candidates'], 'accept_ok'))
        def close(self):
            pass

    monkeypatch.setattr(cs, 'OwnedModelProcess', FastLane)
    audio = np.zeros(44100, np.float32)

    # (a) Einmaliger voruebergehender ConnectionAbortedError
    with cs.CueServiceOwner(max_workers=1) as owner:
        client = owner.register_generation()
        real_listener = owner._listener
        failed_once = [False]
        fail_done = threading.Event()

        class _FlakyListener:
            def accept(self):
                if not failed_once[0]:
                    failed_once[0] = True
                    fail_done.set()
                    raise ConnectionAbortedError("transient")
                return real_listener.accept()
            def __getattr__(self, name):
                return getattr(real_listener, name)

        owner._listener = _FlakyListener()
        assert fail_done.wait(timeout=2.0)
        with cs.request_deadline(time.monotonic() + 5.0):
            res = client.score(
                audio, 22050, [dict(start_s=1., kind=1, mood=1)],
                window_start_s=0., track_duration_s=2., verified_grid=True,
            )
        assert res[0]['reason'] == 'accept_ok'
        assert owner._acceptor.is_alive()

    # (b) Dauerhafter accept-Fehler macht Owner sichtbar unbrauchbar
    with cs.CueServiceOwner(max_workers=1) as owner:
        client = owner.register_generation()
        real_listener = owner._listener

        class _AlwaysFailListener:
            def accept(self):
                raise OSError("persistent accept failure")
            def __getattr__(self, name):
                return getattr(real_listener, name)

        owner._listener = _AlwaysFailListener()
        owner._acceptor.join(timeout=3.0)
        assert not owner._acceptor.is_alive(), "Acceptor muss nach dauerhaftem Fehler enden"
        assert owner._error and owner._error.startswith('service_accept_error:')
        assert owner._stop.is_set()
        assert real_listener.fileno() == -1
        # Der nächste Analysepool startet trotzdem und bekommt den Fehler sofort genannt.
        later = owner.register_generation()
        assert later.address is None and later.error == owner._error


def test_terminal_model_error_unblocks_waiting_clients_before_deadline(monkeypatch):
    """Nachbesserung 2 Punkt 3: ModelProcessCleanupError schliesst Listener und wartende Sockets sofort."""
    from concurrent.futures import ThreadPoolExecutor

    entered = threading.Event()
    trigger_crash = threading.Event()

    class CrashingLane:
        pid = None
        def __init__(self, *args, **kwargs):
            pass
        def call(self, payload, **kwargs):
            entered.set()
            trigger_crash.wait(timeout=3.0)
            raise cs.ModelProcessCleanupError("simulated cleanup failure")
        def close(self):
            pass

    monkeypatch.setattr(cs, 'OwnedModelProcess', CrashingLane)
    audio = np.zeros(44100, np.float32)

    try:
        with cs.CueServiceOwner(max_workers=1) as owner:
            client = owner.register_generation()
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(
                    lambda: client.score(
                        audio, 22050, [dict(start_s=1., kind=1, mood=1)],
                        window_start_s=0., track_duration_s=2., verified_grid=True,
                    )
                )
                assert entered.wait(timeout=2.0)

                # Zweiter Client wartet in der Queue mit langer Frist (10 s)
                started = time.monotonic()
                def waiting_request():
                    with cs.request_deadline(time.monotonic() + 10.0):
                        return client.score(
                            audio, 22050, [dict(start_s=1., kind=1, mood=1)],
                            window_start_s=0., track_duration_s=2., verified_grid=True,
                        )
                f2 = pool.submit(waiting_request)
                # Kurz warten bis Client 2 in der Queue liegt
                deadline = time.monotonic() + 2.0
                while owner._queue.empty() and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert not owner._queue.empty(), "Client 2 nicht in Queue angekommen"

                trigger_crash.set()
                res2 = f2.result(timeout=2.0)
                elapsed = time.monotonic() - started
                f1.result(timeout=2.0)

            assert elapsed < 2.0, f"Wartender Client hing bis zur Frist: {elapsed:.2f}s"
            assert res2[0]['reason'].startswith('service_error:')
            assert owner._queue.empty()
    finally:
        cs._terminal_failure.clear()
