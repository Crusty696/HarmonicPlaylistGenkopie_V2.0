"""Basswarnungen an den exakten Grenzen der gemessenen Sektionen."""
from copy import deepcopy
from math import inf, nextafter
from types import SimpleNamespace

import pytest

from hpg_core.dj_brain import _assess_transition_risks, section_dict_at_time
from hpg_core.mix_candidates import _section_at
from hpg_core.playlist import _handoff_pair_point_risks
from tests.fixtures.track_factories import make_track


@pytest.mark.parametrize("path", ["dj", "notes", "objects"])
@pytest.mark.parametrize("incoming", [False, True])
@pytest.mark.parametrize("before,after", [(90, 20), (20, 90)])
@pytest.mark.parametrize("point", [0, nextafter(64, -inf), 64, nextafter(64, inf), 128])
def test_bass_at_section_boundary(path, incoming, before, after, point):
    a, b = make_track(), make_track()
    changing, constant = (b, a) if incoming else (a, b)
    changing.avg_bass = 10
    changing.sections = [
        dict(start_time=0, end_time=64, avg_bass=before),
        dict(start_time=64, end_time=128, avg_bass=after),
    ]
    constant.sections = [dict(start_time=0, end_time=128, avg_bass=70)]
    expected = _section_at(changing.sections, point)
    assert expected is section_dict_at_time(changing, point)
    collision = expected["avg_bass"] > 60
    if path == "objects":
        changing.sections = [SimpleNamespace(**s) for s in changing.sections]
    original = deepcopy((a.sections, b.sections))
    out_time, in_time = (16, point) if incoming else (point, 16)
    if path == "dj":
        risks = _assess_transition_risks(a, b, 1.0, out_time, in_time)
        assert any("dominanten Bass" in r for r in risks) == (incoming and collision)
    else:
        rec = SimpleNamespace(risk_notes=["Bass-Kollision droht! alt", "Tempo"])
        notes = _handoff_pair_point_risks(
            rec, a, b, out_time, in_time, ["! Bass-Kollision droht! alt", "Tempo"]
        )
        risks = rec.risk_notes
        assert notes == ["Tempo"] + [f"! {r}" for r in risks if r != "Tempo"]
        assert "Tempo" in risks
    assert sum(r.startswith("Bass-Kollision droht!") for r in risks) == int(collision)
    assert (a.sections, b.sections) == original
