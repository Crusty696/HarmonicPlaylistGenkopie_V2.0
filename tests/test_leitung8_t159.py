"""Alte Quellsätze bleiben bewertbar, der anschließende Replay-Audit bleibt strikt."""
import json

import pytest

from hpg_core.hearing_calibration import compute_proposal
from hpg_core.hearing_ratings import load_session, save_rating
from tests.test_hearing_ram_calibration import ram_set
from tools import audit_candidate_set as audit, rate_transitions as rate


@pytest.mark.parametrize("wechsel,grund", [
    ("build", "Algorithmus-/Build-Digest"),
    ("version", "app_version"),
])
def test_altbestand_nach_neuer_note_vor_replay_abgewiesen(ram_set, monkeypatch, wechsel, grund):
    root, cache, operation, renders, _ = ram_set
    vorher = {p.name: p.read_bytes() for p in root.iterdir()}
    manifest = json.loads(vorher[rate.KANDIDATEN_MANIFEST_NAME])
    # Nur die laufende Installation wechselt. Das gebundene Manifest bleibt unverändert.
    if wechsel == "build":
        build = dict(manifest["algorithm_build"])
        build["sha256"] = "0" * 64
        assert build != manifest["algorithm_build"]
        monkeypatch.setattr(audit, "_algorithm_build_fingerprint", lambda: build)
        monkeypatch.setattr(rate, "_algorithm_build_fingerprint", lambda: build)
    else:
        monkeypatch.setattr(audit, "APP_VERSION", manifest["app_version"] + ".1")

    clip = load_session(root)["groups"][0]["clips"][0]
    assert clip["ratings"]["note"] == "4"
    save_rating(root, "/note", {"pair_id": clip["pair_id"], "clip_id": clip["clip_id"],
                                "dimension": "note", "note": 5})
    nachher = {p.name: p.read_bytes() for p in root.iterdir()}
    assert nachher["bewertung.csv"] != vorher["bewertung.csv"]
    assert nachher == {**vorher, "bewertung.csv": nachher["bewertung.csv"]}

    with pytest.raises(audit.AuditError, match=grund):
        compute_proposal(root, cache, operation_root=operation, operation_id="8" * 32, fit=False)

    assert renders == []
    assert not (operation / "child_preferences.json").exists()
    assert {p.name: p.read_bytes() for p in root.iterdir()} == nachher
    erneut = load_session(root)["groups"][0]["clips"][0]
    assert erneut["ratings"]["note"] == "5"
    assert erneut["gewaehlt"] == clip["gewaehlt"] == "1"
