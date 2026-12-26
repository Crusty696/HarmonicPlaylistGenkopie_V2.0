"""Abschluss und erneute Wiedergabe nach asynchroner Quellenprüfung."""

import pytest

from tests.test_paket1_hoertest import (
    RenderThread,
    _clip_zu_ende,
    _gesamtnoten,
    _note_mit_wartender_pruefung,
    _pruefung_beenden,
    _wav,
    sequenz,
)


@pytest.mark.parametrize("zugestellt_spaeter", [False, True])
def test_schliessen_speichert_gueltige_note_genau_einmal(qtbot, sequenz, zugestellt_spaeter):
    _note_mit_wartender_pruefung(sequenz)
    if zugestellt_spaeter:
        sequenz.pruefung.freigabe.set()
        assert sequenz._source_check_worker.wait(2000)
    sequenz.close()
    sequenz.reject()
    assert not sequenz.beendet and not sequenz.gespeichert
    _pruefung_beenden(qtbot, sequenz)
    assert sequenz.gespeichert == [
        ("/transition-note", {"transition_id": "v1t1", "dimension": "gesamt_note", "note": 5})
    ]
    assert _gesamtnoten(sequenz) == ["5", "3"]
    assert sequenz.beendet == [(0, None, None)]
    assert len(RenderThread.instanzen) == 1


def test_schliessen_speichert_keine_ungepruefte_note(qtbot, sequenz):
    sequenz.pruefung.fehler = "Quelle ersetzt"
    _note_mit_wartender_pruefung(sequenz)
    sequenz.close()
    _pruefung_beenden(qtbot, sequenz)
    assert not sequenz.gespeichert
    assert _gesamtnoten(sequenz) == ["3", "3"]
    assert sequenz.beendet == [(0, None, None)]


@pytest.mark.parametrize("knopf", ["play_button", "sequence_play_button"])
def test_quellwechsel_erfordert_neuen_render(qtbot, sequenz, knopf):
    sequenz.pruefung.fehler = "Quelle ersetzt"
    _note_mit_wartender_pruefung(sequenz)
    _clip_zu_ende(sequenz)
    _pruefung_beenden(qtbot, sequenz)
    assert sequenz._audio_buffer is None
    assert sequenz.player.sourceDevice() is None
    assert not sequenz._rating_allowed()
    assert not sequenz.gespeichert
    sequenz.pruefung.fehler = None
    getattr(sequenz, knopf).click()
    assert len(RenderThread.instanzen) == 2
    assert not sequenz._rating_allowed()
    render = RenderThread.instanzen[-1]
    render.audio_ready.emit(_wav())
    render.freigabe.set()
    qtbot.waitUntil(lambda: sequenz._audio_worker is None)
    assert sequenz._rating_allowed()
