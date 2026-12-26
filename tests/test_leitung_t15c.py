"""Feste Zielenergie überschreibt nur die Wirkung der Richtungswahl."""
import pytest

from hpg_core import playlist as pl
from hpg_core.verified_playlist import generate_verified_set
from tests.test_pair_candidates import _grid, _track_mit_kandidaten, _voll


def _pool(genre="Psytrance"):
    tracks = []
    for energy in (30, 70, 90):
        track = _track_mit_kandidaten(
            f"synthetic-{energy}.mp3",
            outs=[_voll(round(6 * _grid(), 3), energy_lokal=60)],
            ins=[_voll(round(3 * _grid(), 3), energy_lokal=70)],
        )
        track.energy = energy
        track.detected_genre = genre
        tracks.append(track)
    return tracks


@pytest.mark.parametrize("target,expected", [(0, 30), (70, 70), (80, 70), (100, 90)])
def test_fixed_target_live_start_and_restored_direction(target, expected):
    tracks = _pool()
    for direction in ("Auto", "Build Up", "Cool Down", "Maintain"):
        live = []
        order = pl._sort_context_flow(
            tracks, 2, target_energy=target, energy_direction=direction, order_progress=live.append
        )
        assert live[0][0].energy == order[0].energy == expected
    assert pl._sort_context_flow(tracks, 2, target_energy=None, energy_direction="Cool Down")[0].energy == 90


@pytest.mark.parametrize("size", [2, 3])
def test_direct_sort_passes_neutral_direction_to_every_pair(monkeypatch, size):
    directions = []

    def score(a, b, tolerance, **options):
        directions.append(options["energy_direction"])
        return 90

    monkeypatch.setattr(pl, "calculate_transition_objective", score)
    pl._sort_context_flow(_pool()[:size], 2, target_energy=70, energy_direction="down")
    assert set(directions) == {"Auto"}


@pytest.mark.parametrize("genre", ["Psytrance", "Techno"])
@pytest.mark.parametrize("mode", ["Context Flow", "Emotional Journey"])
def test_fixed_target_selection_generation_and_replacement(genre, mode):
    tracks = _pool(genre)
    reference = None
    for direction, peak in (("Auto", 40), ("Build Up", 80), ("Cool Down", 40), ("Maintain", 80)):
        params = dict(target_energy=70, energy_direction=direction, peak_position=peak)
        context = pl.resolve_run_scoring_context(mode, params)
        assert context["energy_direction"] == "Auto"
        # Auch explizit gelieferte ältere Snapshots bleiben als Eingabe unverändert.
        supplied = dict(context, energy_direction=direction)
        raw = pl._complete_run_scoring_context(mode, params, supplied)
        assert raw["energy_direction"] == direction
        selection = pl.calculate_enhanced_compatibility(
            *tracks[:2], 2, candidate_choice_snapshot={}, **raw
        )
        result = pl.generate_playlist_result(
            tracks, mode, 2, params, supplied, candidate_choice_snapshot={}
        )
        verified = generate_verified_set(
            tracks, 3, 2, raw, {}, None, mode="Context Flow",
            preferred=result.tracks, render_audio=False,
        )
        assert params["energy_direction"] == supplied["energy_direction"] == direction
        assert selection.energy_flow == pytest.approx(0.9)
        for current in (result, verified):
            assert current.scoring_context_dict()["energy_direction"] == "Auto"
            assert current.tracks[0].energy == 70
            assert current.all_transitions_planned
            assert [m.energy_flow for m in current.metrics] == pytest.approx([0.9, 0.9])
        observed = (result.tracks, result.metrics, verified.tracks, verified.metrics)
        if reference is None:
            reference = observed
        assert observed == reference


def test_partial_context_can_switch_target_off():
    params = dict(target_energy=70, energy_direction="Cool Down")
    result = pl.generate_playlist_result(
        _pool(), "Context Flow", advanced_params=params,
        scoring_context={"target_energy": None}, candidate_choice_snapshot={},
    )
    assert result.tracks[0].energy == 90
    assert result.scoring_context_dict()["energy_direction"] == "Cool Down"
    assert params == dict(target_energy=70, energy_direction="Cool Down")


def test_worker_shortlist_uses_fixed_target_without_mutating_settings(monkeypatch):
    from hpg_core.app_workers import PlaylistGenerationWorker
    from hpg_core import playlist_selection

    # Stabiler erster Zug, danach die reale Vorauswahl und Paarbewertung.
    monkeypatch.setattr(playlist_selection.random.SystemRandom, "choices",
                        lambda self, population, **kwargs: [population[0]])
    params = dict(target_energy=70, energy_direction="Cool Down")
    worker = PlaylistGenerationWorker(
        _pool(), mode="Context Flow", bpm_tolerance=2, advanced_params=params,
        scoring_context=pl.resolve_run_scoring_context("Context Flow", params),
        candidate_choice_snapshot={}, selection_length=2,
    )
    results, errors = [], []
    worker.generation_done.connect(results.append)
    worker.generation_failed.connect(errors.append)
    worker.run()
    assert not errors
    assert len(results) == 1
    assert len(results[0].tracks) == 2
    assert results[0].metrics[0].energy_flow == pytest.approx(0.9)
    assert worker.advanced_params["energy_direction"] == "Cool Down"
