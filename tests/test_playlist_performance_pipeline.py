"""Prevent discarded audio work in the shared application generation path."""
from types import SimpleNamespace

import pytest

from hpg_core import playlist, playlist_selection, verified_playlist
from hpg_core.app_workers import PlaylistGenerationWorker
from hpg_core.models import Track


@pytest.mark.parametrize('mode', tuple(playlist.STRATEGIES))
def test_audio_worker_keeps_full_library_and_finalizes_only_once(monkeypatch, mode):
    from hpg_core import pair_candidates
    monkeypatch.setattr('pathlib.Path.is_file', lambda path: True)
    monkeypatch.setattr(pair_candidates, '_phrase_points_usable', lambda track: True)
    source = [Track(f'C:/library/{i}.wav', f'{i}.wav', bpm=126.) for i in range(80)]
    selected = source[-25:]
    calls = []

    def select(library, count, history, **kwargs):
        assert len(library) == 80 and count == 25
        return library[-count:], SimpleNamespace(selected=count)

    def generate(tracks, **kwargs):
        assert kwargs['_order_only'] is True
        assert [t.filePath for t in tracks] == [t.filePath for t in selected]
        assert kwargs['mode'] == mode
        kwargs['order_progress'](tracks)
        calls.append('order')
        return tuple(tracks)

    expected = SimpleNamespace(tracks=())

    def verify(library, count, *args, **kwargs):
        assert len(library) == 80 and count == 25
        assert kwargs['mode'] == mode and kwargs['render_audio'] is True
        assert len(kwargs['preferred']) == 25
        assert library[-1].filePath == source[-1].filePath
        calls.append('finalize')
        return expected

    monkeypatch.setattr(playlist_selection, 'select_tracks', select)
    monkeypatch.setattr(playlist, 'generate_playlist_result', generate)
    monkeypatch.setattr(verified_playlist, 'generate_verified_set', verify)
    worker = PlaylistGenerationWorker(source, mode=mode, bpm_tolerance=2.,
        advanced_params={}, scoring_context={}, candidate_choice_snapshot={},
        selection_length=25, verify_audio=True)
    results, errors, events = [], [], []
    worker.generation_done.connect(results.append)
    worker.generation_failed.connect(errors.append)
    worker.selection_progress.connect(lambda size, track: events.append(size))
    worker.run()
    assert not errors and results == [expected]
    assert calls == ['order', 'finalize'] and 25 in events


@pytest.mark.parametrize('mode', tuple(playlist.STRATEGIES))
def test_order_only_does_not_build_discarded_plans(monkeypatch, mode):
    source = [Track(f'C:/order/{i}.wav', f'{i}.wav', bpm=126.) for i in range(25)]

    def forbidden(*args, **kwargs):
        pytest.fail('Ordering decoded or finalized discarded transition plans')

    monkeypatch.setattr(playlist, '_rank_fixed_boundaries', forbidden)
    monkeypatch.setattr(playlist, '_build_generation_result', forbidden)
    result = playlist.generate_playlist_result(source, mode,
        candidate_choice_snapshot={}, _order_only=True)
    assert len(result) == 25 and {id(t) for t in result} == {id(t) for t in source}


def test_known_mix_points_are_not_recomputed(monkeypatch):
    from hpg_core import dj_brain
    a = Track('a.wav', 'a.wav', bpm=126., duration=300., genre='Techno')
    b = Track('b.wav', 'b.wav', bpm=126., duration=300., genre='Techno')
    calls = []
    monkeypatch.setattr(dj_brain, 'calculate_paired_mix_points',
                        lambda *args: calls.append(True) or (180., 50.))
    selected = dj_brain.generate_dj_recommendation(a, b, mix_points=(150., 70.))
    assert not calls
    assert (selected.adjusted_mix_out_a, selected.adjusted_mix_in_b) == (150., 70.)
    fallback = dj_brain.generate_dj_recommendation(a, b)
    assert calls == [True]
    assert (fallback.adjusted_mix_out_a, fallback.adjusted_mix_in_b) == (180., 50.)
