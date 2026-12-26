import os

import pytest

from hpg_core import candidate_preferences as cp, hearing_calibration as calibration


@pytest.fixture
def proposal(tmp_path, monkeypatch):
    # Nur Exportziel und Nachkontrolle testen, unabhängig von Änderungen am Build-Digest.
    monkeypatch.setattr(calibration, "validate_proposal", lambda proposal: None)
    monkeypatch.setattr(calibration, "verify_binding", lambda binding: None)
    monkeypatch.setenv("HPG_CANDIDATE_PREFERENCES_FILE", str(tmp_path / "live.json"))
    return {
        "binding": {"mode": "kandidaten", "set_path": str(tmp_path / "set"),
                    "sources": {}, "cache_path": str(tmp_path / "cache.db")},
        "fit_status": "passed", "audit_passed": True, "diagnose": {},
        "gate_updates": {"Psytrance": {key: 0.1 for key in cp.GEWICHT_SCHLUESSEL}},
    }


@pytest.mark.skipif(os.name != "nt", reason="Windows-Pfadvergleich")
@pytest.mark.parametrize("name", ["LIVE.JSON", "CACHE.DB", "CHOICES.JSON", "TOLERANCES.JSON"])
def test_export_sperrt_windows_praefixe(proposal, tmp_path, monkeypatch, name):
    monkeypatch.setenv("HPG_CANDIDATE_CHOICES_FILE", str(tmp_path / "choices.json"))
    monkeypatch.setenv("HPG_TOLERANCES_FILE", str(tmp_path / "tolerances.json"))
    target = tmp_path / (name + ".bak.json")
    with pytest.raises(ValueError, match="Geschuetzte Praeferenz-/Cache-Datei"):
        calibration.export_proposal(proposal, target)
    assert not target.exists()
    assert not list(tmp_path.glob(".hpg-report-*.tmp"))


@pytest.mark.parametrize("raw", [
    b"[]", b"null", b"42", b'{"Psytrance":[]}', b'{"Psytrance":null}', b'{"Psytrance":42}',
    b"{}", b"{",
])
def test_apply_meldet_unbrauchbare_praeferenzen(proposal, monkeypatch, raw):
    override = cp.override_path()
    override.write_bytes(raw)

    def failed_merge(*args, **kwargs):
        raise ValueError("Merge abgelehnt")

    monkeypatch.setattr(cp, "merge_user_preferences_atomically", failed_merge)
    result = calibration.apply_proposal(proposal)
    assert result == {"persisted": False, "effective_reload": False,
                      "error": "Merge abgelehnt", "path": str(override)}
    assert override.read_bytes() == raw
