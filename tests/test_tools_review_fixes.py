"""Regressionstests fuer die Randbereichs-Fixes aus .team/pruef-rand.md."""
from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_rate_transitions_transition_ratings_as_candidate_rows_uses_re(tmp_path):
    from hpg_core.hearing_ratings import TRANSITION_RATINGS_FORMAT
    from tools.rate_transitions import (
        KANDIDATEN_TEILWERTE,
        transition_ratings_as_candidate_rows,
    )

    components = {name: 0.5 for name in KANDIDATEN_TEILWERTE}
    candidate = {
        "rank": 1,
        "t_out": 120.0,
        "t_in": 16.0,
        "blend_bars": 8,
        "score": 0.8,
        "components": components,
        "deep_features": None,
    }
    candidates = [candidate]
    scoring_context = {"strategy": "Harmonic Flow"}
    set_id = hashlib.sha256(
        json.dumps(
            {
                "from_file_identity": "id-a",
                "to_file_identity": "id-b",
                "from_genre": "Techno",
                "to_genre": "Techno",
                "from_bpm": 128.0,
                "to_bpm": 128.0,
                "scoring_context": scoring_context,
                "candidates": candidates,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    ratings_path = tmp_path / "transition_ratings.json"
    ratings_path.write_text(
        json.dumps(
            {
                "format": TRANSITION_RATINGS_FORMAT,
                "ratings": {
                    "r1": {
                        "note": 4,
                        "source": {
                            "from_path": "a.wav",
                            "to_path": "b.wav",
                            "from_file_identity": "id-a",
                            "to_file_identity": "id-b",
                            "from_genre": "Techno",
                            "to_genre": "Techno",
                            "from_bpm": 128.0,
                            "to_bpm": 128.0,
                            "scoring_context": scoring_context,
                            "candidate_set_id": set_id,
                            "candidate_set": candidates,
                            "candidate_snapshot": dict(candidate),
                            "render_spec": {
                                "track_a_path": "a.wav",
                                "track_b_path": "b.wav",
                                "mix_out_sec": 120.0,
                                "mix_in_sec": 16.0,
                            },
                            "preview_sha256": "a" * 64,
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    feature_rows, rating_rows, counts = transition_ratings_as_candidate_rows(ratings_path)

    assert len(feature_rows) == 1
    assert len(rating_rows) == 1
    assert counts["complete_candidate_sets"] == 1

    # Die App bindet ihre Einträge an den gesamten Quellinhalt.
    from hpg_core.transition_index import rated_candidate_count
    document = json.loads(ratings_path.read_text(encoding="utf-8"))
    record = document["ratings"].pop("r1")
    source = record["source"]
    canonical = json.dumps(source, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False).encode("utf-8")
    key = "transition:" + hashlib.sha256(canonical).hexdigest()
    document["ratings"][key] = record
    for expected in (1, 0):
        ratings_path.write_text(json.dumps(document), encoding="utf-8")
        rows, notes, stats = transition_ratings_as_candidate_rows(ratings_path)
        assert len(rows) == len(notes) == stats["complete_candidate_sets"] == expected
        assert rated_candidate_count(document["ratings"], set_id, candidates) == expected
        source["preview_sha256"] = "b" * 64


def test_build_bat_does_not_link_rejected_python_3120():
    content = (ROOT / "build.bat").read_text(encoding="utf-8")
    assert "python-3120" not in content
    assert "https://www.python.org/downloads/" in content
    assert "sys.version_info >= (3, 12, 1)" in content


def test_installer_workflow_compiles_hpg_core_subpackages_and_tools():
    content = (ROOT / ".github" / "workflows" / "test-installer.yml").read_text(encoding="utf-8")
    assert "python -m compileall -q main.py hpg_core tools" in content
    assert 'Get-ChildItem -Path "hpg_core" -Filter "*.py" -File' not in content
    assert "Get-ChildItem -Recurse" not in content


def test_validation_run_handles_none_plan_without_attribute_error(tmp_path, monkeypatch):
    import hpg_core.parallel_analyzer as pa
    import hpg_core.playlist as pl
    from tools import validation_run as vr

    def _track(name: str):
        return SimpleNamespace(
            filePath=str(tmp_path / name),
            title=name,
            bpm=128.0,
            camelotCode="8A",
            key_confidence=0.9,
            lufs=-8.5,
            first_downbeat=0.1,
            downbeat_confidence=0.8,
            detected_genre="Techno",
            mix_in_point=16.0,
            mix_out_point=180.0,
        )

    t1, t2 = _track("a.wav"), _track("b.wav")

    class _DummyAnalyzer:
        def analyze_files(self, files, progress_callback=None):
            return [t1, t2]

    out_dir = tmp_path / "out"
    monkeypatch.setattr(vr, "FOLDERS", {"Techno": str(tmp_path)})
    monkeypatch.setattr(vr, "OUT_DIR", str(out_dir))
    monkeypatch.setattr(vr, "OWN_DETECTION", False)
    monkeypatch.setattr(vr, "sample_folder", lambda _path, _n: [t1.filePath, t2.filePath])
    monkeypatch.setattr(pa, "ParallelAnalyzer", _DummyAnalyzer)
    monkeypatch.setattr(pl, "generate_playlist", lambda tracks, *_a, **_kw: list(tracks))
    monkeypatch.setattr(pl, "calculate_playlist_quality", lambda *_a, **_kw: {"overall": 0.8})
    monkeypatch.setattr(pl, "benchmark_algorithms", lambda *_a, **_kw: {"Context Flow": {"overall_score": 0.8}})
    monkeypatch.setattr(
        pl,
        "compute_transition_recommendations",
        lambda *_a, **_kw: [SimpleNamespace(plan=None, from_track=t1, to_track=t2, notes="")],
    )

    rc = vr.main()

    assert rc == 1
    report = json.loads((out_dir / "validation_report.json").read_text(encoding="utf-8"))
    assert any("kein TransitionPlan" in msg for msg in report["failures"])


def test_manual_test_handles_zero_bpm_none_anchor_and_phrase_unit_label(monkeypatch):
    from tools import manual_test as mt

    def _make_track(**overrides):
        base = dict(
            title="Test",
            fileName="test.wav",
            artist="Artist",
            bpm=120.0,
            keyNote="A",
            keyMode="Minor",
            camelotCode="8A",
            genre="Techno",
            detected_genre="Techno",
            energy=70.0,
            bass_intensity=65.0,
            duration=200.0,
            phrase_unit=8,
            phrase_anchor=0.0,
            mix_in_point=16.0,
            mix_out_point=160.0,
            sections=[],
        )
        base.update(overrides)
        return SimpleNamespace(**base)

    # 1) bpm <= 0 darf keinen ZeroDivisionError werfen
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    monkeypatch.setattr(mt, "analyze_track", lambda _p: _make_track(bpm=0.0))
    assert mt.dj_report("zero.wav") is False
    assert "Ungueltiger BPM-Wert" in buf.getvalue()

    # 2) phrase_anchor=None darf nicht still als 0.0 geprueft werden
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    monkeypatch.setattr(mt, "analyze_track", lambda _p: _make_track(phrase_anchor=None, mix_in_point=24.0))
    assert mt.dj_report("none_anchor.wav") is True
    out = buf.getvalue()
    assert "n/a (unbekannt)" in out
    assert "Phrasen-Anker unbekannt" in out
    assert "4-Bar-Grid" not in out

    early = _make_track(mix_in_point=0.25, phrase_anchor=0.25,
                        beatgrid_status="verified", mix_in_candidates=[{"t": 0.25}])
    monkeypatch.setattr(mt, "analyze_track", lambda _p: early)
    assert mt.dj_report("early.wav") is True
    assert "Frueher Phraseneinstieg" in buf.getvalue()
    early.mix_in_candidates = []
    assert mt.dj_report("unsupported.wav") is False

    # 3) Abweichung gegen phrase_unit (8 Bars = 16s bei 120 BPM) meldet 8-Bar-Phrase statt 4-Bar-Grid
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    monkeypatch.setattr(mt, "analyze_track", lambda _p: _make_track(phrase_anchor=0.0, mix_in_point=24.0))
    assert mt.dj_report("off_phrase.wav") is False
    out = buf.getvalue()
    assert "8-Bar-Phrase" in out
    assert "4-Bar-Grid" not in out


def test_e2e_kandidaten_app_has_no_stale_v42_cache_reference():
    content = (ROOT / "tools" / "e2e_kandidaten_app.py").read_text(encoding="utf-8")
    assert "v42" not in content.casefold()


def test_playlist_kandidaten_messen_handles_empty_candidates_and_none_plan():
    from tools import playlist_kandidaten_messen as pkm

    t1 = SimpleNamespace(sections=[], duration=200.0)
    t2 = SimpleNamespace(sections=[], duration=200.0)
    t3 = SimpleNamespace(sections=[], duration=200.0)
    rec_empty = SimpleNamespace(
        kandidat_aktiv=1,
        kandidaten=[],
        kandidat_konsistent=True,
        transition_type="pro_eq_swap",
        plan=None,
        from_track=t1,
        to_track=t2,
        compatibility_score=80.0,
    )
    rec_no_plan = SimpleNamespace(
        kandidat_aktiv=1,
        kandidaten=[{"out_a": {"schema": ["outro"]}, "in_b": {"schema": ["intro"]}, "overlap_sec": 16.0}],
        kandidat_konsistent=True,
        transition_type="bass_swap",
        plan=None,
        from_track=t2,
        to_track=t3,
        compatibility_score=85.0,
    )

    result = pkm.zusammenfassung([rec_empty, rec_no_plan], [t1, t2, t3], {"generierung_s": 0.1})

    assert result["paare_mit_kandidat"] == 2
    assert result["kette_neustarts"] == 1
    assert result["cue_gate_verletzungen"] == 0
    assert result["intro_outro_verletzungen"] == 0


def test_playlist_kandidaten_messen_restores_monkeypatch_in_messe(monkeypatch):
    from hpg_core import playlist as pl
    from tools import playlist_kandidaten_messen as pkm

    orig = pl._kandidaten_fuer_paar

    def _boom(*_a, **_kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(pl, "generate_playlist", _boom)
    with pytest.raises(RuntimeError, match="boom"):
        pkm.messe([], "Harmonic Flow", 2.0, ohne_kandidaten=True)
    assert pl._kandidaten_fuer_paar is orig

    monkeypatch.setattr(pl, "generate_playlist", lambda *_a, **_kw: [])
    monkeypatch.setattr(pl, "compute_adjacent_transition_metrics", lambda *_a, **_kw: [])
    monkeypatch.setattr(pl, "compute_transition_recommendations", lambda *_a, **_kw: [])
    pkm.messe([], "Harmonic Flow", 2.0, ohne_kandidaten=True)
    assert pl._kandidaten_fuer_paar is orig
