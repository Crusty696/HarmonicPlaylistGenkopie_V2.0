"""Strategieparameter bis zum fertigen Plan, ohne Ersatz der Paarbewertung."""
import pytest

from hpg_core.playlist import generate_playlist_result
from tests.test_pair_candidates import _grid, _track_mit_kandidaten, _voll


def _track(name, energy, genre="Techno", incoming="8A"):
    track = _track_mit_kandidaten(
        name + ".mp3", outs=[_voll(round(6 * _grid(), 3))],
        ins=[_voll(round(3 * _grid(), 3), camelot_lokal=incoming)],
    )
    track.detected_genre = genre
    track.energy = energy
    track.keyNote, track.keyMode = "A", "Minor"
    return track


@pytest.mark.parametrize("mode", ["Harmonic Flow", "Context Flow"])
@pytest.mark.parametrize("incoming,default", [("12A", 70), ("3A", 65)])
def test_local_experimental_key_reaches_published_plan(mode, incoming, default):
    def result(strictness, enabled):
        a, b = _track("a", 55), _track("b", 65, incoming=incoming)
        # Nur A -> B ist planbar. Globale Tonarten sind absichtlich gleich.
        a.mix_in_candidates = []
        b.mix_out_candidates = []
        run = generate_playlist_result(
            [b, a], mode, advanced_params=dict(harmonic_strictness=strictness,
                                               allow_experimental=enabled),
            candidate_choice_snapshot={},
        )
        assert run.tracks == (a, b) and run.all_transitions_planned
        assert a.camelotCode == b.camelotCode == "8A"
        assert run.recommendations[0].plan is not None
        return run.metrics[0].harmonic_score, run.recommendations[0].compatibility_score

    loose = result(1, True)
    standard = result(7, True)
    strict = [result(level, True) for level in (8, 9, 10)]
    off = result(7, False)
    assert loose == standard
    assert standard[0] == default
    assert standard[0] > strict[0][0] > strict[1][0] > strict[2][0] > off[0]
    assert standard[1] > strict[2][1] > off[1]


def _order(mode, **params):
    tracks = [_track("start", 50), _track("near", 56, "Deep House"), _track("related", 80)]
    result = generate_playlist_result(tracks, mode, advanced_params=params,
                                      candidate_choice_snapshot={})
    assert result.all_transitions_planned
    return tuple(t.energy for t in result.tracks)


def test_context_genre_bonus_competes_with_target_inside_techno_world():
    # Deep House liegt näher am Ziel. Der zweite Techno-Titel passt stilistisch besser.
    def order(mixing, weight):
        return _order("Context Flow", target_energy=50, genre_mixing=mixing, genre_weight=weight)

    assert order(False, 1.0) == order(True, 0.0) == (50, 56, 80)
    assert order(True, 1.0) == (50, 80, 56)


@pytest.mark.parametrize("target,expected", [(56, (60, 50, 70)), (64, (60, 70, 50))])
def test_target_changes_followup_after_identical_start(target, expected):
    # Gleiche lokale Werte und gleiches Genre isolieren den Zielbonus nach dem Start.
    tracks = [_track(str(level), level) for level in (50, 60, 70)]
    result = generate_playlist_result(
        tracks, "Context Flow", advanced_params=dict(target_energy=target, genre_mixing=False),
        candidate_choice_snapshot={},
    )
    assert result.all_transitions_planned
    assert tuple(t.energy for t in result.tracks) == expected


def test_harmonic_flow_ignores_inactive_context_controls():
    assert _order("Harmonic Flow") == _order(
        "Harmonic Flow", target_energy=80, energy_direction="Cool Down",
        peak_position=80, genre_mixing=True, genre_weight=1.0,
    ) == _order("Harmonic Flow", target_energy=0, genre_mixing=False, genre_weight=0.0)
