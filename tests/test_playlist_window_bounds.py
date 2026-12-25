"""Die Freigabe eines Sets muss auf beiden Quellzeitachsen stimmen."""
from types import SimpleNamespace

import pytest

from hpg_core.models import Track
from hpg_core.playlist_results import TransitionPlan
from hpg_core.verified_playlist import transitions_fit, weak_transition_count


@pytest.mark.parametrize("start,entry,length,ok", [
    (90., 89.75, 10., True),
    (90.2, 89.75, 10., False),
    (90., 90., 10., False),  # B wird mit 123/120 abgespielt
    (-1., 0., 10., False),
    (0., float("nan"), 10., False),
    (0., 0., 0., False),
    (0., 0., 65., False),
])
def test_final_plan_bounds(start, entry, length, ok):
    tracks = (Track("a", "a", duration=100., bpm=123.),
              Track("b", "b", duration=100., bpm=120.))
    plan = TransitionPlan(start, entry, start, start + length, length, "blend")
    rec = SimpleNamespace(plan=plan, compatibility_score=90)
    result = SimpleNamespace(tracks=tracks, recommendations=(rec,))
    assert transitions_fit(result) is ok
    assert weak_transition_count(result) == int(not ok)


@pytest.mark.parametrize("bad", [None, True, "120", 0., float("nan"), 10 ** 400])
def test_invalid_tempo_blocks_window_and_link(bad):
    from hpg_core.candidate_path import _candidate_link_consistent

    a, b = [Track(name, name, duration=150., bpm=120.) for name in "ab"]
    b.bpm = bad
    plan = TransitionPlan(60., 5., 60., 70., 10., "blend")
    rec = SimpleNamespace(plan=plan, compatibility_score=90)
    assert not transitions_fit(SimpleNamespace(tracks=(a, b), recommendations=(rec,)))
    prev = SimpleNamespace(t_in=5., overlap_sec=10., bpm_relation="direct")
    assert not _candidate_link_consistent(prev, SimpleNamespace(t_out=120.), b, a.bpm)


@pytest.mark.parametrize("unit,exit_time,ok", [(8, 41., False), (8, 42., True), (16, 42., False), (16, 74., True)])
def test_final_window_uses_middle_tracks_phrase_unit(unit, exit_time, ok):
    tracks = tuple(Track(name, name, duration=150., bpm=120., phrase_unit=unit,
                         phrase_unit_source="configured") for name in "abc")
    edges = tuple(SimpleNamespace(
        plan=TransitionPlan(start, 10., start, start + 8., 8., "blend"),
        compatibility_score=90,
    ) for start in (100., exit_time))
    result = SimpleNamespace(tracks=tracks, recommendations=edges)
    assert transitions_fit(result) is ok
    assert weak_transition_count(result) == int(not ok)


@pytest.mark.parametrize("value", ["bad", None, 10 ** 400])
def test_bad_previous_time_cannot_crash_following_transition(value):
    tracks = tuple(Track(name, name, duration=100., bpm=120.) for name in "abc")
    recommendations = tuple(
        SimpleNamespace(plan=TransitionPlan(60., entry, 60., 70., 10., "blend"),
                        compatibility_score=90)
        for entry in (value, 5.)
    )
    result = SimpleNamespace(tracks=tracks, recommendations=recommendations)
    assert weak_transition_count(result) == 1
    assert not transitions_fit(result)


def test_cancel_during_final_build_prevents_publication(monkeypatch):
    from hpg_core import verified_playlist as verified

    track = Track("a", "a", duration=100., bpm=120.)
    cancelled = False

    def build(**kwargs):
        nonlocal cancelled
        cancelled = True
        return SimpleNamespace(tracks=[track], recommendations=[], path_stats=SimpleNamespace(planned=0))

    monkeypatch.setattr(verified, "_build_generation_result", build)
    with pytest.raises(InterruptedError):
        verified.generate_verified_set([track], 1, 2., {}, {}, lambda: cancelled, render_audio=False)


def test_anchored_search_does_not_reintroduce_invalid_duplicate(monkeypatch):
    from hpg_core import verified_playlist as verified

    first = Track("same", "same", duration=100., bpm=120.)
    invalid = Track("same", "same", duration=100., bpm=120.)
    invalid.bpm = "120"
    monkeypatch.setattr(verified, "_render_session", lambda *_: pytest.fail("Session geöffnet"))
    with pytest.raises(ValueError, match="1 analysierte Titel"):
        verified.generate_verified_set([first, invalid], 2, 2., {}, {}, None,
                                       start_track=first, render_audio=False)


def test_cancel_before_search_opens_no_session(monkeypatch):
    from hpg_core import verified_playlist as verified

    track = Track("a", "a", duration=100., bpm=120.)
    monkeypatch.setattr(verified, "_render_session", lambda *_: pytest.fail("Session geöffnet"))
    with pytest.raises(InterruptedError):
        verified.generate_verified_set([track], 1, 2., {}, {}, lambda: True, render_audio=False)


@pytest.mark.parametrize("repair", [False, True])
def test_invalid_first_window_does_not_hide_alternative(monkeypatch, repair):
    from hpg_core import verified_playlist as verified
    from hpg_core.playlist_results import TrackOccurrence

    a, b, c = [Track(name, name, duration=100., bpm=120.) for name in "abc"]
    options = tuple(SimpleNamespace(key=(t,), score=.9, t_out=t, t_in=5., overlap_sec=10., bpm_relation="direct")
                    for t in (95., 90.))

    def build(**kwargs):
        selected = [row[0] for row in kwargs["ranked_boundaries"][0]]
        return SimpleNamespace(
            tracks=[item.track for item in kwargs["occurrences"]],
            boundaries=[SimpleNamespace(selected=item) for item in selected],
            recommendations=[SimpleNamespace(
                plan=TransitionPlan(item.t_out, 5., item.t_out, item.t_out + 10., 10., "blend"),
                compatibility_score=90,
            ) for item in selected],
            path_stats=SimpleNamespace(planned=len(selected)),
        )

    monkeypatch.setattr(verified, "_rank_fixed_boundaries", lambda *a, **kw: ((options,), ({},), 0))
    monkeypatch.setattr(verified, "_build_generation_result", build)
    monkeypatch.setattr(verified, "offer_candidates", lambda result, ranked: result)
    monkeypatch.setattr(verified, "calculate_compatibility", lambda *a, **kw: 90)
    if repair:
        base = SimpleNamespace(
            run_id="test", mode="test", tracks=(a, b), boundaries=(), bpm_tolerance=2.,
            occurrences=(TrackOccurrence("test", 0, a), TrackOccurrence("test", 1, b)),
            graph_stats=SimpleNamespace(input_tracks=2, invalid_bpm_excluded=0),
            scoring_context_dict=dict, candidate_choice_snapshot_dict=dict,
        )
        result = verified.propose_transition_repair(base, 0, "insert", [c])
    else:
        result = verified.generate_verified_set([a, b], 2, 2., {}, {}, None, render_audio=False)
    assert all(rec.plan.mix_out_a == 90. for rec in result.recommendations)
