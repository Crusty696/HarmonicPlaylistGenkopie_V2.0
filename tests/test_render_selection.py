"""Reservevertrag ohne Modell- oder Originalaudio-Wiederholungen."""
from types import SimpleNamespace
from dataclasses import replace
from unittest.mock import Mock
import pytest
from hpg_core.playlist import generate_playlist_result
from hpg_core.render_selection import render_with_reserve
from hpg_core.transition_renderer import BeatSyncError
from tests.test_pair_candidates import _track_mit_kandidaten, _voll, _grid


@pytest.fixture
def result():
    grid = _grid()
    a = _track_mit_kandidaten('a.mp3', outs=[_voll(round(5*grid,3)), _voll(round(6*grid,3))])
    b = _track_mit_kandidaten('b.mp3', ins=[_voll(round(3*grid,3))])
    return generate_playlist_result([a,b], 'Harmonic Flow', candidate_choice_snapshot={})


def test_reserve_deduplicates_and_returns_matching_plan(result):
    seen = []
    def render(spec, sources):
        key = (spec['mix_out_sec'],spec['mix_in_sec'],spec['crossfade_sec'])
        assert key not in seen
        seen.append(key)
        if len(seen) == 1:
            raise BeatSyncError('kontrollierter erster Fehlschlag')
        return b'RAM-Testantwort'
    selected = render_with_reserve(result, 0, [], lambda: None, render=render)
    assert len(seen) == 2 and len(selected.rejected) == 1
    plan = selected.playlist.recommendations[0].plan
    assert plan.mix_out_a == selected.spec.mix_out_sec
    assert plan.overlap == selected.spec.crossfade_sec
    assert selected.playlist.tracks == result.tracks


@pytest.mark.parametrize('error', [OSError('Quelle fehlt'), InterruptedError('Abbruch')])
def test_non_sync_errors_never_start_reserve(result, error):
    render = Mock(side_effect=error)
    with pytest.raises(type(error)):
        render_with_reserve(result, 0, [], lambda: None, render=render)
    assert render.call_count == 1


@pytest.mark.parametrize('neighbor_planned, shifted', [(True, False), (False, False), (True, True)])
def test_reserve_preserves_previously_planned_neighbors(result, monkeypatch, neighbor_planned, shifted):
    import hpg_core.render_selection as selection

    # Der Neuplaner wird isoliert: zuerst verliert er den Nachbarn, dann erhaelt er ihn.
    recommendation = result.recommendations[0]
    missing = replace(recommendation, plan=None)
    neighbor = recommendation if neighbor_planned else missing
    base = replace(result, tracks=(*result.tracks, result.tracks[0]),
                   recommendations=(recommendation, neighbor))
    alternatives = []
    candidates = []
    changed = replace(neighbor, plan=replace(neighbor.plan, mix_out_a=190.)) if shifted else missing
    for offset, next_neighbor in ((1., changed), (2., neighbor)):
        plan = replace(recommendation.plan,
                       mix_out_a=recommendation.plan.mix_out_a + offset)
        alternatives.append(replace(base, recommendations=(
            replace(recommendation, plan=plan), next_neighbor)))
        candidates.append(SimpleNamespace(t_out=plan.mix_out_a, t_in=plan.mix_in_b,
                                         blend_bars=8, overlap_sec=plan.overlap))
    monkeypatch.setattr(selection, 'rank_pair_candidates', Mock(return_value=candidates))
    rebuild = Mock(side_effect=alternatives)
    monkeypatch.setattr(selection, 'rebuild_result_for_order', rebuild)
    render = Mock(side_effect=[BeatSyncError('Ausgangsplan scheitert'), b'RAM'])

    selected = render_with_reserve(base, 0, [], lambda: None, render=render)

    expected = alternatives[1 if neighbor_planned else 0]
    assert selected.playlist is expected
    assert rebuild.call_count == (2 if neighbor_planned else 1)
    assert render.call_count == 2


@pytest.mark.parametrize("preserve", [True, False])
def test_new_plan_elsewhere_cannot_compensate_for_lost_neighbor(result, preserve):
    from hpg_core.render_selection import _neighbors_compatible
    planned = result.recommendations[0]
    missing = replace(planned, plan=None)
    assert not _neighbors_compatible(
        (planned, planned, missing), (planned, missing, planned), 0, preserve=preserve)


def test_active_neighbor_survives_older_saved_preference(result):
    from hpg_core.playlist import _build_generation_result
    from hpg_core.candidate_choices import schluessel
    first, second = result.boundaries[0].snapshots[:2]
    key = schluessel(*(track.filePath for track in result.tracks))
    saved = {key: dict(t_out=first.t_out, t_in=first.t_in, blend_bars=first.blend_bars)}
    args = dict(run_id=result.run_id, mode=result.mode, occurrences=result.occurrences,
                input_tracks=2, invalid_bpm_excluded=0, bpm_tolerance=result.bpm_tolerance,
                context=result.scoring_context_dict(), choice_snapshot=saved)
    normal = _build_generation_result(**args)
    pinned = _build_generation_result(**args, preferred={0: second})
    assert normal.boundaries[0].selected.key == first.key
    assert pinned.boundaries[0].selected.key == second.key
    assert pinned.boundaries[0].snapshots == normal.boundaries[0].snapshots
    assert pinned.candidate_choice_snapshot_dict() == saved


def test_changed_neighbor_is_last_resort(result, monkeypatch):
    import hpg_core.render_selection as selection
    rec = result.recommendations[0]
    base = replace(result, recommendations=(rec, rec))
    alt = replace(rec.plan, mix_out_a=rec.plan.mix_out_a+1.)
    changed = replace(rec, plan=alt)
    updated = replace(base, recommendations=(changed, changed))
    candidate = SimpleNamespace(t_out=alt.mix_out_a, t_in=alt.mix_in_b,
                                blend_bars=8, overlap_sec=alt.overlap)
    monkeypatch.setattr(selection, 'rank_pair_candidates', Mock(return_value=[candidate]))
    rebuild = Mock(return_value=updated)
    monkeypatch.setattr(selection, 'rebuild_result_for_order', rebuild)
    render = Mock(side_effect=[BeatSyncError('erste Wahl'), b'RAM'])
    assert render_with_reserve(base, 0, [], lambda: None, render=render).playlist is updated
    assert [c.kwargs['reserve_index'] for c in rebuild.call_args_list] == [0, None]


@pytest.mark.parametrize('verified', [False, True])
def test_short_reserve_requires_verified_grids_and_rebuilds_same_points(verified):
    from hpg_core.pair_candidates import rank_pair_candidates
    from hpg_core.config import MIN_TRANSITION_BARS
    grid = _grid()
    x, y = round(5 * grid, 3), round(3 * grid, 3)
    a = _track_mit_kandidaten('a.mp3', outs=[_voll(x)])
    b = _track_mit_kandidaten('b.mp3', ins=[_voll(y)])
    for track in (a, b):
        track.phrases = [dict(start_s=0., end_s=track.duration, label="Chorus", mood=1)]
        track.phrase_grid = [0., y, x]
        track.beatgrid_source = 'rekordbox'
    if not verified:
        b.beatgrid_status = 'unknown'
    def lengths(**kwargs):
        return {c.blend_bars for c in rank_pair_candidates(a, b, schema_rang=[], **kwargs)}
    normal = lengths(wahl={})
    assert MIN_TRANSITION_BARS not in normal
    reserve = lengths(wahl={}, render_reserve=True)
    assert reserve == (normal | {MIN_TRANSITION_BARS} if verified else normal)
    if verified:
        assert normal
        assert lengths(wahl=dict(t_out=x, t_in=y, blend_bars=MIN_TRANSITION_BARS)) == reserve
        assert lengths(wahl=dict(t_out=x+.001, t_in=y-.001, blend_bars=MIN_TRANSITION_BARS)) == reserve
        base = generate_playlist_result([a, b], 'Harmonic Flow', candidate_choice_snapshot={})
        def short_only(spec, sources):
            if spec['crossfade_sec'] > MIN_TRANSITION_BARS * 240 / a.bpm + 1e-6:
                raise BeatSyncError("Langes Fenster unmessbar")
            return b'RAM'
        selected = render_with_reserve(base, 0, [], lambda: None, render=short_only)
        plan = selected.playlist.recommendations[0].plan
        assert (plan.mix_out_a, plan.mix_in_b) == (x, y)
        assert plan.overlap == pytest.approx(MIN_TRANSITION_BARS * 240 / a.bpm)


def test_cancel_before_render(result):
    render = Mock()
    with pytest.raises(InterruptedError):
        render_with_reserve(result, 0, [], Mock(side_effect=InterruptedError()), render=render)
    render.assert_not_called()


def test_stale_gui_result_is_not_published():
    from main import MainWindow
    window = SimpleNamespace(_close_pending=False, current_generation_result=object(),
                             _publiziere_generation_result=Mock())
    MainWindow._on_render_reserve_ready(window, (object(), None, None, None, ()))
    window._publiziere_generation_result.assert_not_called()


def test_gui_publishes_plan_before_installing_audio():
    from main import MainWindow
    base, updated = object(), SimpleNamespace(boundaries=(
        SimpleNamespace(from_occurrence_id=("lauf", 0), to_occurrence_id=("lauf", 1), selected=None),))
    events = []
    signature = ("source-a", "source-b")
    panel = SimpleNamespace(_ram_preview_cache={}, _ram_preview_sources={}, _preview_transitions={},
        _preview_source_signature=lambda _: signature,
        _show_ram_preview=lambda *args, **kwargs: events.append('audio'),
        _request_preview=lambda *args: events.append('next'))
    window = SimpleNamespace(_close_pending=False, current_generation_result=base,
        mix_tips_panel=panel, _publiziere_generation_result=lambda result: events.append('plan'))
    selected = SimpleNamespace(playlist=updated, boundary_index=0, audio=b'RAM', spec=None)
    MainWindow._on_render_reserve_ready(window, (base, selected, [], 1., (1,), signature))
    assert events == ['plan', 'audio', 'next']


def test_reserve_success_is_counted_before_status_signal():
    from collections import deque
    from main import MixTipsPanel
    signature = ("source-a", "source-b")
    worker = SimpleNamespace(selection=SimpleNamespace(boundary_index=0),
        preview_source_signatures={0: signature}, base_result=object(), peaks=[], duration=1.,
        get_temp_dir=lambda: None, get_temp_files=lambda: [], deleteLater=Mock())
    panel = SimpleNamespace(_render_workers=[worker], _render_worker=worker,
        _preview_source_signature=lambda _: signature,
        _preview_batch_cancelled=False, _preview_queue=deque(), _preview_cache={},
        _preview_batch_successes=0, _preview_batch_active=True, reserve_ready=Mock())
    observed = []
    panel.preview_state_changed = SimpleNamespace(emit=lambda busy:
        observed.append((busy, panel._preview_batch_successes)))
    MixTipsPanel._on_preview_worker_finished(panel, worker)
    assert observed == [(False, 1)]
    panel.reserve_ready.emit.assert_called_once()
