"""Die Mixkarte muss trotz verschiedener Quellranglisten genau einen Plan markieren."""
from dataclasses import replace

import pytest

from hpg_core import candidate_choices, verified_playlist as verified
from hpg_core.playlist import _build_generation_result
from tests.test_collection_main_integration import window
from tests.test_leitung8_t15r import _vier_titel
from tests.test_leitung11_t15h import _check_rows


@pytest.mark.parametrize("saved_long", [False, True])
def test_repair_after_short_reserve_has_one_checked_row(
    window, qtbot, tmp_path, monkeypatch, saved_long
):
    base, choices = _vier_titel(tmp_path, "bpm_a")
    b, c = base.tracks[1:3]
    key = candidate_choices.schluessel(b.filePath, c.filePath)
    if saved_long:
        choices[key].update(bpm_a=b.bpm, blend_bars=32, overlap_sec=32 * 240 / b.bpm)
    else:
        del choices[key]
    short = next(item for item in verified._rank_fixed_boundaries(
        base.occurrences[1:3], base.bpm_tolerance, base.scoring_context_dict(), choices,
        None, exhaustive=True, render_reserve=True,
    )[0][0] if item.blend_bars == 8)
    # Zustand nach einer manuellen Wahl neben einer aktiven Kurzreserve.
    original = _build_generation_result(
        run_id=base.run_id, mode=base.mode, occurrences=base.occurrences,
        input_tracks=4, invalid_bpm_excluded=0, bpm_tolerance=base.bpm_tolerance,
        context=base.scoring_context_dict(), choice_snapshot=choices, preferred={1: short},
    )
    assert original.boundaries[1].selected.rang == 3
    before = []
    offer = verified.offer_candidates

    def observe(result, ranked):
        before.append(result)
        return offer(result, ranked)

    monkeypatch.setattr(verified, "offer_candidates", observe)
    repaired = verified.propose_transition_repair(original, 2, "reorder", [], verify_audio=False)
    assert repaired.tracks == original.tracks
    edge = repaired.boundaries[1]
    assert edge.selected.blend_bars == 8
    assert [c.blend_bars for c in edge.snapshots] == ([32, 16, 8] if saved_long else [16, 32, 8])
    window._publish_with_settings(repaired, {"verify_audio": False})
    window.show()
    _check_rows(window, 1, qtbot)
    assert repaired.candidate_choice_snapshot_dict() == choices
    assert repaired.path_stats == before[-1].path_stats
    for old, new in zip(before[-1].boundaries, repaired.boundaries, strict=True):
        assert old.recommendation.plan == new.recommendation.plan
        assert new.selected.key == old.selected.key == new.recommendation.active_candidate_key
        assert replace(new.selected, rang=old.selected.rang) == old.selected
        assert new.selected in new.snapshots == new.recommendation.candidates


@pytest.mark.parametrize("collision", [False, True])
def test_offer_preserves_rank_gaps_and_candidate_keys(tmp_path, collision):
    base, _ = _vier_titel(tmp_path, "bpm_a")
    edge = base.boundaries[1]
    other = next(c for c in edge.snapshots if c != edge.selected)
    alternative = replace(other, rang=7)
    chosen = replace(edge.selected, rang=7 if collision else 3)
    edges = list(base.boundaries)
    edges[1] = replace(edge, selected=chosen)
    ranked = [e.snapshots for e in edges]
    ranked[1] = (replace(chosen, rang=3), alternative)
    current = verified.offer_candidates(replace(base, boundaries=tuple(edges)), ranked)
    offered = current.boundaries[1]
    assert [c.key for c in offered.snapshots] == [chosen.key, alternative.key]
    assert [c.rang for c in offered.snapshots] == [3, 7]
    assert offered.selected == offered.snapshots[0]
    assert chosen.rang == (7 if collision else 3)


def test_active_plan_missing_from_offers_gets_free_rank_after_last(tmp_path):
    base, _ = _vier_titel(tmp_path, "bpm_a")
    edge = base.boundaries[1]
    other = next(c for c in edge.snapshots if c != edge.selected)
    ranked = [e.snapshots for e in base.boundaries]
    ranked[1] = (replace(other, rang=edge.selected.rang),)
    result = verified.offer_candidates(base, ranked)
    updated = result.boundaries[1]
    assert updated.snapshots == (*ranked[1], updated.selected)
    assert updated.selected == replace(edge.selected, rang=edge.selected.rang + 1)
    assert updated.recommendation.active_candidate_key == edge.selected.key
    assert updated.recommendation.plan == edge.recommendation.plan
    assert updated.recommendation.candidates == updated.snapshots
