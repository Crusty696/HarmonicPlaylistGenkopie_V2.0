import numpy as np
import pytest
from hpg_core import downbeat, transition_renderer as renderer
from hpg_core.ai_models import native_audio_phase


@pytest.fixture(autouse=True)
def fresh_reference_cache():
    # Mock-Messwerte duerfen nicht in spaetere Tests desselben Prozesses wandern.
    renderer._REFERENCE_A_CACHE.clear()
    yield
    renderer._REFERENCE_A_CACHE.clear()


@pytest.mark.parametrize('method', ['bass_fold', 'native_attack_v1'])
def test_exact_deck_a_window_reuses_measurement_but_deck_b_is_still_checked(monkeypatch, method):
    calls = []

    def probe(mono, sr, period, expected, *, minimum_beats):
        calls.append((mono[0], expected, sr, period, minimum_beats))
        return (None, 0.) if mono[0] == 0 else (expected, 1.)

    if method == 'native_attack_v1':
        monkeypatch.setattr(native_audio_phase, 'measure', probe)
    else:
        monkeypatch.setattr(downbeat, '_beat_phase_from_fold',
                            lambda mono, sr, period, *, expected_phase, minimum_beats:
                            probe(mono, sr, period, expected_phase, minimum_beats=minimum_beats))
    sr = 1000
    good_a = np.ones((2 * sr, 2), dtype=np.float32)
    good_b = 2 * good_a
    silent = np.zeros_like(good_a)

    def run(a, b, phases=(0., 0.)):
        checked = renderer._preflight_reference_a(
            a, sr, 120., len(a), phases[0], method, 'Quelle', 'Ausschnitt')
        return renderer._synchronize_reference_kicks(
            a, b, sr, 120., len(a), phases, (method, method), reference_a_preflight=checked)

    with pytest.raises(renderer.ReferenceDeckABeatSyncError, match='ab 0.000 s nicht messbar'):
        run(silent, good_b)
    calls.clear()
    np.testing.assert_array_equal(run(good_a, good_b), good_b)
    with pytest.raises(renderer.BeatSyncError, match='ab 0.000 s nicht messbar'):
        run(good_a.copy(), silent)
    assert [call[0] for call in calls] == [1., 2., 0.]
    calls.clear()
    with pytest.raises(renderer.BeatSyncError, match='ab 0.000 s nicht messbar'):
        run(good_a, silent, phases=(.125, 0.))
    assert [call[:2] for call in calls] == [(1., .125), (0., 0.)]
