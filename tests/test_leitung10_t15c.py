"""Eingebettete Wahlversion unabhängig vom HPG-Setformat auswerten."""
from dataclasses import replace

import pytest

from hpg_core import candidate_choices as cc, pair_candidates as pc
from hpg_core.playlist import rebuild_result_for_order
from hpg_core.playlist_results import _freeze_choice_snapshot
from hpg_core.saved_set import load_result, save_result
from tests.test_reparatur_auswahl import titles
from tests.test_transition_repair import make_set


@pytest.fixture
def base(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Keine globale Wahl lesen oder schreiben")

    for name in ("hole", "snapshot", "merke"):
        monkeypatch.setattr(cc, name, forbidden)
    tracks = titles(126, 126)
    for track in tracks:
        track.bar_position_status = "audio_estimate"
        track.beatgrid_max_phase_error_ms = 1.0
        track.analysis_mode = "librosa_full_or_tail"
        for point in track.mix_in_candidates + track.mix_out_candidates:
            point.provenance = "synthetic"
            point.confidence = 1.0
            point.timbre_fingerprint_lokal = [1.0] * 13
        for section in track.sections:
            for side in ("start", "end"):
                section[side + "_bar"] = round(section[side + "_time"] * track.bpm / 240)
    return make_set(*tracks)


@pytest.mark.parametrize("form,valid", [
    ("legacy", True), ("v2", True), ("v3", False), ("v1", False),
    ("unversioned", False), ("partial", False), ("incomplete_v2", False),
])
def test_rebuild_loaded_set_preserves_raw_choice_and_checks_version(base, tmp_path, form, valid):
    edge = base.boundaries[0]
    other = next(c for c in edge.snapshots if c != edge.selected)
    choice = dict(t_out=other.t_out, t_in=other.t_in, blend_bars=other.blend_bars,
                  zeit="2026-12-26T08:00:00", extra="ok")
    if form != "legacy":
        choice.update(bpm_a=126., bpm_b=126., overlap_sec=other.overlap_sec)
    if form in ("v1", "v2", "v3"):
        choice["version"] = int(form[1])
    elif form == "partial":
        del choice["bpm_a"], choice["overlap_sec"]
    elif form == "incomplete_v2":
        choice["version"] = 2
        del choice["overlap_sec"]

    raw = {cc.schluessel(*(t.filePath for t in base.tracks)): choice}
    path = tmp_path / "portable.hpgset"
    save_result(path, replace(base, candidate_choice_snapshot=_freeze_choice_snapshot(raw)))
    before = path.read_bytes()
    loaded = load_result(path)
    assert loaded.recommendations == base.recommendations
    ids = [o.occurrence_id for o in loaded.occurrences]
    normal = rebuild_result_for_order(loaded, ids, {})
    result = rebuild_result_for_order(loaded, ids)
    assert loaded.candidate_choice_snapshot_dict() == result.candidate_choice_snapshot_dict() == raw
    assert path.read_bytes() == before
    assert result.path_stats.saved_present == 1
    assert result.path_stats.saved_honored == int(valid)
    current = result.boundaries[0]
    flags = dict(current.selected.flags)
    assert flags["gespeicherte_wahl"] is valid
    if valid:
        assert current.selected.t_out == other.t_out
        assert current.selected.t_in == other.t_in
        assert current.selected.blend_bars == other.blend_bars
    else:
        assert flags["gespeicherte_wahl_grund"] == "audit_snapshot_ungueltig"
        assert current.recommendation.plan == normal.recommendations[0].plan
        assert [c.key for c in current.snapshots] == [c.key for c in normal.boundaries[0].snapshots]


@pytest.mark.parametrize("audit", [{"version": 3}, {"bpm_a": 127.}, {"version": 2}])
def test_invalid_version_never_reaches_preserve_choice(base, monkeypatch, audit):
    build = pc.build_pair_candidates
    seen = []

    def capture(*args, **kwargs):
        seen.append(kwargs.get("preserve_choice"))
        return build(*args, **kwargs)

    monkeypatch.setattr(pc, "build_pair_candidates", capture)
    selected = base.boundaries[0].selected
    choice = dict(t_out=selected.t_out, t_in=selected.t_in, blend_bars=8, **audit)
    pc.rank_pair_candidates(*base.tracks, wahl=choice, schema_rang=[])
    assert seen == [None]
