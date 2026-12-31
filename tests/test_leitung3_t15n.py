"""Anzahl der Audio-Nachweise unabhängig von der Messbarkeit der Quellen."""
from dataclasses import replace

import pytest

from hpg_core import verified_playlist as verified
from tests.fixtures.track_factories import make_track
from tests.test_transition_repair import fake_render_session, make_set


@pytest.fixture
def result(tmp_path, monkeypatch):
    monkeypatch.setenv("HPG_TOLERANCES_FILE", str(tmp_path / "tolerances.json"))
    return make_set(*(make_track(filePath=str(tmp_path / f"{name}.wav"), fileName=name, title=name, bpm=126.)
                      for name in "ABC"))


def unknown():
    return {"source_state_before": (None, None), "source_state_after": (None, None),
            "source_proof_status": "unconfirmed"}


@pytest.mark.parametrize("count", [0, 1, 3])
def test_reject_wrong_proof_count(result, count):
    with pytest.raises(ValueError, match="Anzahl"):
        verified._assert_current_observations(result, [unknown() for _ in range(count)])


@pytest.mark.parametrize("field", ["boundaries", "recommendations"])
@pytest.mark.parametrize("delta", [-1, 1])
def test_reject_wrong_result_count(result, field, delta):
    values = getattr(result, field)
    broken = replace(result, **{field: values[:-1] if delta < 0 else values + values[:1]})
    with pytest.raises(ValueError, match="Anzahl"):
        verified._assert_current_observations(broken, [unknown(), unknown()])


def test_unchanged_prefix_and_unknown_source_are_allowed(result):
    verified._assert_current_observations(result, [{}, unknown()])
    verified._assert_current_observations(make_set(result.tracks[0]), [])


def test_generation_rejects_inconsistent_proof_count(result, monkeypatch):
    fake_render_session(monkeypatch, audible=True)
    offer = verified.offer_candidates

    def truncate(final, ranked):
        offered = offer(final, ranked)
        return replace(offered, tracks=offered.tracks[:-1])

    monkeypatch.setattr(verified, "offer_candidates", truncate)
    diagnostics = []
    with pytest.raises(ValueError, match="Anzahl"):
        verified.generate_verified_set(
            result.tracks, 3, result.bpm_tolerance, result.scoring_context_dict(), {}, None,
            render_audio=True, audio_diagnostics=diagnostics)
    assert not diagnostics
