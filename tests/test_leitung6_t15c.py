"""Eine veraltete Wahl darf das normale Kandidatenfeld nicht erweitern."""
import pytest

from hpg_core import pair_candidates as pc
from tests.test_pair_candidates import _grid, _track_mit_kandidaten, _voll


@pytest.fixture
def pair(monkeypatch):
    monkeypatch.setattr(pc.candidate_choices, "hole", lambda *args: pytest.fail("Live-Wahl"))
    y, x, z = [round(n * _grid(), 3) for n in (3, 5, 6)]
    a = _track_mit_kandidaten("a.mp3", outs=[_voll(x), _voll(z)])
    b = _track_mit_kandidaten("b.mp3", ins=[_voll(y)])
    for track in (a, b):
        track.phrases = [dict(start_s=0., end_s=track.duration, label="Chorus", mood=1)]
        track.phrase_grid = [0., y, x, z]
        track.beatgrid_source = "rekordbox"
    return a, b


def _rank(pair, choice, **options):
    return pc.rank_pair_candidates(*pair, schema_rang=[], wahl=choice, **options)


def _choice(pair, bars):
    options = _rank(pair, {}, render_reserve=True)
    candidate = [p for p in options if p.blend_bars == bars][-1]
    return dict(t_out=candidate.t_out, t_in=candidate.t_in, blend_bars=bars,
                version=2, bpm_a=pair[0].bpm, bpm_b=pair[1].bpm,
                overlap_sec=candidate.overlap_sec)


@pytest.mark.parametrize("field", ["bpm_a", "bpm_b", "overlap_sec"])
@pytest.mark.parametrize("bars,options", [
    (8, {}), (8, dict(exhaustive=True)), (8, dict(render_reserve=True)),
    (8, dict(render_reserve=True, max_combinations=1)), (16, dict(max_combinations=1)),
])
def test_invalid_choice_has_exact_normal_ranking(pair, field, bars, options):
    choice = _choice(pair, bars)
    choice[field] += 1
    normal = _rank(pair, {}, **options)
    if options.get("max_combinations"):
        assert choice["t_out"] not in {p.t_out for p in normal}
    actual = _rank(pair, choice, **options)
    def signature(items):
        return [(p.rang, p.t_out, p.t_in, p.blend_bars, p.overlap_sec, p.score) for p in items]
    assert signature(actual) == signature(normal)
    assert {p.flags["gespeicherte_wahl_grund"] for p in actual} == {field + "_abweichung"}
    assert all(p.flags["gespeicherte_wahl_ungueltig"] and not p.flags["gespeicherte_wahl"]
               for p in actual)


@pytest.mark.parametrize("legacy", [True, False])
def test_valid_short_choice_survives_limit(pair, legacy):
    choice = _choice(pair, 8)
    if legacy:
        choice = {k: choice[k] for k in ("t_out", "t_in", "blend_bars")}
    best = _rank(pair, choice, max_combinations=1)[0]
    assert (best.t_out, best.t_in, best.blend_bars) == (choice["t_out"], choice["t_in"], 8)
    assert best.flags["gespeicherte_wahl"] and not best.flags["gespeicherte_wahl_ungueltig"]


def test_invalid_short_only_returns_original_rejection(pair):
    choice = _choice(pair, 8)
    pair[1].duration = choice["t_in"] + choice["overlap_sec"] + 1
    assert _rank(pair, choice)[0].flags["gespeicherte_wahl"]
    expected, reasons = [], []
    assert _rank(pair, {}, rejection_reasons=expected) == []
    del choice["overlap_sec"]
    assert _rank(pair, choice, rejection_reasons=reasons) == []
    assert reasons == expected and reasons
