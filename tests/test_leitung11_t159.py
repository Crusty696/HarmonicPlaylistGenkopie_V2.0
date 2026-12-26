"""Kleine synthetische Maximin-Fälle ohne Audio, Datenbank oder Zeitlimits."""
import json
from types import SimpleNamespace

import pytest

from hpg_core.hearing_panel import HearingPrepareDialog
from hpg_core.hearing_sources import SourceRenderSink
from hpg_core.hearing_workflow import CancellationToken, _producer_namespace
from tools import rate_transitions as rt


def test_maximin_reihenfolge_mit_gleichstand_und_praefix():
    punkte = [[0], [0.5], [1], [0.25], [0.75]]
    assert rt.maximin_auswahl(punkte, 5, start=0) == [0, 2, 1, 3, 4]
    assert rt.maximin_auswahl(punkte, 3, start=0) == [0, 2, 1]


@pytest.mark.parametrize("start", [None, 2])
def test_checkpoint_laesst_seed_und_start_unveraendert(start):
    punkte = [[0], [0.5], [1], [0.25], [0.75]]
    erwartet = rt.maximin_auswahl(punkte, 5, 31, start)
    token = CancellationToken()
    assert rt.maximin_auswahl(punkte, 5, 31, start, checkpoint=token.checkpoint) == erwartet
    assert token.request_cancel()
    with pytest.raises(InterruptedError):
        rt.maximin_auswahl(punkte, 5, 31, start, checkpoint=token.checkpoint)


@pytest.fixture
def auswahl(tmp_path, qtbot, monkeypatch):
    quelle = tmp_path / "synthetisch"
    quelle.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    dialog = HearingPrepareDialog(folder=str(quelle))
    qtbot.addWidget(dialog)
    dialog.mode_box.setCurrentIndex(1)
    dialog.count_box.setValue(1)
    dialog.tracks_once_box.setChecked(True)
    dialog._accept_config()
    stage = tmp_path / "stage"
    stage.mkdir()
    token = CancellationToken()
    sink = SourceRenderSink(stage, dialog.config.source_roots)
    args = _producer_namespace(dialog.config, stage, dialog.config.output_dir, sink, token, None)
    assert args.tracks_einmalig and args.anzahl == 1 and args.auswahlprofil is None
    cache = tmp_path / "identitaet.txt"
    cache.write_bytes(b"synthetic")
    args.cache = str(cache)
    tracks = [SimpleNamespace(filePath=str(quelle / str(i))) for i in range(128)]
    paare = [
        dict(track_a=tracks[2*i], track_b=tracks[2*i+1],
             merkmale=dict.fromkeys(rt.KANDIDATEN_TEILWERTE, i / 64))
        for i in range(64)
    ]
    monkeypatch.setattr(rt, "lade_tracks_aus_cache", lambda path: tracks)
    monkeypatch.setattr(rt, "_algorithm_build_fingerprint", lambda: {})
    monkeypatch.setattr(rt, "_baue_scoring_snapshot", lambda args: {})
    monkeypatch.setattr(rt, "sammle_kandidaten_parallel", lambda *a, **kw: paare)
    monkeypatch.setattr(rt, "sammle_kandidaten", lambda *a, **kw: paare)
    return args, token, paare


def test_profil_filtert_und_setzt_start_vor_maximin(auswahl, tmp_path):
    _, _, paare = auswahl
    profil = tmp_path / "profil.json"
    profil.write_text(json.dumps({
        "purpose": "selection_only", "product_weights_changed": False,
        "features": ["groove"], "feature_mean": {"groove": 0}, "feature_std": {"groove": 1},
        "models": {ziel: {"intercept": 2, "coefficients": {"groove": 1}}
                   for ziel in ("track_note", "technik_note", "gesamt_note")},
        "excluded_undirected_pairs": [[rt.track_pfad_schluessel(paare[-1][key])
                                       for key in ("track_b", "track_a")]],
        "historical_track_counts": [rt.track_pfad_schluessel(paare[-2]["track_a"])],
    }), encoding="utf-8")
    gefiltert, start = rt.wende_auswahlprofil_an(paare, profil)
    assert len(gefiltert) == 63 and start == 61
    assert rt.maximin_auswahl([[p["merkmale"]["groove"]] for p in gefiltert], 2,
                              start=start) == [61, 0]


@pytest.mark.parametrize("abbruch_in_auswahl", [True, False], ids=["abbruch", "volle-reserve"])
@pytest.mark.parametrize("modus,einmalig", [
    ("kandidaten", True), ("kandidaten", False), ("einzel", False),
])
def test_abbruch_waehrend_maximin(auswahl, monkeypatch, modus, einmalig, abbruch_in_auswahl):
    args, token, paare = auswahl
    args.modus = modus
    args.tracks_einmalig = einmalig
    distanzen = []
    norm = rt.np.linalg.norm

    def nach_distanzrunde(matrix, *a, **kw):
        ergebnis = norm(matrix, *a, **kw)
        distanzen.append(len(matrix))
        if abbruch_in_auswahl and len(distanzen) == 2:
            assert token.request_cancel()
        return ergebnis

    def vor_rendern(phase, fertig, gesamt):
        # Kontrolllauf erst nach vollständiger Reserve beenden.
        assert (phase, fertig, gesamt) == (modus, 0, 1)
        assert token.request_cancel()

    args.hpg_progress = vor_rendern
    monkeypatch.setattr(rt.np.linalg, "norm", nach_distanzrunde)
    with pytest.raises(InterruptedError, match="abgebrochen"):
        if modus == "einzel":
            rt._befehl_prepare_intern(args)
        else:
            rt._befehl_prepare_kandidaten_intern(args)
    assert token.state == token.CANCELLED and not args.anzeige_out.exists()
    reserve = 4 if modus == "einzel" else (64 if einmalig else 24)
    erwartet = 2 if abbruch_in_auswahl else reserve
    assert distanzen == [len(paare)] * erwartet, (len(distanzen), sum(distanzen))
