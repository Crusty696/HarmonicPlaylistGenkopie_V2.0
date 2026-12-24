"""Paket 1: Ablageort (GUI-15) und Persistenzstand (S13) des Kandidaten-Fits.

Audit, Fit-Bindung und Praeferenz-Merge laufen echt gegen einen synthetischen
Satz. Ersetzt sind nur Kandidatenranking, Audio-Neurender, der Build-Digest
(andere Prozesse duerfen waehrend des Tests Quellcode aendern) und je nach Fall
das Fit-Gate.
"""
import json
from pathlib import Path

import pytest

from hpg_core import candidate_preferences as cp
from tests.test_audit_candidate_set import (
    _candidate,
    _copy_render,
    _write_csv,
    candidate_set,  # noqa: F401 - pytest-Fixture
)
from tools import audit_candidate_set as audit
from tools import rate_transitions as rt

ENTWURF = "candidate_preferences_entwurf.json"
BERICHT = "dreinoten_fit_bericht.json"
GEWICHTE = {name: 0.1 for name in rt.KANDIDATEN_TEILWERTE}
ALT = b'{"Techno": {"schema_rang": ["analyzer"]}}\n'


class Satz:
    def __init__(self, ordner: Path, cache: Path, override: Path, dreinoten: bool):
        self.ordner = ordner
        self.cache = cache
        self.override = override
        self.dreinoten = dreinoten
        self.nachbar = ordner.parent / f"{ordner.name}_fit"
        self.name = BERICHT if dreinoten else ENTWURF
        self.audits = 0

    def audit(self) -> Path:
        self.audits += 1
        report = audit.audit_set(self.ordner, self.cache, render=_copy_render(self.ordner))
        ziel = self.ordner.parent / f"audit-{self.audits}.json"
        ziel.write_text(json.dumps(report), encoding="utf-8")
        return ziel

    def fit(self, report: Path, ordner=None) -> int:
        return rt.main([
            "fit", "--modus", "kandidaten", "--dir", str(ordner or self.ordner),
            "--cache", str(self.cache), "--audit-report", str(report), "--seed", "1",
        ])

    def digest(self) -> dict:
        return rt._fingerprint_kandidatensatz(self.ordner)

    def ausgabe(self, name: str | None = None) -> dict:
        return json.loads((self.nachbar / (name or self.name)).read_text(encoding="utf-8"))

    def stand(self, ausgabe: dict):
        """(Genre-Stand, Fehlertext) laut Entwurf bzw. Bericht."""
        diagnose = (
            ausgabe["diagnose"] if self.dreinoten
            else ausgabe["_diagnose"]["fit_kandidaten"]
        )
        psy = diagnose["genres"]["Psytrance"]
        if self.dreinoten:
            assert ausgabe["aktiviert_candidate_preferences"] is psy["uebernommen"]
        return psy["uebernommen"], psy.get("persistenzfehler")


def _baue_satz(candidate_set, monkeypatch, tmp_path, dreinoten: bool) -> Satz:  # noqa: F811
    set_dir, cache, _merkmale, bewertung = candidate_set
    build = {"scheme": rt.ALGORITHM_BUILD_SCHEME, "files": 1, "sha256": "a" * 64}
    monkeypatch.setattr(rt, "_algorithm_build_fingerprint", lambda *_a: dict(build))
    monkeypatch.setattr(audit, "_algorithm_build_fingerprint", lambda *_a: dict(build))
    monkeypatch.setattr(audit, "rank_pair_candidates", lambda *_a, **_k: [_candidate()])
    manifest_pfad = set_dir / rt.KANDIDATEN_MANIFEST_NAME
    manifest = json.loads(manifest_pfad.read_text(encoding="utf-8"))
    manifest["algorithm_build"] = dict(build)
    if dreinoten:
        manifest.update(
            format_version=rt.DREINOTEN_MANIFEST_VERSION, rating_schema="three_notes_v1"
        )
        spalten = rt.BEWERTUNG_DREINOTEN_SPALTEN
        noten = {"track_note": "4", "technik_note": "4", "gesamt_note": "4"}
    else:
        spalten = rt.BEWERTUNG_KANDIDATEN_SPALTEN
        noten = {"note": "4"}
    manifest_pfad.write_text(json.dumps(manifest), encoding="utf-8")
    _write_csv(set_dir / "bewertung.csv", spalten, [
        {spalte: "" for spalte in spalten}
        | {"pair_id": z["pair_id"], "clip_id": z["clip_id"]} | noten
        for z in bewertung
    ])
    override = tmp_path / "nutzer" / "prefs.json"
    override.parent.mkdir()
    override.write_bytes(ALT)
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(override))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    cp.reset_cache()
    return Satz(set_dir.resolve(), cache, override, dreinoten)


@pytest.fixture(params=[False, True], ids=["standard", "dreinoten"])
def satz(request, candidate_set, monkeypatch, tmp_path):  # noqa: F811
    yield _baue_satz(candidate_set, monkeypatch, tmp_path, request.param)
    cp.reset_cache()


@pytest.fixture
def bestanden(satz, monkeypatch):
    diagnose = {"uebernommen": True, "grund": "synthetisch bestanden"}
    monkeypatch.setattr(
        rt, "_fit_kandidaten_genre", lambda *_a, **_k: (dict(GEWICHTE), None, dict(diagnose))
    )
    monkeypatch.setattr(
        rt, "fit_dreinoten_genre", lambda *_a, **_k: (dict(GEWICHTE), dict(diagnose))
    )
    return satz


def _gewichte_in_datei(pfad: Path) -> dict:
    daten = json.loads(pfad.read_text(encoding="utf-8"))
    return {k: v for k, v in daten.get("Psytrance", {}).items() if k.endswith("_weight")}


# --- GUI-15 -----------------------------------------------------------------


def test_audit_fit_audit_fit_laesst_den_satz_bytegleich(satz):
    vorher = satz.digest()

    assert satz.fit(satz.audit()) == 0
    assert satz.fit(satz.audit()) == 0

    assert satz.digest() == vorher
    erste = satz.ausgabe()
    # Der zweite Lauf ersetzt den ersten Bericht nicht.
    assert satz.ausgabe(satz.name.replace(".json", "_2.json")) == erste
    assert satz.override.read_bytes() == ALT


def test_bestandener_fit_laesst_den_satz_bytegleich(bestanden):
    satz = bestanden
    vorher = satz.digest()
    for _lauf in range(2):
        assert satz.fit(satz.audit()) == 0
        assert satz.digest() == vorher
        assert set(_gewichte_in_datei(satz.override).values()) == {0.1}


def test_relativer_punktpfad_landet_im_nachbarordner(satz, monkeypatch):
    report = satz.audit()
    vorher = satz.digest()
    monkeypatch.chdir(satz.ordner)
    assert satz.fit(report, ordner=".") == 0
    monkeypatch.undo()
    assert satz.digest() == vorher
    assert satz.ausgabe()


def test_alter_bericht_im_satz_bleibt_unberuehrt(satz):
    alt = satz.ordner / satz.name
    alt.write_bytes(b"alter Bericht")
    # Der strenge Auditor lehnt so einen Satz ab; der Fit selbst nicht.
    report = json.loads(_report_ohne_inventar(satz).read_text(encoding="utf-8"))
    pfad = satz.ordner.parent / "audit-alt.json"
    pfad.write_text(json.dumps(report), encoding="utf-8")

    assert satz.fit(pfad) == 0
    assert alt.read_bytes() == b"alter Bericht"
    assert satz.ausgabe()


def _report_ohne_inventar(satz: Satz) -> Path:
    alt = satz.ordner / satz.name
    inhalt = alt.read_bytes()
    alt.unlink()
    pfad = satz.audit()
    alt.write_bytes(inhalt)
    report = json.loads(pfad.read_text(encoding="utf-8"))
    report["set"].update(satz.digest())
    pfad.write_text(json.dumps(report), encoding="utf-8")
    return pfad


@pytest.mark.parametrize("fremd", ["ordner", "datei", "gleicher_name"])
def test_fremdinhalt_am_ausgabeort_bleibt_erhalten(satz, fremd):
    if fremd == "datei":
        zeuge = satz.nachbar
        ziel = satz.ordner.parent / f"{satz.ordner.name}_fit_2" / satz.name
    else:
        satz.nachbar.mkdir()
        if fremd == "ordner":
            # Ein anderer Hoersatz heisst zufaellig "<Satz>_fit".
            zeuge = satz.nachbar / "merkmale.csv"
            ziel = satz.ordner.parent / f"{satz.ordner.name}_fit_2" / satz.name
        else:
            zeuge = satz.nachbar / satz.name
            ziel = satz.nachbar / satz.name.replace(".json", "_2.json")
    zeuge.write_bytes(b"fremd")

    assert satz.fit(satz.audit()) == 0
    assert zeuge.read_bytes() == b"fremd"
    assert ziel.is_file()
    if fremd == "ordner":
        assert [p.name for p in satz.nachbar.iterdir()] == ["merkmale.csv"]


def test_laufwerksstamm_wird_vor_der_berechnung_abgelehnt(satz, monkeypatch, capsys):
    report = satz.audit()
    stamm = Path(satz.ordner.anchor)
    monkeypatch.setattr(rt, "_fit_binding_token", lambda *_a: ())
    monkeypatch.setattr(
        rt, "_validiere_fit_bindung",
        lambda *_a: pytest.fail("Ablehnung muss vor jeder Bindung und Berechnung kommen"),
    )
    assert satz.fit(report, ordner=stamm) == 1
    assert "Laufwerksstamm" in capsys.readouterr().out
    assert satz.override.read_bytes() == ALT


def test_gescheiterte_ausgabe_hinterlaesst_keine_leere_datei(satz, monkeypatch):
    report = satz.audit()

    def kaputt(*_a):
        raise OSError("Datentraeger voll")

    monkeypatch.setattr(rt, "_schreibe_json_atomar", kaputt)
    assert satz.fit(report) == 1
    assert list(satz.nachbar.iterdir()) == []


# --- S13 --------------------------------------------------------------------


def test_fehler_vor_dem_replace_meldet_unveraenderten_override(
    bestanden, monkeypatch, capsys
):
    satz = bestanden

    def gesperrt(*_a):
        raise PermissionError("Ziel gesperrt")

    monkeypatch.setattr(cp, "_schreibe_bytes_atomar", gesperrt)
    assert satz.fit(satz.audit()) == 1
    assert satz.override.read_bytes() == ALT
    assert satz.stand(satz.ausgabe()) == (False, "Ziel gesperrt")
    text = capsys.readouterr().out
    assert "Nutzer-Override unveraendert" in text
    assert "zurueckgerollt" not in text


def test_fehler_nach_dem_replace_meldet_neue_gewichte_ohne_rollback(
    bestanden, monkeypatch, capsys
):
    satz = bestanden

    def reload_kaputt():
        raise RuntimeError("Reload gestoert")

    monkeypatch.setattr(cp, "_lade_stabile_praeferenzen_unter_lock", reload_kaputt)
    assert satz.fit(satz.audit()) == 3
    assert set(_gewichte_in_datei(satz.override).values()) == {0.1}
    nach_commit = satz.override.read_bytes()
    assert satz.stand(satz.ausgabe()) == (True, "Reload gestoert")
    text = capsys.readouterr().out
    assert "stehen in" in text and str(satz.override) in text
    assert "Reload ungeprueft" in text and "kein Rollback" in text
    assert "zurueckgerollt" not in text and "unveraendert" not in text
    assert satz.override.read_bytes() == nach_commit


def _ausgabe_des_zweiten_fits(satz: Satz) -> dict:
    # Nur Dreinoten schreibt auch nach einem gelungenen ersten Fit einen Bericht.
    return satz.ausgabe(BERICHT.replace(".json", "_2.json") if satz.dreinoten else None)


@pytest.mark.parametrize("fall", ["schreibfehler", "lock_timeout", "echte_sperre"])
def test_wiederholter_fit_mit_fehler_vor_dem_replace_heisst_unveraendert(
    bestanden, monkeypatch, capsys, fall
):
    """Die Fit-Gewichte stehen schon vom ersten Lauf in der Datei."""
    satz = bestanden
    assert satz.fit(satz.audit()) == 0
    stand = satz.override.read_bytes()
    report = satz.audit()
    capsys.readouterr()

    def gesperrt(*_a, **_k):
        raise TimeoutError("gesperrt")

    if fall == "echte_sperre":
        # Offener Handle ohne FILE_SHARE_DELETE: os.replace scheitert unter Windows.
        with satz.override.open("rb"):
            code = satz.fit(report)
    else:
        ziel = "_schreibe_bytes_atomar" if fall == "schreibfehler" else "file_lock"
        monkeypatch.setattr(cp, ziel, gesperrt)
        code = satz.fit(report)

    text = capsys.readouterr().out
    assert satz.override.read_bytes() == stand
    assert code == 1, text
    assert "Nutzer-Override unveraendert" in text and "stehen in" not in text
    uebernommen, fehler = satz.stand(_ausgabe_des_zweiten_fits(satz))
    assert uebernommen is False and fehler


def test_wiederholter_fit_mit_fehler_nach_dem_replace_heisst_geschrieben(
    bestanden, monkeypatch, capsys
):
    """Gleicher Inhalt, aber ersetzt: Der Bytevergleich allein reicht nicht."""
    satz = bestanden
    assert satz.fit(satz.audit()) == 0
    stand = satz.override.read_bytes()
    report = satz.audit()
    capsys.readouterr()

    def reload_kaputt():
        raise RuntimeError("Reload gestoert")

    monkeypatch.setattr(cp, "_lade_stabile_praeferenzen_unter_lock", reload_kaputt)
    assert satz.fit(report) == 3
    assert satz.override.read_bytes() == stand
    assert "Reload ungeprueft" in capsys.readouterr().out
    assert satz.stand(_ausgabe_des_zweiten_fits(satz)) == (
        True, "Reload gestoert"
    )


@pytest.mark.parametrize("fall", ["fremder_write", "geloescht", "unlesbar"])
def test_nicht_feststellbarer_stand_heisst_unbekannt(bestanden, monkeypatch, capsys, fall):
    satz = bestanden
    fremd = b'{"Psytrance": {"schema_rang": []}}\n'
    echtes_lesen = Path.read_bytes
    gesperrt = False

    def lesen(pfad):
        if gesperrt and pfad == satz.override:
            raise PermissionError("gesperrt")
        return echtes_lesen(pfad)

    def stoeren():
        nonlocal gesperrt
        if fall == "fremder_write":
            satz.override.write_bytes(fremd)
        elif fall == "geloescht":
            satz.override.unlink()
        else:
            gesperrt = True
        raise RuntimeError("Reload gestoert")

    monkeypatch.setattr(Path, "read_bytes", lesen)
    monkeypatch.setattr(cp, "_lade_stabile_praeferenzen_unter_lock", stoeren)
    assert satz.fit(satz.audit()) == 4
    gesperrt = False
    uebernommen, fehler = satz.stand(satz.ausgabe())
    assert uebernommen is None and fehler
    assert "unbekannt" in capsys.readouterr().out
    if fall == "fremder_write":
        assert satz.override.read_bytes() == fremd


def test_ungueltiger_altstand_bleibt_und_gilt_als_unveraendert(bestanden, capsys):
    satz = bestanden
    satz.override.write_bytes(b"{ kaputt")
    assert satz.fit(satz.audit()) == 1
    assert satz.override.read_bytes() == b"{ kaputt"
    assert satz.stand(satz.ausgabe())[0] is False
    assert "Nutzer-Override unveraendert" in capsys.readouterr().out


def test_fehlender_override_bleibt_nach_schreibfehler_als_unveraendert_gemeldet(
    bestanden, monkeypatch
):
    satz = bestanden
    satz.override.unlink()

    def voll(*_a):
        raise OSError("Datentraeger voll")

    monkeypatch.setattr(cp, "_schreibe_bytes_atomar", voll)
    assert satz.fit(satz.audit()) == 1
    assert not satz.override.exists()
    assert satz.stand(satz.ausgabe()) == (False, "Datentraeger voll")


def test_nicht_schreibbare_ausgabe_verschweigt_den_commit_nicht(
    bestanden, monkeypatch, capsys
):
    satz = bestanden

    def reload_kaputt():
        raise RuntimeError("Reload gestoert")

    def kaputt(*_a):
        raise PermissionError("Ausgabe gesperrt")

    monkeypatch.setattr(cp, "_lade_stabile_praeferenzen_unter_lock", reload_kaputt)
    monkeypatch.setattr(rt, "_schreibe_json_atomar", kaputt)
    assert satz.fit(satz.audit()) == 3
    text = capsys.readouterr().out
    assert "stehen in" in text and "Ausgabe gesperrt" in text


def test_unlesbarer_vorstand_wird_nicht_als_eigener_commit_gemeldet(bestanden, monkeypatch, capsys):
    """Die Gewichte stammen vom ersten Fit; der zweite schreibt nachweislich nichts."""
    satz = bestanden
    assert satz.fit(satz.audit()) == 0
    report = satz.audit()
    lesen, aufrufe = rt._lies_dateistand, []

    def erst_gesperrt(pfad):
        aufrufe.append(pfad)
        if len(aufrufe) == 1:
            raise PermissionError("gesperrt")
        return lesen(pfad)

    def kein_commit(*_a, **_k):
        raise TimeoutError("kein Commit")

    monkeypatch.setattr(rt, "_lies_dateistand", erst_gesperrt)
    monkeypatch.setattr(cp, "_schreibe_bytes_atomar", kein_commit)
    capsys.readouterr()
    assert satz.fit(report) == 4
    assert _ausgabe_des_zweiten_fits(satz) is not None
    assert satz.stand(_ausgabe_des_zweiten_fits(satz)) == (None, "kein Commit")
    assert "unbekannt" in capsys.readouterr().out
