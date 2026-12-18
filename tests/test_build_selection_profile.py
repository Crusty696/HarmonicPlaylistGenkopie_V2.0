"""Auswahlprofil aus alten Sätzen: gemeinsame Skala, Ausschluss, kein Schein-Skill."""
import csv
import json

import pytest

from tools import rate_transitions as rt
from tools.build_selection_profile import baue_profil, main

FEATURES = list(rt.KANDIDATEN_TEILWERTE)


def _satz(ordner, zeilen, dreinoten=True):
    ordner.mkdir()
    with (ordner / "merkmale.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["pair_id", "clip_id", "track_a", "track_b", *FEATURES])
        for i, (a, b, x, _noten) in enumerate(zeilen, 1):
            w.writerow([f"{i:03d}", f"{i:03d}_k1", a, b, *[x] * len(FEATURES)])
    with (ordner / "bewertung.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if dreinoten:
            w.writerow(["pair_id", "clip_id", "track_note", "technik_note", "gesamt_note", "gewaehlt"])
            for i, (*_x, noten) in enumerate(zeilen, 1):
                w.writerow([f"{i:03d}", f"{i:03d}_k1", *noten, ""])
        else:
            w.writerow(["pair_id", "clip_id", "note", "gewaehlt"])
            for i, (*_x, noten) in enumerate(zeilen, 1):
                w.writerow([f"{i:03d}", f"{i:03d}_k1", noten, ""])
    return ordner


def test_profil_ist_ladbar_schliesst_bewertete_paare_aus_und_einzelnoten_trainieren_nicht(tmp_path):
    drei = _satz(tmp_path / "drei", [
        (str(tmp_path / f"t{i}a.wav"), str(tmp_path / f"t{i}b.wav"), i / 12, (i % 5 + 1,) * 3)
        for i in range(12)])
    einzel = _satz(tmp_path / "einzel", [
        (str(tmp_path / "x.wav"), str(tmp_path / "y.wav"), .5, 5)], dreinoten=False)
    out = tmp_path / "profil.json"
    assert main(["--satz", str(drei), "--satz", str(einzel), "--output", str(out)]) == 0
    profil = rt.lade_auswahlprofil(out)
    d = profil["diagnose"]
    assert d["trackpaare_dreinoten"] == 12 and d["dreinoten_zeilen"] == 12
    assert d["saetze"][str(einzel)] == {"dreinoten": 0, "einzelnote_nur_ausschluss": 1, "skala": "nur_ausschluss", "unerkannt": 0}
    ausgeschlossen = {tuple(p) for p in profil["excluded_undirected_pairs"]}
    assert len(ausgeschlossen) == 13
    assert tuple(sorted((rt.os.path.normcase(str(tmp_path / "x.wav")),
                         rt.os.path.normcase(str(tmp_path / "y.wav"))))) in ausgeschlossen
    for modell in profil["models"].values():
        assert 1 <= modell["intercept"] <= 5
    with pytest.raises(FileExistsError):
        main(["--satz", str(drei), "--output", str(out)])


def test_ohne_vorteil_bleibt_prognose_konstant(tmp_path):
    # Noten unabhängig von Merkmalen: Modell darf nicht schlechter als Mittelwert steuern.
    noten = [(3, 3, 3), (4, 2, 3), (2, 4, 3), (3, 3, 4), (3, 3, 2)] * 3
    satz = _satz(tmp_path / "s", [
        (str(tmp_path / f"u{i}a.wav"), str(tmp_path / f"u{i}b.wav"), (i * 7 % 11) / 11, n)
        for i, n in enumerate(noten)])
    profil = baue_profil([satz])
    if not profil["diagnose"]["skill"]:
        assert all(v == 0 for m in profil["models"].values() for v in m["coefficients"].values())
    json.dumps(profil, allow_nan=False)


def test_zu_wenige_dreinoten_wirft(tmp_path):
    satz = _satz(tmp_path / "s", [(str(tmp_path / "a.wav"), str(tmp_path / "b.wav"), .5, 4)], dreinoten=False)
    with pytest.raises(ValueError, match="Zu wenige"):
        baue_profil([satz])


def test_verschobene_pfade_werden_ueber_cache_neu_zugeordnet(tmp_path):
    import sqlite3
    neu = tmp_path / "neu"
    neu.mkdir()
    cache = tmp_path / "cache.db"
    con = sqlite3.connect(cache)
    con.execute("create table cache (key text, filepath text, version int, data text)")
    for name in ("t0a.wav", "t0b.wav"):
        con.execute("insert into cache values (?,?,1,'{}')", (name, str(neu / name)))
    con.commit()
    con.close()
    satz = _satz(tmp_path / "s", [
        (str(tmp_path / "weg" / f"t{i}a.wav"), str(tmp_path / "weg" / f"t{i}b.wav"), i / 10, (i % 5 + 1,) * 3)
        for i in range(3)])
    profil = baue_profil([satz], cache=cache)
    ausgeschlossen = {tuple(p) for p in profil["excluded_undirected_pairs"]}
    norm = rt.os.path.normcase
    assert tuple(sorted((norm(str(neu / "t0a.wav")), norm(str(neu / "t0b.wav"))))) in ausgeschlossen
    assert profil["diagnose"]["trackpfade"] == {"eindeutig": 2, "fehlt": 4}
    assert norm(str(neu / "t0a.wav")) in profil["historical_track_counts"]


def test_gleicher_track_unter_zwei_pfaden_ist_eine_identitaet(tmp_path):
    from tools.build_selection_profile import je_trackpaar, kanonisiere
    zeilen = [
        {"tracks": (str(tmp_path / "alt" / "A.wav"), str(tmp_path / "alt" / "B.wav")),
         "merkmale": dict.fromkeys(FEATURES, .2), "track_note": 2, "technik_note": 2, "gesamt_note": 2},
        {"tracks": (str(tmp_path / "neu" / "a.wav"), str(tmp_path / "neu" / "b.wav")),
         "merkmale": dict.fromkeys(FEATURES, .4), "track_note": 4, "technik_note": 4, "gesamt_note": 4},
    ]
    paare = je_trackpaar(kanonisiere(zeilen))
    assert len(paare) == 1 and paare[0]["gesamt_note"] == 3


def test_merkmal_ausserhalb_null_bis_eins_wird_abgelehnt(tmp_path):
    satz = _satz(tmp_path / "s", [(str(tmp_path / "a.wav"), str(tmp_path / "b.wav"), 1.5, (3, 3, 3)),
                                  (str(tmp_path / "c.wav"), str(tmp_path / "d.wav"), .5, (3, 3, 3))])
    with pytest.raises(ValueError, match="ausserhalb 0..1"):
        baue_profil([satz])


def test_satz_ohne_merkmale_und_zusatzpaare_nur_ausschluss(tmp_path):
    drei = _satz(tmp_path / "drei", [
        (str(tmp_path / f"t{i}a.wav"), str(tmp_path / f"t{i}b.wav"), i / 12, (i % 5 + 1,) * 3) for i in range(12)])
    ohne = tmp_path / "ohne"
    ohne.mkdir()
    (ohne / "merkmale.csv").write_text(f"pair_id,clip_id,track_a,track_b\n001,001_k1,{tmp_path / 'p.wav'},{tmp_path / 'q.wav'}\n"
                                       f"002,002_k1,{tmp_path / 'r.wav'},{tmp_path / 's.wav'}\n", encoding="utf-8")
    (ohne / "bewertung.csv").write_text("pair_id,clip_id,track_note,technik_note,gesamt_note\n001,001_k1,2,2,2\n002,002_k1,,,\n",
                                        encoding="utf-8")
    profil = baue_profil([drei, ohne], zusatzpaare=[[str(tmp_path / "u.wav"), str(tmp_path / "v.wav")]])
    d = profil["diagnose"]
    assert d["trackpaare_dreinoten"] == 12
    assert d["saetze"][str(ohne)] == {"dreinoten": 0, "einzelnote_nur_ausschluss": 1, "skala": "nur_ausschluss", "unerkannt": 0}
    assert d["saetze"]["zusatzpaare"]["einzelnote_nur_ausschluss"] == 1
    assert len(profil["excluded_undirected_pairs"]) == 14


def test_quellverweis_nur_ueber_uebergebenen_satz_sonst_unerkannt(tmp_path):
    quelle = _satz(tmp_path / "Quelle-A", [
        (str(tmp_path / f"t{i}a.wav"), str(tmp_path / f"t{i}b.wav"), i / 12, (i % 5 + 1,) * 3) for i in range(12)])
    ohne = tmp_path / "ohne"
    ohne.mkdir()
    (ohne / "merkmale.csv").write_text(
        "pair_id,clip_id,track_a,track_b\n"
        "001,001_k1,001_k1,Quelle: Quelle-A\n"
        "002,002_k1,001_k1,Quelle: Fehlt\n"
        "003,003_k1,zzz_k1,Quelle: Quelle-A\n", encoding="utf-8")
    (ohne / "bewertung.csv").write_text(
        "pair_id,clip_id,track_note,technik_note,gesamt_note\n001,001_k1,2,2,2\n002,002_k1,3,3,3\n003,003_k1,9,9,9\n",
        encoding="utf-8")
    d = baue_profil([quelle, ohne])["diagnose"]
    assert d["saetze"][str(ohne)] == {"dreinoten": 0, "einzelnote_nur_ausschluss": 1, "skala": "nur_ausschluss",
                                      "unerkannt": 1}
    assert d["bewertete_clips_unerkannt"] == 1
