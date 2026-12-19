"""Native Gesamtgrid-Übernahme und Sperren; keine Modelle oder Originalmusik."""
from copy import deepcopy

import numpy as np
import pytest

from hpg_core import analysis, caching
from hpg_core.ai_models.native_beat_selection import (
    native_track_job_timeout_seconds, select_model,
)
from hpg_core.ai_models import native_provenance as provenance, native_track_beats as native
from hpg_core.ai_models.native_audio_reader import CONTRACT as READER_CONTRACT
from tests.test_cue_pipeline_integration import pipeline
from tests.test_neural_anchor_integration import setup_adoption


@pytest.mark.parametrize('duration,expected', [
    (1., 180.), (600., 180.), (3600., 270.), (7200., 420.),
])
def test_native_job_timeout_scales_to_reader_limit(duration, expected):
    assert native_track_job_timeout_seconds(duration) == expected


@pytest.mark.parametrize('duration', [0., -1., 7200.1, float('nan'), float('inf')])
def test_native_job_timeout_rejects_invalid_duration(duration):
    with pytest.raises(ValueError):
        native_track_job_timeout_seconds(duration)


@pytest.mark.parametrize("contract", [READER_CONTRACT, "rb-7.2.19-file-reader-v33"])
def test_mp3_reader_provenance_accepts_lossy_duration_and_unknown_pcm_depth(contract):
    data = snapshot(48.2)
    data['input_convention'] = 'rekordbox-builtin-mp3-planar-float32'
    data['reader'].update(contract=contract, backend='rekordbox-builtin-mp3', source_bit_depth=0)
    native.validate_snapshot(data, duration=48.2)


@pytest.mark.parametrize("field,bad", [
    ("model_id", []), ("input_convention", {}), ("duration", "48"),
    ("duration", float("nan")), ("duration", 10 ** 400),
])
def test_invalid_identity_rejected_before_native_arithmetic(field, bad):
    from hpg_core.models import Track

    data = snapshot()
    duration = bad if field == "duration" else 48.
    if field != "duration":
        data[field] = bad
    record = caching.track_to_dict(Track("sample", "sample", duration=48., bpm=120.,
                                         analysis_mode="librosa_full_or_tail"))
    record.update(duration=duration, native_beat_analysis=data)
    with pytest.raises(caching.CacheValidationError, match="duration|native beat identity"):
        caching.validate_track_dict(record)
    with pytest.raises(ValueError):
        native.validate_snapshot(data, duration=duration)


@pytest.mark.parametrize("end", [1e308, 49., 0., 1.000001])
def test_model_coverage_rejects_invalid_end(end):
    data = snapshot()
    data["model_coverage"]["end_s"] = end
    with pytest.raises(ValueError, match="model coverage"):
        native.validate_snapshot(data, duration=48.)


def snapshot(duration=48.):
    return dict(status='ok', reason=None, contract=provenance.BEAT_CONTRACT,
        executable_sha256=provenance.EXECUTABLE_SHA256, tensorflow_sha256=provenance.TENSORFLOW_SHA256,
        model_id='model7', model_hashes=deepcopy(native.MODEL_HASHES['model7']),
        source_identity=[100, 200, 1, 2, 3], sample_rate=44100, frames=int(duration*44100),
        bpm=120., grid=[dict(pos=round((.005+i*.5)*44100), numBar=i%4+1, bpm=12000)
                       for i in range(int(duration*2))],
        first_downbeat=round(.005*44100)/44100, musically_verified=False,
        input_convention='rekordbox-builtin-planar-float32',
        selection=select_model(4), boundary_contract=provenance.BOUNDARY_CONTRACT,
        model_coverage=dict(start_s=0., end_s=duration-1/44100),
        reader=dict(contract=READER_CONTRACT, source_sample_rate=44100,
            source_channels=2, output_channels=2, source_bit_depth=16, source_frames=int(duration*44100),
            output_sample_rate=44100, output_frames=int(duration*44100),
            backend='rekordbox-builtin'))


@pytest.mark.parametrize('fast', [True, False])
def test_both_producers_use_native_grid_without_window_rerun(pipeline, monkeypatch, fast):
    path, importer, phrases = setup_adoption(pipeline, monkeypatch, fast)
    data = snapshot()
    context = dict(analysis=data, accepted=True, transient=False,
        validation=analysis.BeatgridValidation('verified', 3, 1., 'verified'),
        diagnostics={'decode_failures': []})
    monkeypatch.setattr(analysis, '_prepare_native_beats', lambda *a: context)
    from tests.test_neural_anchor_integration import windows
    evidence = windows()
    for window in evidence:
        for result in window['results']:
            decoder = result['decoder']
            decoder['first_downbeat'] += data['first_downbeat'] - .2
            for event in decoder['beats']:
                event['time_s'] += data['first_downbeat'] - .2
    monkeypatch.setattr(analysis, '_reference_grid_attempt', lambda *a, **k: None)
    monkeypatch.setattr(analysis, '_native_reference_candidate_windows',
                        lambda *a, **k: (None, evidence))
    monkeypatch.setattr(analysis, 'estimate_first_downbeat',
                        lambda *a, **k: pytest.fail('Redundant bar confirmation'))
    monkeypatch.setattr(analysis, '_validate_track_beatgrid',
                        lambda *a, **k: analysis.BeatgridValidation('verified', 3, 1.))
    monkeypatch.setattr(analysis, '_collect_beat_windows', lambda *a: pytest.fail('Redundant model windows'))
    monkeypatch.setattr(analysis, '_resolve_track_tempo', lambda *a, **k: pytest.fail('Native tempo overwritten'))
    track = analysis.analyze_track(str(path))
    assert track is not None
    assert track.first_downbeat == data['first_downbeat']
    assert track.bpm == data['bpm']
    assert track.native_beat_analysis == data
    assert track.measurement_diagnostics['anchor']['method'] == 'native_rekordbox'
    assert track.neural_analysis['beat_windows'] == evidence
    assert track.downbeat_confidence == 0.
    assert track.bar_position_status == 'native_candidate'
    assert track.phrase_anchor is not None
    assert track.reference_bar_position_verified is False
    assert track.measurement_diagnostics['anchor']['neural']['windows'] == []
    assert track.phrases == []  # Native Herkunft darf kein importiertes PSSI vortäuschen.
    serialized = caching.track_to_dict(track)
    restored = caching.dict_to_track(serialized)
    assert restored.native_beat_analysis == data
    forged = caching.track_to_dict(track)
    forged['first_downbeat'] += .5
    with pytest.raises(caching.CacheValidationError):
        caching.dict_to_track(forged)
    serialized['native_beat_analysis']['first_downbeat'] += .1
    with pytest.raises(caching.CacheValidationError):
        caching.dict_to_track(serialized)


@pytest.mark.parametrize('damage', ['bar_rotation', 'missing_window'])
def test_native_position_keeps_unconfirmed_status_despite_model_disagreement(monkeypatch, damage):
    from tests.test_neural_anchor_integration import windows
    data = snapshot()
    evidence = windows()
    if damage == 'missing_window':
        evidence.pop()
    context = dict(analysis=data, accepted=True,
        validation=analysis.BeatgridValidation('verified', 3, 1.), diagnostics={})
    monkeypatch.setattr(analysis, '_reference_grid_attempt', lambda *a, **k: None)
    monkeypatch.setattr(analysis, '_validate_track_beatgrid',
                        lambda *a, **k: analysis.BeatgridValidation('verified', 3, 1.))
    estimate = data['first_downbeat'] + (.5 if damage == 'bar_rotation' else 0.)
    monkeypatch.setattr(analysis, 'estimate_first_downbeat', lambda *a, **k: (estimate, .6))
    result = analysis._resolve_track_anchor(
        'unused', 48., 120., np.ones(4800, np.float32), 100, [], evidence,
        native_context=context)
    assert result[0] == data['first_downbeat']
    assert result[1] == 0.
    assert result[6]['method'] == 'native_rekordbox'
    assert result[6]['neural']['windows'] == []


@pytest.mark.parametrize('env', [None, '0', '1'])
def test_native_beat_path_is_removed_and_old_switch_has_no_effect(monkeypatch, env):
    from contextlib import contextmanager

    @contextmanager
    def forbidden_session():
        pytest.fail('Der entfernte native Beatweg darf keinen Modelldienst starten')
        yield None

    if env is None:
        monkeypatch.delenv('HPG_NATIVE_BEAT', raising=False)
    else:
        monkeypatch.setenv('HPG_NATIVE_BEAT', env)
    monkeypatch.setattr(analysis.cue_service, 'session', forbidden_session)
    monkeypatch.setattr(analysis, '_validate_track_beatgrid',
                        lambda *a, **k: pytest.fail('Kein natives Raster zu prüfen'))

    context = analysis._prepare_native_beats('unused.wav', 48., np.ones(32), 44100, snapshot=snapshot())

    assert context == dict(analysis=dict(status='disabled', reason='disabled'), accepted=False,
                           transient=False, decision=dict(status='disabled', reason='disabled'))


def test_native_beat_module_has_no_producer_or_pins():
    assert not hasattr(native, 'analyze')
    assert not hasattr(native, 'enabled')
    for name in ('SHA256', 'TF_SHA256', 'CONTRACT', 'BOUNDARY_CONTRACT'):
        assert not hasattr(native, name)


@pytest.mark.parametrize('field,value', [('executable_sha256', None), ('contract', 7),
    ('tensorflow_sha256', 0), ('boundary_contract', None), ('frames', 44100), ('musically_verified', True),
    ('first_downbeat', True), ('bpm', float('nan'))])
def test_rejects_corrupt_native_provenance(field, value):
    data = snapshot()
    data[field] = value
    with pytest.raises(ValueError):
        native.validate_snapshot(data, duration=48.)


def test_single_model_window_keeps_six_audio_windows_disjoint():
    from hpg_core.ai_models.native_beat_alignment import single_window_evidence_plan
    data = dict(bpm=120., selection=select_model(3),
                model_coverage=dict(start_s=30., end_s=90.),
                model_beats=[[30.+i*.5, i%4+1] for i in range(121)])
    calibration, confirmation = single_window_evidence_plan(data, 240., 16.)
    assert len(calibration) == len(confirmation) == 3
    assert all(30. <= start and start+16. <= 90. for start in confirmation)
    assert all(start+16. <= 30. or start >= 90. for start in calibration)
    starts = sorted(calibration+confirmation)
    assert all(b-a >= 16. for a, b in zip(starts, starts[1:]))
    assert single_window_evidence_plan(data, 80., 16.) is None
    data['model_beats'] = []
    assert single_window_evidence_plan(data, 240., 16.) is None


@pytest.mark.parametrize('verified', [True, False])
def test_native_render_bar_permission_preserves_strict_sync(verified):
    from types import SimpleNamespace
    from hpg_core.models import Track
    from hpg_core.transition_renderer import TransitionClipSpec
    data = snapshot()
    track = Track(filePath='unused.wav', fileName='unused.wav', duration=48., bpm=120.,
                  first_downbeat=data['first_downbeat'], downbeat_confidence=0.,
                  bar_position_status='native_candidate', beatgrid_source='audio',
                  beatgrid_status='verified' if verified else 'mismatch',
                  native_beat_analysis=data)
    plan = SimpleNamespace(mix_out_a=20., mix_in_b=4., overlap=8.,
                           transition_type='pro_eq_swap', target_sr=44100, tempo_ratio=1.)
    spec = TransitionClipSpec.from_plan(plan, track, track)
    assert spec.strict_beat_sync is True
    assert spec.bar_phase_reliable_a is verified
    assert spec.bar_phase_reliable_b is verified
    assert (track.phrase_anchor is not None) is verified
    assert not track.reference_bar_position_verified
    assert not track.native_beat_analysis['musically_verified']


@pytest.mark.parametrize('field', ['contract', 'executable_sha256', 'tensorflow_sha256', 'boundary_contract'])
@pytest.mark.parametrize('bad', [None, '', 'ein-anderer-text', '0' * 64])
def test_ok_beats_need_the_complete_historical_provenance(field, bad):
    data = snapshot()
    native.validate_snapshot(data, duration=48.)
    data[field] = bad
    with pytest.raises(ValueError):
        native.validate_snapshot(data, duration=48.)


def test_ok_beats_without_provenance_are_never_a_verified_grid():
    from types import SimpleNamespace
    data = snapshot()
    track = SimpleNamespace(native_beat_analysis=data, duration=48., bpm=data['bpm'],
                            first_downbeat=data['first_downbeat'], beatgrid_status='verified')
    assert native.has_verified_grid(track)
    for key in ('contract', 'executable_sha256', 'tensorflow_sha256', 'boundary_contract'):
        data[key] = ''
    assert not native.has_verified_grid(track)


def test_ok_beats_without_provenance_make_the_cache_row_invalid():
    from hpg_core.models import Track
    data = snapshot()
    for key in ('contract', 'executable_sha256', 'tensorflow_sha256', 'boundary_contract'):
        data[key] = ''
    record = caching.track_to_dict(Track("sample", "sample", duration=48., bpm=120.,
                                         analysis_mode="librosa_full_or_tail"))
    record.update(native_beat_analysis=data)
    with pytest.raises(caching.CacheValidationError):
        caching.validate_track_dict(record)
