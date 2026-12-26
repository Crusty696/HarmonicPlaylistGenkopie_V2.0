"""Basshinweis nach echter Kandidatenwahl in beiden Empfehlungspfaden."""
from dataclasses import replace

import pytest

from hpg_core import candidate_choices
from hpg_core.dj_brain import calculate_paired_mix_points, section_dict_at_time
from hpg_core.pair_candidates import rank_pair_candidates
from hpg_core.playlist import compute_transition_recommendations, rebuild_result_for_order
from tests.fixtures.track_factories import make_track
from tests.test_transition_repair import make_set


@pytest.mark.parametrize("path", ["legacy", "snapshot"])
@pytest.mark.parametrize("early,late", [(90, 20), (20, 90), (90, 80)])
def test_bass_dominance_follows_selected_entry(tmp_path, early, late, path):
    a, b = [make_track(filePath=str(tmp_path / f"{name}.wav"), fileName=name,
                       title=name, bpm=128., phrase_unit=8, phrase_unit_source="configured")
            for name in ("A", "B")]
    for section in a.sections:
        section["avg_bass"] = 70
    intro, body, outro = b.sections
    b.sections = [
        dict(intro, avg_bass=20),
        dict(body, end_time=60., avg_bass=early),
        dict(body, start_time=60., avg_bass=late),
        dict(outro, avg_bass=20),
    ]
    # Zwei vollständige lokale Phrasenkandidaten, beide innerhalb des Hauptteils.
    b.mix_in_candidates = [replace(b.mix_in_candidates[0], t=t) for t in (45., 75.)]
    _, paired = calculate_paired_mix_points(a, b)
    assert paired == 45.
    options = rank_pair_candidates(a, b, bpm_tolerance=3., wahl={})
    assert {c.t_in for c in options} == {45., 75.}
    key = candidate_choices.schluessel(a.filePath, b.filePath)

    def select(entry):
        if path == "snapshot":
            base = make_set(a, b)
            option = next(c for c in base.boundaries[0].snapshots if c.t_in == entry)
            result = rebuild_result_for_order(
                base, [o.occurrence_id for o in base.occurrences], fixed_candidate=(0, option))
            rec, = result.recommendations
            assert rec.candidate_consistent and rec.active_candidate_key == option.key
            assert rec.plan.mix_in_b == entry
            return rec
        candidate = next(c for c in options if c.t_in == entry)
        choice = dict(t_out=candidate.t_out, t_in=entry, blend_bars=candidate.blend_bars)
        rec, = compute_transition_recommendations(
            [a, b], scoring_context={"candidate_choice_snapshot": {key: choice}})
        active, = [c for c in rec.kandidaten if c["rang"] == rec.kandidat_aktiv]
        assert rec.kandidat_konsistent and rec.kandidat_aktiv > 0
        assert rec.plan.mix_in_b == rec.dj_rec.adjusted_mix_in_b == active["t_in"] == entry
        return rec

    initial = select(paired)
    changed = select(75.)
    assert initial.plan.mix_in_b != changed.plan.mix_in_b
    for rec, bass in ((initial, early), (changed, late)):
        assert section_dict_at_time(b, rec.plan.mix_in_b)["avg_bass"] == bass
        assert rec.notes.count("Bass-Kollision droht!") == int(bass > 60)
        assert rec.notes.count("dominanten Bass") == int(bass > 80), rec.notes
        if path == "legacy":
            assert sum("dominanten Bass" in note for note in rec.dj_rec.risk_notes) == int(bass > 80)
