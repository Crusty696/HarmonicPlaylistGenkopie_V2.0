"""Quellraster ohne Audioladen oder Wiedergabe."""

import pytest

from hpg_core.transition_renderer import _half_double_relation, _source_grid_b
from hpg_core.transition_spec import TransitionClipSpec, validate_transition_clip_spec


@pytest.mark.parametrize("a,b,expected", [
    (140, 120, 2.0),  # begrenzter Stretch
    (125, 120, 2.0),  # auch ohne erfolgreichen Stretch
    (120.04, 120, 2.0),
    (140, 70, 240 / 70),
    (70, 140, 480 / 140),
    (70, 142, 480 / 142),
    (140, 0, 240 / 140),
])
def test_source_grid_follows_original_bars(a, b, expected):
    relation = _half_double_relation(a, b)
    output_grid = 240 / a * (2 if relation == "half" else 1)
    grid = _source_grid_b(240 / b if b else 0, relation, output_grid)
    assert grid == pytest.approx(expected)


@pytest.mark.parametrize("field", [
    "mix_in_sec", "pre_roll_sec", "post_roll_sec", "bpm_a", "bpm_b",
    "tempo_ratio", "bass_swap_fraction", "lufs_b",
])
def test_out_of_range_integer_has_field_error_before_audio(field):
    spec = TransitionClipSpec("a", "b", 20., 10., 8., transition_type="bass_swap")
    setattr(spec, field, 10 ** 400)
    with pytest.raises(ValueError, match=field):
        validate_transition_clip_spec(spec)
