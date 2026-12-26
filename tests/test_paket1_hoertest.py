"""Regressionen GUI-10, GUI-26 und GUI-27: verspaetete Antworten und Threadenden."""

import http.client
import io
import json
import os
import re
import shutil
import subprocess
import threading
import wave
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from PyQt6.QtCore import QThread, pyqtSignal


# ---------------------------------------------------------------------------
# GUI-10: ausgeliefertes JavaScript der Kandidatenseite, ausgefuehrt mit node
# ---------------------------------------------------------------------------

# Kleines DOM: nur was die ausgelieferte Seite benutzt. Unbekannte Selektoren
# brechen den Lauf ab, statt still nichts zu finden.
NODE_HARNESS = r"""
const vm = require('vm');
const eingabe = JSON.parse(require('fs').readFileSync(0, 'utf8'));

function teil(text) {
  const m = /^([a-z]*)((?:\.[a-z-]+)*)(?::not\(\.([a-z-]+)\))?$/.exec(text);
  if (!m) throw new Error('Selektor nicht nachgebildet: ' + text);
  const klassen = m[2].split('.').filter(Boolean);
  return el => (!m[1] || el.tag === m[1]) && klassen.every(k => el.classList.contains(k))
    && !(m[3] && el.classList.contains(m[3]));
}

class Element {
  constructor(tag) {
    this.tag = tag; this.children = []; this.parent = null; this.text = '';
    this.className = ''; this.id = ''; this.dataset = {}; this.style = {}; this.disabled = false;
    const el = this;
    this.classList = {
      liste: () => el.className.split(' ').filter(Boolean),
      contains(k) { return this.liste().includes(k); },
      add(k) { if (!this.contains(k)) el.className = [...this.liste(), k].join(' '); },
      remove(k) { el.className = this.liste().filter(x => x !== k).join(' '); },
      toggle(k, an) { an ? this.add(k) : this.remove(k); },
    };
  }
  set textContent(t) { this.children = []; this.text = String(t); }
  get textContent() { return this.text + this.children.map(c => c.textContent).join(''); }
  get lastElementChild() { return this.children[this.children.length - 1]; }
  appendChild(c) { c.parent = this; this.children.push(c); return c; }
  addEventListener() {}
  scrollIntoView() {}
  set innerHTML(html) {
    this.children = []; this.text = '';
    let offen = this;
    for (const m of html.matchAll(/<(\/?)([a-z0-9]+)([^>]*)>|([^<]+)/g)) {
      if (m[4]) { const t = new Element('#text'); t.text = m[4]; offen.appendChild(t); }
      else if (m[1]) offen = offen.parent;
      else {
        const neu = new Element(m[2]);
        neu.className = (/class="([^"]*)"/.exec(m[3]) || [])[1] || '';
        neu.id = (/id="([^"]*)"/.exec(m[3]) || [])[1] || '';
        offen.appendChild(neu);
        if (m[2] !== 'br') offen = neu;
      }
    }
  }
  alle() { return this.children.flatMap(c => [c, ...c.alle()]); }
  querySelectorAll(selektor) {
    const kette = selektor.split(' ').map(teil);
    return this.alle().filter(el => {
      if (!kette[kette.length - 1](el)) return false;
      let ahne = el.parent;
      for (let i = kette.length - 2; i >= 0; i--) {
        while (ahne && !kette[i](ahne)) ahne = ahne.parent;
        if (!ahne) return false;
        ahne = ahne.parent;
      }
      return true;
    });
  }
  querySelector(selektor) { return this.querySelectorAll(selektor)[0] || null; }
}

const wurzel = new Element('body');
for (const id of ['kopf', 'liste', 'fuss']) {
  const el = new Element('div'); el.id = id; wurzel.appendChild(el);
}
const offen = [];     // abgeschickte, noch nicht beantwortete Anfragen
const gesendet = [];  // alle Nutzlasten in Sendereihenfolge
const kontext = vm.createContext({
  URLSearchParams, console, location: {search: ''},
  history: {replaceState() {}}, window: {scrollTo() {}},
  document: {
    getElementById: id => wurzel.alle().find(el => el.id === id) || null,
    querySelectorAll: s => wurzel.querySelectorAll(s),
    createElement: tag => new Element(tag),
    addEventListener() {},
  },
  fetch: (pfad, optionen) => {
    if (pfad === '/daten') return Promise.resolve({json: async () => eingabe.daten});
    const koerper = JSON.parse(optionen.body);
    gesendet.push(koerper);
    return new Promise((resolve, reject) => offen.push({pfad, koerper, resolve, reject}));
  },
});

const ruhe = async () => { for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r)); };
const karte = i => wurzel.querySelectorAll('.clip')[i];
const knopf = (el, text) => el.querySelectorAll('button').find(b => b.textContent === String(text));
const klick = el => el.onclick();
const antworte = async (i = 0, status = 200) => {
  const [anfrage] = offen.splice(i, 1);
  anfrage.resolve({ok: status === 200, status});
  await ruhe();
};
const paarwechsel = id => klick(wurzel.alle().find(el => el.id === id));
const modell = () => JSON.parse(vm.runInContext('JSON.stringify(paare)', kontext));
const karten = () => wurzel.alle().find(el => el.id === 'liste').children.map(el => ({
  klasse: el.className,
  knoepfe: (el.tag === 'button' ? [el] : el.querySelectorAll('button'))
    .map(b => [b.textContent, b.className, b.disabled]),
}));
const aktiveNoten = i => karte(i).querySelectorAll('button:not(.wahl)')
  .filter(b => b.classList.contains('aktiv')).map(b => b.textContent);
const fuss = () => wurzel.alle().find(el => el.id === 'fuss').textContent;

(async () => {
  vm.runInContext(eingabe.skript, kontext);
  await ruhe();
  const lauf = new Function('h', 'return (async () => {' + eingabe.ablauf + '})()');
  const ergebnis = await lauf({offen, gesendet, karte, knopf, klick, antworte, paarwechsel,
                               modell, karten, aktiveNoten, fuss, ruhe, wurzel});
  process.stdout.write(JSON.stringify(ergebnis));
})().catch(fehler => { console.error(fehler); process.exit(1); });
"""


def _node():
    pfad = shutil.which("node") or os.path.join(
        os.environ.get("ProgramFiles", "C:/Program Files"), "nodejs", "node.exe")
    if not Path(pfad).is_file():
        pytest.skip("node nicht installiert")
    return pfad


@pytest.fixture
def kandidatenseite(tmp_path):
    """Fuehrt einen Ablauf im JavaScript aus, das der echte Server ausliefert."""
    from tools import hoertest_server as hs

    node = _node()
    # Paar A hat zwei, Paar B drei Clips; B traegt bereits eine Wahl.
    zeilen = [("A", "a1", "4", ""), ("A", "a2", "3", ""),
              ("B", "b1", "2", ""), ("B", "b2", "5", "1"), ("B", "b3", "", "")]
    hs.schreibe_csv(tmp_path / "bewertung.csv", ("pair_id", "clip_id", "note", "gewaehlt", "zeit"), [
        {"pair_id": p, "clip_id": c, "note": n, "gewaehlt": g, "zeit": ""} for p, c, n, g in zeilen])
    hs.schreibe_csv(tmp_path / "merkmale.csv", ("pair_id", "clip_id", "clip", "track_a", "track_b"), [
        {"pair_id": p, "clip_id": c, "clip": f"clips/{c}.wav", "track_a": "x.wav", "track_b": "y.wav"}
        for p, c, _n, _g in zeilen])
    handler = type("Paket1Handler", (hs.HoertestHandler,), {
        "ordner": tmp_path, "track_infos": {}, "reihenfolge": {}})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def hole(pfad):
        verbindung = http.client.HTTPConnection(*server.server_address, timeout=10)
        try:
            verbindung.request("GET", pfad)
            antwort = verbindung.getresponse()
            assert antwort.status == 200
            return antwort.read().decode("utf-8")
        finally:
            verbindung.close()

    try:
        skript = re.search(r"<script>(.*)</script>", hole("/"), re.S).group(1)
        daten = json.loads(hole("/daten"))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert [len(p["clips"]) for p in daten] == [2, 3]

    def ausfuehren(ablauf):
        lauf = subprocess.run(
            [node, "-e", NODE_HARNESS], text=True, encoding="utf-8", capture_output=True, timeout=60,
            input=json.dumps({"skript": skript, "daten": daten, "ablauf": ablauf}))
        assert lauf.returncode == 0, lauf.stderr
        return json.loads(lauf.stdout)

    return ausfuehren


@pytest.mark.parametrize("aktion,feld,erwartet", [
    ("h.klick(h.knopf(h.karte(0), 5))", "note", ["5", "3"]),
    ("h.klick(h.knopf(h.karte(1), 'bester'))", "gewaehlt", ["", "1"]),
    ("h.klick(h.knopf(h.wurzel, 'kein bester'))", "gewaehlt", ["0", "0"]),
], ids=["note", "bester", "kein-bester"])
def test_gui10_antwort_nach_paarwechsel_trifft_nur_urspruengliches_paar(
        kandidatenseite, aktion, feld, erwartet):
    ergebnis = kandidatenseite(f"""
      {aktion};
      await h.ruhe();
      h.paarwechsel('weiter');
      const vorher = {{karten: h.karten(), paar: h.modell()[1]}};
      await h.antworte();
      const nachher = {{karten: h.karten(), paar: h.modell()[1]}};
      const a = h.modell()[0], fuss = h.fuss();
      h.paarwechsel('zurueck');
      return {{vorher, nachher, a, fuss, gesendet: h.gesendet, noten: h.aktiveNoten(0),
              keinBester: h.knopf(h.wurzel, 'kein bester').className}};
    """)
    assert [g["pair_id"] for g in ergebnis["gesendet"]] == ["A"]
    assert [clip[feld] for clip in ergebnis["a"]["clips"]] == erwartet
    # Sichtbares Paar B mit drei Clips bleibt in Modell und Anzeige unberuehrt.
    assert len(ergebnis["vorher"]["karten"]) == 4
    assert ergebnis["nachher"] == ergebnis["vorher"]
    assert ergebnis["fuss"].startswith("Paar B:")
    # Zurueck bei A steht das gespeicherte Ergebnis.
    assert ergebnis["noten"] == (["5"] if feld == "note" else ["4"])
    assert ("aktiv" in ergebnis["keinBester"]) is (erwartet == ["0", "0"])


def test_gui10_antwort_fuer_sichtbares_paar_aktualisiert_karte(kandidatenseite):
    ergebnis = kandidatenseite("""
      h.klick(h.knopf(h.karte(0), 5));
      await h.ruhe();
      h.paarwechsel('weiter');
      h.paarwechsel('zurueck');
      await h.antworte();
      h.klick(h.knopf(h.karte(0), 'bester'));
      await h.ruhe();
      await h.antworte();
      return {noten: h.aktiveNoten(0), klassen: h.karten().map(k => k.klasse), a: h.modell()[0]};
    """)
    assert ergebnis["noten"] == ["5"]
    assert "bester" in ergebnis["klassen"][0].split()
    assert "bester" not in ergebnis["klassen"][1].split()
    assert [clip["gewaehlt"] for clip in ergebnis["a"]["clips"]] == ["1", ""]


def test_gui10_ueberholende_antworten_lassen_letzte_note_stehen(kandidatenseite):
    # Netz und Serverthreads duerfen gleichzeitig offene Anfragen vertauschen:
    # immer die juengste zuerst abschliessen.
    ergebnis = kandidatenseite("""
      h.klick(h.knopf(h.karte(0), 2));
      h.klick(h.knopf(h.karte(0), 5));
      await h.ruhe();
      const abgeschlossen = [];
      while (h.offen.length) {
        const letzte = h.offen.length - 1;
        abgeschlossen.push(h.offen[letzte].koerper.note);
        await h.antworte(letzte);
      }
      return {abgeschlossen, noten: h.aktiveNoten(0), note: h.modell()[0].clips[0].note};
    """)
    assert ergebnis["note"] == "5"
    assert ergebnis["noten"] == ["5"]
    # Auch die CSV endet mit der zuletzt gegebenen Note.
    assert ergebnis["abgeschlossen"] == [2, 5]


def test_gui10_fehlgeschlagene_anfrage_blockiert_folgende_note_nicht(kandidatenseite):
    ergebnis = kandidatenseite("""
      const erste = h.klick(h.knopf(h.karte(0), 2)).catch(() => 'abgebrochen');
      h.klick(h.knopf(h.karte(0), 5));
      h.klick(h.knopf(h.karte(0), 3));
      await h.ruhe();
      h.offen.shift().reject(new Error('Verbindung weg'));
      await h.ruhe();
      await h.antworte();
      await h.antworte(0, 500);
      return {erste: await erste, noten: h.aktiveNoten(0), note: h.modell()[0].clips[0].note,
              fuss: h.fuss()};
    """)
    assert ergebnis["erste"] == "abgebrochen"
    # Die letzte erfolgreich gespeicherte Note bleibt sichtbar.
    assert ergebnis["note"] == "5" and ergebnis["noten"] == ["5"]
    assert ergebnis["fuss"] == "Speichern fehlgeschlagen: 500"


# ---------------------------------------------------------------------------
# GUI-26 und GUI-27: echte QThreads mit Event-Schranken statt Hash und DSP
# ---------------------------------------------------------------------------

WARTEN = 10  # Sekunden; nur Obergrenze, damit ein Fehler nicht haengt.


class RenderThread(QThread):
    audio_ready = pyqtSignal(bytes)
    audio_error = pyqtSignal(str)
    instanzen = []

    def __init__(self, spec, sources=(), parent=None):
        super().__init__(parent)
        self.spec = spec
        self.laeuft = threading.Event()
        self.freigabe = threading.Event()
        self.abgebrochen = threading.Event()
        self.instanzen.append(self)

    def request_cancel(self):
        self.abgebrochen.set()

    def run(self):
        self.laeuft.set()
        self.freigabe.wait(WARTEN)


class Pruefung:
    """Schranke in der echten Quellenpruefung (HearingSourceCheckWorker)."""

    def __init__(self):
        self.laeuft = threading.Event()
        self.freigabe = threading.Event()
        self.fehler = None

    def __call__(self, _sources):
        self.laeuft.set()
        self.freigabe.wait(WARTEN)
        if self.fehler:
            raise ValueError(self.fehler)


def _wav():
    daten = io.BytesIO()
    with wave.open(daten, "wb") as ausgabe:
        ausgabe.setnchannels(1)
        ausgabe.setsampwidth(2)
        ausgabe.setframerate(8000)
        ausgabe.writeframes(b"\0\0" * 800)
    return daten.getvalue()


@pytest.fixture
def sequenz(qtbot, monkeypatch):
    """Dramaturgie-Dialog mit zwei Quell-Clips; Clip 1 ist gerendert und spielt."""
    from hpg_core import hearing_playback
    from hpg_core.hearing_panel import HearingRatingDialog

    pruefung = Pruefung()
    monkeypatch.setattr(RenderThread, "instanzen", [])
    monkeypatch.setattr(hearing_playback, "HearingAudioWorker", RenderThread)
    monkeypatch.setattr(hearing_playback, "_check_sources", pruefung)
    noten = ("track_note", "technik_note", "gesamt_note")
    sitzung = {"mode": "dramaturgie", "groups": [{"id": f"v{v}", "ratings": {}, "clips": [
        {"pair_id": f"v{v}t{i}", "clip_id": f"v{v}t{i}", "path": None, "spec": {"nr": i},
         "sources": [{"path": f"{i}.wav", "size_bytes": 1, "sha256": "0" * 64}],
         "ratings": dict.fromkeys(noten, "3")} for i in (1, 2)]} for v in (1, 2)]}
    gespeichert = []
    dialog = HearingRatingDialog(sitzung, save=lambda route, daten: gespeichert.append((route, daten)))

    def threads_beenden(_dialog):
        # Auch nach einem roten Test: erst Threads auslaufen lassen, dann loeschen.
        pruefung.freigabe.set()
        for thread in RenderThread.instanzen:
            thread.freigabe.set()
        qtbot.waitUntil(lambda: dialog._source_check_worker is None and dialog._audio_worker is None)

    qtbot.addWidget(dialog, before_close_func=threads_beenden)
    monkeypatch.setattr(dialog.player, "play", lambda: None)
    beendet = []
    dialog.finished.connect(lambda ergebnis: beendet.append(
        (ergebnis, dialog._source_check_worker, dialog._audio_worker)))
    dialog.show()
    dialog.sequence_play_button.click()
    erster = RenderThread.instanzen[0]
    erster.audio_ready.emit(_wav())
    erster.freigabe.set()
    qtbot.waitUntil(lambda: dialog._audio_worker is None)
    assert dialog._rating_allowed()
    dialog.pruefung, dialog.gespeichert, dialog.beendet = pruefung, gespeichert, beendet
    return dialog


def _note_mit_wartender_pruefung(dialog):
    dialog.rating_boxes["gesamt_note"].buttons[5].click()
    assert dialog.pruefung.laeuft.wait(WARTEN)


def _clip_zu_ende(dialog):
    from PyQt6.QtMultimedia import QMediaPlayer
    dialog.player.mediaStatusChanged.emit(QMediaPlayer.MediaStatus.EndOfMedia)


def _pruefung_beenden(qtbot, dialog):
    dialog.pruefung.freigabe.set()
    qtbot.waitUntil(lambda: dialog._source_check_worker is None)


def _gesamtnoten(dialog):
    return [clip["ratings"]["gesamt_note"] for clip in dialog._group()["clips"]]


def test_gui26_sequenz_wartet_auf_pruefung_und_laeuft_nach_speichern_weiter(qtbot, sequenz):
    _note_mit_wartender_pruefung(sequenz)
    _clip_zu_ende(sequenz)
    assert sequenz.clip_index == 0
    assert len(RenderThread.instanzen) == 1
    assert sequenz.gespeichert == []
    _pruefung_beenden(qtbot, sequenz)
    assert sequenz.gespeichert == [
        ("/transition-note", {"transition_id": "v1t1", "dimension": "gesamt_note", "note": 5})]
    assert _gesamtnoten(sequenz) == ["5", "3"]
    # Danach genau ein Wechsel mit genau einem Folge-Render.
    assert sequenz.clip_index == 1
    assert sequenz._sequence_playing
    assert [thread.spec for thread in RenderThread.instanzen] == [{"nr": 1}, {"nr": 2}]


def test_gui26_ohne_clipende_kein_wechsel_nach_pruefung(qtbot, sequenz):
    _note_mit_wartender_pruefung(sequenz)
    _pruefung_beenden(qtbot, sequenz)
    assert _gesamtnoten(sequenz) == ["5", "3"]
    assert sequenz.clip_index == 0
    _clip_zu_ende(sequenz)
    assert sequenz.clip_index == 1


def test_gui26_fehlgeschlagene_pruefung_behaelt_schutzmeldung(qtbot, sequenz):
    sequenz.pruefung.fehler = "Quelle hat sich geändert"
    _note_mit_wartender_pruefung(sequenz)
    _clip_zu_ende(sequenz)
    _pruefung_beenden(qtbot, sequenz)
    assert sequenz.status_label.text() == (
        "Originalquelle seit dem Rendern geändert; Bewertung verworfen: Quelle hat sich geändert")
    assert sequenz.gespeichert == []
    assert _gesamtnoten(sequenz) == ["3", "3"]
    assert sequenz.clip_index == 0
    assert len(RenderThread.instanzen) == 1


def test_gui26_speicherfehler_bleibt_sichtbar(qtbot, sequenz):
    def kaputt(_route, _daten):
        raise OSError("Datenträger voll")
    sequenz.save = kaputt
    _note_mit_wartender_pruefung(sequenz)
    _clip_zu_ende(sequenz)
    _pruefung_beenden(qtbot, sequenz)
    assert sequenz.status_label.text() == "Nicht gespeichert: Datenträger voll"
    assert sequenz.clip_index == 0
    assert _gesamtnoten(sequenz) == ["3", "3"]


@pytest.mark.parametrize("handlung", ["stop", "clip", "paar", "neustart"])
def test_gui26_nutzerhandlung_verwirft_aufgeschobenen_wechsel(qtbot, sequenz, handlung):
    _note_mit_wartender_pruefung(sequenz)
    _clip_zu_ende(sequenz)
    {
        "stop": sequenz.play_button.click,
        "clip": lambda: sequenz._move_clip(1),
        "paar": lambda: sequenz._move_pair(1),
        "neustart": sequenz.sequence_play_button.click,
    }[handlung]()
    _pruefung_beenden(qtbot, sequenz)
    # Die Note gehoert weiter zum bewerteten Clip, kein automatischer Wechsel.
    assert _gesamtnoten(sequenz) == ["5", "3"]
    assert (sequenz.pair_index, sequenz.clip_index) == (0, 0)
    assert len(RenderThread.instanzen) == 1
    assert sequenz._sequence_playing is (handlung == "neustart")


def test_gui26_schliessen_verwirft_aufgeschobenen_wechsel(qtbot, sequenz):
    _note_mit_wartender_pruefung(sequenz)
    _clip_zu_ende(sequenz)
    sequenz.close()
    _pruefung_beenden(qtbot, sequenz)
    assert sequenz.clip_index == 0
    assert len(RenderThread.instanzen) == 1
    assert sequenz.gespeichert == [
        ("/transition-note", {"transition_id": "v1t1", "dimension": "gesamt_note", "note": 5})]
    assert _gesamtnoten(sequenz) == ["5", "3"]
    assert sequenz.beendet == [(0, None, None)]


def _pruefung_und_render_gleichzeitig(qtbot, dialog):
    """Playerfehler waehrend der Pruefung, danach neu gestartete Sequenz."""
    from PyQt6.QtMultimedia import QMediaPlayer
    _note_mit_wartender_pruefung(dialog)
    dialog.player.errorOccurred.emit(QMediaPlayer.Error.ResourceError, "Test")
    dialog.sequence_play_button.click()
    render = RenderThread.instanzen[-1]
    assert render is dialog._audio_worker
    assert render.laeuft.wait(WARTEN)
    return dialog._source_check_worker, render


@pytest.mark.parametrize("doppelt", [False, True], ids=["einmal", "doppelt"])
@pytest.mark.parametrize("zuerst", ["pruefung", "render"])
def test_gui27_dialog_endet_einmal_nach_beiden_threads(qtbot, sequenz, zuerst, doppelt):
    _pruefer, render = _pruefung_und_render_gleichzeitig(qtbot, sequenz)
    sequenz.close()
    if doppelt:
        sequenz.close()
        sequenz.reject()
    assert sequenz.beendet == [] and sequenz.isVisible()

    schranken = {"pruefung": sequenz.pruefung.freigabe, "render": render.freigabe}
    schranken.pop(zuerst).set()
    offen = "_source_check_worker" if zuerst == "pruefung" else "_audio_worker"
    qtbot.waitUntil(lambda: getattr(sequenz, offen) is None)
    qtbot.wait(50)
    assert sequenz.beendet == [] and sequenz.isVisible()
    if doppelt:
        sequenz.close()

    schranken.popitem()[1].set()
    qtbot.waitUntil(lambda: bool(sequenz.beendet))
    qtbot.wait(50)
    assert sequenz.beendet == [(0, None, None)]
    assert not sequenz.isVisible()
    assert sequenz.gespeichert == []
    assert len(RenderThread.instanzen) == 2


def test_gui27_schliessen_bricht_beide_auftraege_ab(qtbot, sequenz):
    pruefer, render = _pruefung_und_render_gleichzeitig(qtbot, sequenz)
    sequenz.close()
    assert pruefer.isInterruptionRequested()
    assert render.abgebrochen.is_set()


def test_gui27_kein_neuer_render_waehrend_schliessen(qtbot, sequenz):
    _note_mit_wartender_pruefung(sequenz)
    sequenz.close()
    sequenz.sequence_play_button.click()
    assert sequenz._audio_worker is None
    _pruefung_beenden(qtbot, sequenz)
    assert sequenz.beendet == [(0, None, None)]


@pytest.mark.parametrize("karte", ["andere Karte", "alte Karte"])
def test_gui26_fremder_klick_waehrend_pruefung_haelt_sequenz_nicht_an(qtbot, sequenz, karte):
    _note_mit_wartender_pruefung(sequenz)
    if karte == "andere Karte":
        sequenz._card_play(sequenz.pair_index, 1, sequenz._cards_generation)
    else:
        sequenz._card_play(sequenz.pair_index, 0, sequenz._cards_generation - 1)
    _clip_zu_ende(sequenz)
    _pruefung_beenden(qtbot, sequenz)
    assert sequenz.clip_index == 1


def test_gui26_pause_waehrend_pruefung_vor_clipende_beendet_sequenz(qtbot, sequenz):
    _note_mit_wartender_pruefung(sequenz)
    sequenz.play_button.click()
    _clip_zu_ende(sequenz)
    _pruefung_beenden(qtbot, sequenz)
    assert sequenz.clip_index == 0
    assert _gesamtnoten(sequenz)[0] == "5"
