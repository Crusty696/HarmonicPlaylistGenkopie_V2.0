import pickle
from types import SimpleNamespace

import pytest

from hpg_core import transition_renderer as renderer, verified_playlist


def _spec(**changes):
    values = dict(strict_beat_sync=True, bpm_a=140., bpm_b=140., downbeat_reliable_a=True,
                  downbeat_reliable_b=True, bar_phase_reliable_a=True,
                  bar_phase_reliable_b=True, beatgrid_status_a='verified',
                  beatgrid_status_b='verified', track_a_path='a.wav', mix_out_sec=300.,
                  pre_roll_sec=4., crossfade_sec=27., first_downbeat_a=0.2,
                  phase_method_a='bass_fold', target_sr=44100, track_b_path='b.wav')
    return SimpleNamespace(**{**values, **changes})


@pytest.fixture(autouse=True)
def _stable_sources(monkeypatch):
    # Die Merkhilfe gilt nur fuer nachweislich unveraenderte Quelldateien.
    monkeypatch.setattr(renderer, '_source_state', lambda path: (path, 1))


def _session(error):
    rendered = []

    def render(spec, destination):
        rendered.append(spec)
        if spec.mix_out_sec == 300.:
            raise error('kaputt')

    return verified_playlist._skip_dead_deck_a_windows(render), rendered


def test_failed_deck_a_window_is_not_rendered_again_for_other_partners():
    render, rendered = _session(renderer.ReferenceDeckABeatSyncError)
    for partner in ('b.wav', 'c.wav'):
        with pytest.raises(renderer.BeatSyncError):
            render(_spec(track_b_path=partner), 'x')
    render(_spec(mix_out_sec=200.), 'x')
    assert len(rendered) == 2


def test_changed_or_unknown_source_is_rendered_again(monkeypatch):
    for states in ((1, 1, 2, 2), (None,) * 4):
        steps = iter(states)
        monkeypatch.setattr(renderer, '_source_state', lambda path: next(steps))
        render, rendered = _session(renderer.ReferenceDeckABeatSyncError)
        for partner in ('b.wav', 'c.wav'):
            with pytest.raises(renderer.BeatSyncError):
                render(_spec(track_b_path=partner), 'x')
        assert len(rendered) == 2


def test_failure_on_deck_b_does_not_block_the_deck_a_window():
    render, rendered = _session(renderer.BeatSyncError)
    for partner in ('b.wav', 'c.wav'):
        with pytest.raises(renderer.BeatSyncError):
            render(_spec(track_b_path=partner), 'x')
    assert len(rendered) == 2


def test_relative_measurement_path_is_never_skipped():
    render, rendered = _session(renderer.ReferenceDeckABeatSyncError)
    relative = _spec(bar_phase_reliable_b=False, beatgrid_status_b='unverified')
    assert renderer.deck_a_window_key(relative) is None
    for spec in (_spec(), relative):
        with pytest.raises(renderer.BeatSyncError):
            render(spec, 'x')
    assert len(rendered) == 2


def test_half_time_partner_gets_its_own_deck_a_window():
    direct = renderer.deck_a_window_key(_spec())
    half = renderer.deck_a_window_key(_spec(bpm_b=70.))
    assert direct != half
    assert direct == renderer.deck_a_window_key(_spec(track_b_path='c.wav'))


def test_deck_a_error_keeps_its_class_across_the_process_boundary():
    error = pickle.loads(pickle.dumps(renderer.ReferenceDeckABeatSyncError('x')))
    assert isinstance(error, renderer.ReferenceDeckABeatSyncError)
