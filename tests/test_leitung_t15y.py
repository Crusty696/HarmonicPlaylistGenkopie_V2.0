"""Browser-Sitzung, echte Seitenskripte und parallele CSV-Schreiber."""
import http.client
import json
import multiprocessing
import re
import shutil
import subprocess
import threading
from contextlib import contextmanager
from http.server import ThreadingHTTPServer

import pytest

from hpg_core.hearing_ratings import save_rating
from tests.test_hearing_ratings import make_session
from tools import hoertest_server as hs


def _start(monkeypatch, root):
    handlers = []

    class Capture:
        def __init__(self, address, handler):
            handlers.append(handler)

        def serve_forever(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr(hs, "ThreadingHTTPServer", Capture)
    monkeypatch.setattr(hs, "lade_track_infos", lambda *_: {})
    status = hs.main(["--dir", str(root)])
    return status, handlers


@contextmanager
def _browser(monkeypatch, root):
    status, handlers = _start(monkeypatch, root)
    assert status == 0
    with ThreadingHTTPServer(("127.0.0.1", 0), handlers[0]) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()

        def request(path, token=None, data=None):
            conn = http.client.HTTPConnection(*server.server_address, timeout=10)
            try:
                headers = {"Content-Type": "application/json"}
                if token is not None:
                    headers["X-HPG-Session"] = token
                conn.request("POST" if data else "GET", path,
                             json.dumps(data) if data else None, headers)
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()

        try:
            yield request
        finally:
            server.shutdown()
            thread.join(5)


def _token(request):
    status, page = request("/")
    assert status == 200
    match = re.search(rb"const sitzung = '([a-f0-9]+)'", page)
    assert match and b"X-HPG-Session" in page
    return match[1].decode()


@pytest.mark.parametrize("mode,route,payload", [
    ("einzel", "/note", dict(pair_id="p_k1", note=5)),
    ("kandidaten", "/bester", dict(pair_id="p", clip_id="p_k1")),
    ("dreinoten", "/note", dict(pair_id="p", clip_id="p_k2", dimension="technik_note", note=4)),
    ("dramaturgie", "/transition-note", dict(transition_id="v01__t001", dimension="gesamt_note", note=4)),
    ("dramaturgie", "/dramaturgie-note", dict(variant_id="v01", dimension="kohaerenz", note=3)),
])
def test_session_restart(tmp_path, monkeypatch, mode, route, payload):
    first, second = tmp_path / "a", tmp_path / "b"
    for root in (first, second):
        make_session(root, mode)
    with _browser(monkeypatch, first) as request:
        old = _token(request)
    with _browser(monkeypatch, second) as request:
        new = _token(request)
        assert old != new
        before = {p: p.read_bytes() for p in second.glob("*.csv")}
        for token in (old, None):
            assert request(route, token, payload)[0] == 409
        assert all(p.read_bytes() == raw for p, raw in before.items())
        data, audio = (("/daten-dramaturgie", "/clips/v01/v01__t001.wav")
                       if mode == "dramaturgie" else ("/daten", "/clips/p_k1.wav"))
        for path in (data, audio):
            assert request(path + "?session=" + old)[0] == 409
            assert request(path + "?session=" + new)[0] == 200
        assert request(route, new, payload)[0] == 200
        assert any(p.read_bytes() != raw for p, raw in before.items())


@pytest.mark.parametrize("route,payload", [
    ("/note", dict(pair_id="p_k1", note=5)),
    ("/transition-note", dict(transition_id="v01__t001", dimension="gesamt_note", note=4)),
    ("/dramaturgie-note", dict(variant_id="v01", dimension="kohaerenz", note=3)),
])
def test_remapped_session(tmp_path, monkeypatch, route, payload):
    folder = tmp_path / "satz"
    single = route == "/note"
    make_session(folder, "einzel" if single else "dramaturgie")
    with _browser(monkeypatch, folder) as request:
        token = _token(request)
        url = ("/daten" if single else "/daten-dramaturgie") + "?session=" + token
        assert request(url)[0] == 200
        assert request(route, token, dict(payload, note=2))[0] == 200
        assert request(route, token, dict(payload, note=1))[0] == 200
        if single:
            path = folder / "bewertung.csv"
            a, b = hs.lies_csv(path)
            a["clip"], b["clip"] = b["clip"], a["clip"]
            hs.schreibe_csv(path, hs.BEWERTUNG_SPALTEN, [a, b])
        else:
            path = folder / hs.DRAMATURGIE_MANIFEST_NAME
            manifest = json.loads(path.read_text(encoding="utf-8"))
            a, b = [v["transitions"][0] for v in manifest["variants"][:2]]
            a["clip"], b["clip"] = b["clip"], a["clip"]
            path.write_text(json.dumps(manifest), encoding="utf-8")
            hs.validiere_dramaturgie_satz(folder)
        before = {p: p.read_bytes() for p in folder.glob("*.csv")}
        assert request(route, token, payload)[0] == 409
        assert all(p.read_bytes() == raw for p, raw in before.items())
        assert request(url)[0] == 409
    with _browser(monkeypatch, folder) as request:
        assert request(route, _token(request), payload)[0] == 200


@pytest.mark.parametrize("mode", ["einzel", "kandidaten", "dreinoten"])
def test_optional_order(tmp_path, monkeypatch, mode):
    folder = tmp_path / "satz"
    make_session(folder, mode)
    (folder / "reihenfolge.json").rename(folder / "old.json")
    with _browser(monkeypatch, folder) as request:
        token = _token(request)
        status, data = request("/daten?session=" + token)
        assert status == 200
        payload = dict(pair_id="p_k1", note=5)
        if mode != "einzel":
            assert [c["clip_id"] for c in json.loads(data)[0]["clips"]] == ["p_k1", "p_k2"]
            payload.update(pair_id="p", clip_id="p_k1")
            if mode == "dreinoten":
                payload["dimension"] = "technik_note"
        assert request("/note", token, payload)[0] == 200
        if mode != "einzel":
            (folder / "old.json").rename(folder / "reihenfolge.json")
            assert request("/note", token, payload)[0] == 409


@pytest.mark.parametrize("defect", ["swapped", "duplicate", "swapped_no_order", "list", "short", "source"])
def test_invalid_set_never_opens(tmp_path, monkeypatch, defect):
    folder = tmp_path / "satz"
    make_session(folder, "kandidaten")
    order = folder / "reihenfolge.json"
    if defect in ("swapped", "duplicate", "swapped_no_order"):
        if defect == "swapped_no_order":
            order.rename(folder / "other.json")
        path = folder / "merkmale.csv"
        rows = hs.lies_csv(path)
        rows[0]["clip"], rows[1]["clip"] = rows[1]["clip"], rows[0]["clip"]
        if defect == "duplicate":
            rows[1] = rows[0]
        hs.schreibe_csv(path, rows[0], rows)
    elif defect == "source":
        (folder / "hearing_source_manifest.json").write_text("{}")
    else:
        order.write_text("[]" if defect == "list" else '{"p":{"clips":["p_k1"]}}')
    assert _start(monkeypatch, folder) == (2, [])


def test_changed_mapping_not_served(tmp_path, monkeypatch):
    folder = tmp_path / "satz"
    make_session(folder, "dreinoten")
    with _browser(monkeypatch, folder) as request:
        token = _token(request)
        url = "/daten?session=" + token
        status, data = request(url)
        assert status == 200 and json.loads(data)[0]["clips"][0]["clip_id"] == "p_k2"
        path = folder / "merkmale.csv"
        rows = hs.lies_csv(path)
        rows[0]["clip"] = rows[1]["clip"]
        hs.schreibe_csv(path, rows[0], rows)
        assert request(url)[0] >= 400


@pytest.mark.parametrize("file", ["merkmale.csv", "reihenfolge.json", "bewertung.csv"])
def test_mapping_change_blocks_pending_rating(tmp_path, monkeypatch, file):
    folder = tmp_path / "satz"
    make_session(folder, "kandidaten")
    with _browser(monkeypatch, folder) as request:
        token = _token(request)
        assert request("/daten?session=" + token)[0] == 200
        if file == "reihenfolge.json":
            (folder / file).write_text('{"p":{"clips":["p_k1","p_k2"]}}')
        else:
            rows = hs.lies_csv(folder / file)
            if file == "merkmale.csv":
                rows[0]["clip"], rows[1]["clip"] = rows[1]["clip"], rows[0]["clip"]
            else:
                rows[1]["pair_id"] = "other"
            hs.schreibe_csv(folder / file, rows[0], rows)
        before = (folder / "bewertung.csv").read_bytes()
        assert request("/note", token, dict(pair_id="p", clip_id="p_k1", note=5))[0] == 409
        assert (folder / "bewertung.csv").read_bytes() == before


def test_bound_server_rejects_unbound_old_page(tmp_path, monkeypatch):
    root = tmp_path / "new"
    make_session(root, "einzel")
    with _browser(monkeypatch, root) as request:
        before = (root / "bewertung.csv").read_bytes()
        old = dict(pair_id="p_k1", clip_id="p_k1_k1", dimension="note", note=3)
        assert request("/note", data=old)[0] == 409
        assert (root / "bewertung.csv").read_bytes() == before


def test_failed_write_releases_process_lock(tmp_path, monkeypatch):
    root = tmp_path / "satz"
    make_session(root, "einzel")
    with monkeypatch.context() as patch:
        def fail(*_):
            raise PermissionError("belegt")
        patch.setattr(hs, "schreibe_csv", fail)
        with pytest.raises(PermissionError):
            save_rating(root, "/note", dict(pair_id="p_k1", note=3))
    assert save_rating(root, "/note", dict(pair_id="p_k2", note=4)) == {"ok": True}
    assert [r["bewertung"] for r in hs.lies_csv(root / "bewertung.csv")] == ["", "4"]


def _paused_save(folder, entered, resume):
    write = hs.schreibe_csv

    def pause(*args):
        entered.set()
        assert resume.wait(20)
        write(*args)

    hs.schreibe_csv = pause
    save_rating(folder, "/note", dict(pair_id="p_k1", note=4))


def test_process_transaction(tmp_path):
    folder = tmp_path / "satz"
    make_session(folder, "einzel")
    inventory = set(folder.iterdir())
    ctx = multiprocessing.get_context("spawn")
    entered, resume = ctx.Event(), ctx.Event()
    process = ctx.Process(target=_paused_save, args=(folder, entered, resume))
    process.start()
    try:
        assert entered.wait(30)
        timer = threading.Timer(0.12, resume.set)
        timer.start()
        try:
            save_rating(folder, "/note", dict(pair_id="p_k2", note=5))
        finally:
            timer.join()
    finally:
        resume.set()
        process.join(30)
    assert process.exitcode == 0
    assert [r["bewertung"] for r in hs.lies_csv(folder / "bewertung.csv")] == ["4", "5"]
    assert set(folder.iterdir()) == inventory


def test_http_busy_retry_after_native_writer(tmp_path, monkeypatch):
    folder = tmp_path / "satz"
    make_session(folder, "einzel")
    ctx = multiprocessing.get_context("spawn")
    entered, resume = ctx.Event(), ctx.Event()
    process = ctx.Process(target=_paused_save, args=(folder, entered, resume))
    with _browser(monkeypatch, folder) as request:
        token = _token(request)
        payload = dict(pair_id="p_k2", note=5)
        before = (folder / "bewertung.csv").read_bytes()
        process.start()
        try:
            assert entered.wait(30)
            assert request("/note", token, payload)[0] == 503
            assert (folder / "bewertung.csv").read_bytes() == before
        finally:
            resume.set()
            process.join(30)
        assert process.exitcode == 0
        assert request("/note", token, payload)[0] == 200
        assert [r["bewertung"] for r in hs.lies_csv(folder / "bewertung.csv")] == ["4", "5"]


@pytest.mark.parametrize("mode,call", [
    ("einzel", "setze('p_k1', n)"),
    ("kandidaten", "setzeNote('p','p_k1',n)"),
    ("dramaturgie", "sequenzNote('kohaerenz',n)"),
    ("dramaturgie", "transitionNote('v01__t001','gesamt_note',n)"),
])
def test_page_queue(tmp_path, monkeypatch, mode, call):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node fehlt")
    root = tmp_path / "satz"
    make_session(root, mode)
    with _browser(monkeypatch, root) as request:
        page = request("/")[1].decode()
    script = re.search(r"<script>(.*)</script>", page, re.S)[1]
    js = r"""
const vm = require('vm'), input = JSON.parse(require('fs').readFileSync(0,'utf8'));
const pending=[], footer={textContent:''}, sent=[];
const ctx=vm.createContext({
  document:{addEventListener(){},getElementById(){return footer;}},
  alert(s){footer.textContent=s;},window:{addEventListener(){}},
  fetch(url, opts){
    if (!opts || opts.method !== 'POST') return new Promise(()=>{});
    sent.push([JSON.parse(opts.body).note,opts.headers['X-HPG-Session']]);
    return new Promise((resolve,reject)=>pending.push({resolve,reject}));
  }
});
vm.runInContext(input.script,ctx);
vm.runInContext("if(typeof varianten!=='undefined') varianten=[{ratings:{},transitions:[{transition_id:'v01__t001'}]}];",ctx);
const tick=()=>new Promise(r=>setImmediate(r));
(async()=>{
  for(const n of [2,5]) vm.runInContext('('+input.call.replace(/\bn\b/,String(n))+').catch(()=>{})',ctx);
  await tick();
  const first=pending.length;
  pending.shift().reject(Error('offline'));
  await tick();
  const failure=footer.textContent;
  pending.shift().resolve({ok:false,status:500,text:async()=> 'error'});
  await tick();
  console.log(JSON.stringify({first,failure,sent}));
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    run = subprocess.run([node, "-e", js], input=json.dumps(dict(script=script, call=call)),
                         capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result["first"] == 1
    assert "Speicherstand unklar" in result["failure"]
    assert [item[0] for item in result["sent"]] == [2, 5]
    assert all(item[1] and item[1] in page for item in result["sent"])
