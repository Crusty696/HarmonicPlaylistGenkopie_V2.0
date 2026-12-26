from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest

from tests.test_rate_transitions import _GateTrack, _lokaler_pc
from tools import rate_transitions as rt


@pytest.mark.parametrize("workers", [2, 3, 4])
def test_maximin_auswahl_wie_seriell(monkeypatch, workers):
    # Gleiche Merkmale machen auch die Reihenfolge bei gleichen Abständen sichtbar.
    tracks = [_GateTrack(f"{name}.wav", 140.0) for name in "EDCBA"]
    monkeypatch.setattr(rt, "ProcessPoolExecutor", ThreadPoolExecutor)
    monkeypatch.setattr(rt, "_rank_pair_mit_snapshot", lambda a, b, **kw: [_lokaler_pc()])

    def auswahl(anzahl):
        kandidaten = rt.sammle_kandidaten_parallel(
            tracks, 2.0, None, scoring_snapshot={}, workers=anzahl,
        )
        paare = [(k["track_a"].filePath, k["track_b"].filePath) for k in kandidaten]
        assert len(paare) == 20
        indizes = rt.maximin_auswahl([list(k["merkmale"].values()) for k in kandidaten], 6, seed=0)
        return [paare[i] for i in indizes], paare

    assert auswahl(workers) == auswahl(1)


@pytest.mark.parametrize(("werte", "wahl", "erwartet"), [
    ([1, 1, 1], 0, 1 / 3),
    ([1, 1, 1], 2, 1 / 3),
    ([1, 0, 1], 0, 1 / 2),
    ([1, 0, 1], 2, 1 / 2),
    ([1, 0, 1], 1, 0),
    ([1, 1 - 1e-12], 0, 1),
    ([1, 1 - 1e-12], 1, 0),
])
def test_holdout_teilt_nur_echte_spitzengleichstaende(werte, wahl, erwartet):
    clips = [
        {"pair_id": "p", "gewaehlt": i == wahl, "note": 3, "merkmale": {"groove": wert}}
        for i, wert in enumerate(werte)
    ]
    assert rt.trefferquote_paarvergleich(np.array([1.0]), clips, ["groove"]) == (
        erwartet, 1 / len(clips),
    )


@pytest.mark.parametrize("oben,erlaubt", [(9, False), (10, False), (11, True)])
def test_holdout_freigabe_nur_bei_echtem_vorsprung(oben, erlaubt):
    clips = [
        {"pair_id": str(paar), "gewaehlt": i == (0 if paar < oben else 2),
         "note": 3, "merkmale": {"groove": wert}}
        for paar in range(15)
        for i, wert in enumerate((1, 1, 0))
    ]
    treffer, basis = rt.trefferquote_paarvergleich(np.array([1.0]), clips, ["groove"])
    ok, grund = rt.uebernahme_erlaubt(
        belastbar_note=True, n_paare_train=100, n_identifizierbar=1,
        auc_holdout=0.8, treffer_holdout=treffer, basis_holdout=basis, gewichte={"groove": 1.0},
    )
    assert ok is erlaubt, (treffer, basis, grund)
    if not erlaubt:
        assert "Zufallsbasis" in grund
    assert type(treffer) is type(basis) is float
    assert treffer == oben / 30
    if oben == 10:
        assert treffer == basis == 1 / 3
