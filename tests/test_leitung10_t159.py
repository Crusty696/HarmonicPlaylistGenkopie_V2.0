"""Sichtbare Gewinnerwahl nach einer bestätigten Note 1 im Legacy-Browser."""
import pytest

from tests.test_paket1_hoertest import kandidatenseite


@pytest.mark.parametrize("index,sieger_bleibt", [(0, True), (1, False)])
def test_note_eins_betrifft_nur_bewertete_karte(kandidatenseite, index, sieger_bleibt):
    # In Paar B ist b2 der gewählte Sieger.
    stand = kandidatenseite(f"""
        h.paarwechsel('weiter');
        h.klick(h.knopf(h.karte({index}), 1));
        await h.ruhe();
        await h.antworte();
        return {{
          wahl: h.modell()[1].clips.map(c => c.gewaehlt),
          karte: h.karte(1).classList.contains('bester'),
          knopf: h.knopf(h.karte(1), 'bester').classList.contains('aktiv'),
          gesperrt: h.knopf(h.karte({index}), 'bester').disabled,
          noten: h.aktiveNoten({index}), fuss: h.fuss()
        }};
    """)
    assert stand["wahl"] == ["", "1" if sieger_bleibt else "", ""]
    assert stand["noten"] == ["1"] and stand["gesperrt"]
    assert ("bester gewaehlt" if sieger_bleibt else "Entscheidung fehlt") in stand["fuss"]
    assert stand["karte"] is sieger_bleibt
    assert stand["knopf"] is sieger_bleibt


def test_note_eins_erhaelt_ausdruecklich_keinen_besten(kandidatenseite):
    stand = kandidatenseite("""
        h.klick(h.knopf(h.wurzel, 'kein bester'));
        await h.ruhe();
        await h.antworte();
        h.klick(h.knopf(h.karte(0), 1));
        await h.ruhe();
        await h.antworte();
        return {wahl: h.modell()[0].clips.map(c => c.gewaehlt),
                aktiv: h.knopf(h.wurzel, 'kein bester').classList.contains('aktiv')};
    """)
    assert stand == {"wahl": ["0", "0"], "aktiv": True}
