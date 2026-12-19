"""Neue Reader-/Modusverträge ohne Audioinferenz oder Produktivcache."""
from copy import deepcopy
import pytest

from hpg_core.ai_models.native_beat_selection import select_model, validate_selection, configured_mode
from hpg_core.ai_models import native_track_beats as native
from hpg_core.ai_models import native_audio_reader as reader_module
from tests.test_native_track_beats import snapshot


@pytest.mark.parametrize('mode,stored,model,chunked', [
    (4, None, 'model7', True), (3, None, 'model8', False),
    (2, True, 'model7', True), (2, False, 'model8', False)])
def test_native_mode_routes_explicitly(mode, stored, model, chunked):
    result = select_model(mode, stored)
    validate_selection(result)
    assert (result['model_id'], result['chunked']) == (model, chunked)


@pytest.mark.parametrize('mode,stored', [(True, None), (1, None), (5, None),
                                       (2, None), (2, 1), ('4', None)])
def test_unknown_configuration_never_guesses(mode, stored):
    with pytest.raises(ValueError):
        select_model(mode, stored)


def test_configuration_environment_is_explicit(monkeypatch):
    monkeypatch.delenv('HPG_NATIVE_BEAT_MODE', raising=False)
    assert configured_mode() == 2
    monkeypatch.setenv('HPG_NATIVE_BEAT_MODE', '3')
    assert configured_mode() == 3
    monkeypatch.setenv('HPG_NATIVE_BEAT_MODE', 'auto')
    with pytest.raises(ValueError):
        configured_mode()


def test_model8_snapshot_retains_its_own_hashes():
    data = snapshot()
    data.update(selection=select_model(3), model_id='model8',
                model_hashes=deepcopy(native.MODEL_HASHES['model8']))
    data['verification'] = {
        'model_id': 'model7',
        'model_hashes': deepcopy(native.MODEL_HASHES['model7']),
        'beats': [[row['pos'] / 44100, row['numBar']] for row in data['grid']],
        'coverage': {'start_s': 0., 'end_s': (data['frames'] - 1) / 44100},
    }
    data['model_beats'] = [[row['pos'] / 44100, row['numBar']]
                           for row in data['grid']]
    native.validate_snapshot(data, duration=48.)
    data['model_hashes'] = deepcopy(native.MODEL_HASHES['model7'])
    with pytest.raises(ValueError):
        native.validate_snapshot(data, duration=48.)


@pytest.mark.parametrize('field,value', [('source_sample_rate', 48000),
    ('output_frames', 1), ('source_channels', 3), ('source_bit_depth', True),
    ('contract', 'unverified-reader')])
def test_reader_provenance_is_bound_to_audio(field, value):
    data = snapshot()
    data['reader'][field] = value
    with pytest.raises(ValueError):
        native.validate_snapshot(data, duration=48.)


def test_resampled_metadata_uses_source_and_output_timebases():
    data = snapshot()
    data['reader'].update(source_sample_rate=48000, source_frames=48*48000,
                          source_channels=1, output_channels=1)
    native.validate_snapshot(data, duration=48.)


def test_audioread_stream_backward_seek_resets_eof_and_pending_output(tmp_path, monkeypatch):
    import numpy as np
    import soundfile as sf

    source_file = tmp_path / 'fallback.m4a'
    source_file.write_bytes(b'fake-m4a')
    pcm = np.arange(2048, dtype='<i2').reshape(1024, 2)
    blocks = [pcm[:512].tobytes(), pcm[512:].tobytes()]

    class FakeAudioreadSource:
        samplerate = 44100
        channels = 2

        def __iter__(self):
            return iter(blocks)

        def close(self):
            pass

    monkeypatch.setattr(sf, 'SoundFile', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('no sf')))
    monkeypatch.setattr(reader_module.NativeAudioReader, '_audioread_source',
                        lambda self, _path: FakeAudioreadSource())

    reader = reader_module.NativeAudioReader(None, source_file, use_rekordbox=False)
    try:
        first_left, first_right = reader.read(0, 256)
        tail_left, tail_right = reader.read(512, 512)
        assert reader._audioread_state['eof'] is True
        reread_left, reread_right = reader.read(0, 256)
        np.testing.assert_allclose(reread_left, first_left)
        np.testing.assert_allclose(reread_right, first_right)
        assert tail_left.shape == (512,) and tail_right.shape == (512,)
    finally:
        reader.close()


def test_audioread_stream_backward_seek_discards_buffered_frames(tmp_path, monkeypatch):
    """Rueckspruenge direkt nach dem Lesen duerfen keine Frames des alten Laufs liefern."""
    import numpy as np
    import soundfile as sf

    source_file = tmp_path / 'fallback.m4a'
    source_file.write_bytes(b'fake-m4a')
    pcm = np.arange(2048, dtype='<i2').reshape(1024, 2)
    blocks = [pcm[:512].tobytes(), pcm[512:].tobytes()]

    class FakeAudioreadSource:
        samplerate = 44100
        channels = 2

        def __iter__(self):
            return iter(blocks)

        def close(self):
            pass

    monkeypatch.setattr(sf, 'SoundFile', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('no sf')))
    monkeypatch.setattr(reader_module.NativeAudioReader, '_audioread_source',
                        lambda self, _path: FakeAudioreadSource())

    reader = reader_module.NativeAudioReader(None, source_file, use_rekordbox=False)
    try:
        first_left, first_right = reader.read(0, 256)
        # 256 Frames des ersten Blocks liegen jetzt noch im Ausgabepuffer.
        assert len(reader._audioread_state['pending_output']) > 0
        reread_left, reread_right = reader.read(0, 256)
        np.testing.assert_allclose(reread_left, first_left)
        np.testing.assert_allclose(reread_right, first_right)
    finally:
        reader.close()
