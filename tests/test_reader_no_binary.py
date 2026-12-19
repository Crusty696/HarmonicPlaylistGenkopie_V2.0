"""Reader isolation, PCM format and seeking with synthetic sources only."""
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from hpg_core.ai_models.native_audio_reader import NativeAudioStream, NativeContractError


@pytest.fixture
def mp3_without_xing(tmp_path):
    from imageio_ffmpeg import get_ffmpeg_exe

    path = tmp_path / 'estimated-length.mp3'
    subprocess.run([get_ffmpeg_exe(), '-v', 'error', '-f', 'lavfi', '-i',
                    'sine=frequency=440:sample_rate=44100', '-t', '4', '-ac', '2',
                    '-b:a', '128k', '-write_xing', '0', str(path)], check=True, timeout=15)
    return path


def _ffmpeg_pcm(path):
    from imageio_ffmpeg import get_ffmpeg_exe

    data = subprocess.check_output([get_ffmpeg_exe(), '-v', 'error', '-i', str(path),
                                    '-f', 'f32le', '-'], timeout=15)
    return np.frombuffer(data, dtype='<f4').reshape(-1, 2)


def test_mp3_estimated_length_full_read_seek_and_tail_match_ffmpeg(mp3_without_xing):
    from hpg_core.analysis import _get_file_duration, _load_analysis_audio

    path = mp3_without_xing
    expected = _ffmpeg_pcm(path)
    assert sf.info(path).frames > len(expected)
    assert _get_file_duration(str(path)) == len(expected) / 44100
    with NativeAudioStream(path) as stream:
        assert len(stream) == stream.reader.metadata()['source_frames'] == len(expected)
        assert stream.backend.startswith('hpg-libsndfile')
        data = stream.read(len(stream), dtype='float32', always_2d=True)
        np.testing.assert_allclose(data, expected, atol=1e-6)
        stream.seek(len(stream) - 1300)
        tail = stream.read(2000, dtype='float32', always_2d=True)
        np.testing.assert_allclose(tail, expected[-1300:], atol=1e-6)
    mono, rate = _load_analysis_audio(str(path), offset=3., duration=3., sr=44100)
    np.testing.assert_allclose(mono, expected[3 * rate:].mean(axis=1), atol=1e-6)


def test_mp3_damaged_in_middle_uses_audioread(mp3_without_xing):
    path = mp3_without_xing
    data = path.read_bytes()
    middle = len(data) // 2
    path.write_bytes(data[:middle] + bytes(9000) + data[middle:])
    expected = _ffmpeg_pcm(path)
    with NativeAudioStream(path) as stream:
        assert stream.backend.startswith('hpg-audioread')
        assert len(stream) == len(expected)
        pcm = stream.read(len(stream), dtype='float32', always_2d=True)
        np.testing.assert_allclose(pcm, expected, atol=1 / 32768)


def test_mp3_late_soundfile_failure_replays_at_requested_position(mp3_without_xing, monkeypatch):
    expected = _ffmpeg_pcm(mp3_without_xing)
    with NativeAudioStream(mp3_without_xing) as stream:
        stream.read(65536, dtype='float32', always_2d=True)

        def fail(*args, **kwargs):
            raise sf.LibsndfileError(2)

        monkeypatch.setattr(stream.reader._soundfile_state['source'], 'read', fail)
        pcm = stream.read(4096, dtype='float32', always_2d=True)
        assert stream.backend.startswith('hpg-audioread')
        np.testing.assert_allclose(pcm, expected[65536:69632], atol=1 / 32768)


def test_audioread_resampled_eof_matches_soxr_and_replays(tmp_path, monkeypatch):
    import audioread
    import soxr
    from hpg_core import audio_decoder

    path = tmp_path / 'tone.m4a'
    path.write_bytes(b'unsupported by soundfile')
    pcm = np.arange(1028, dtype='<i2')

    class Source:
        samplerate = 48000
        channels = 1

        def __iter__(self):
            yield pcm.tobytes()

        def close(self):
            pass

    monkeypatch.setattr(audio_decoder, 'configure_audioread_ffmpeg', lambda: True)
    monkeypatch.setattr(audioread, 'audio_open', lambda name: Source())
    expected = soxr.resample(pcm.astype(np.float32) / 32768, 48000, 44100)
    with NativeAudioStream(path) as stream:
        assert stream.backend == 'hpg-audioread-soxr-hq-44100'
        assert len(stream) == len(expected) == 944
        for start in (0, 31):
            stream.seek(start)
            data = stream.read(1028, dtype='float32', always_2d=True)
            np.testing.assert_allclose(data[:, 0], expected[start:], atol=1e-6)


def test_fresh_reader_never_opens_installation_or_loads_binary(tmp_path, monkeypatch):
    root = tmp_path / 'rekordbox'
    root.mkdir()
    monkeypatch.setenv('HPG_REKORDBOX_ROOT', str(root))
    for name in ('rekordbox.exe', 'libmpg123.dll'):
        (root / name).write_bytes(b'forbidden')
    for ext in ('wav', 'aiff', 'flac', 'mp3'):
        sf.write(tmp_path / ('tone.' + ext), np.zeros(4410, np.float32), 44100)
    # A fresh interpreter covers import-time access. Record swallowed errors too.
    script = r"""
import os, sys
from pathlib import Path
root = Path(os.environ['HPG_REKORDBOX_ROOT'])
attempts = []
def audit(event, args):
    if event in ('open', 'ctypes.dlopen', 'os.listdir', 'os.scandir') and args:
        path = str(args[0]).lower()
        if str(root).lower() in path or 'rekordbox.exe' in path or 'libmpg123.dll' in path:
            attempts.append((event, path))
            raise AssertionError(attempts)
sys.addaudithook(audit)
from hpg_core.ai_models.native_audio_reader import NativeAudioStream, NativeAudioReader
class ForbiddenImage:
    def __getattr__(self, name):
        attempts.append(name)
        raise AssertionError(name)
for path in root.parent.glob('tone.*'):
    with NativeAudioStream(path) as stream:
        assert stream.backend.startswith('hpg-libsndfile')
        assert stream.read(512, dtype='float32', always_2d=True).shape == (512, 1)
    reader = NativeAudioReader(ForbiddenImage(), path, use_rekordbox=True)
    assert reader.metadata()['backend'].startswith('hpg-')
    reader.close()
assert not attempts, attempts
"""
    subprocess.run([sys.executable, '-c', script], check=True, timeout=30,
                   cwd=Path(__file__).resolve().parents[1])


@pytest.mark.parametrize('name', ['rekordbox.exe', 'libmpg123.dll', 'sample.wav'])
def test_installation_is_not_an_audio_source(tmp_path, monkeypatch, name):
    monkeypatch.setenv('HPG_REKORDBOX_ROOT', str(tmp_path))
    path = tmp_path / name
    sf.write(path, np.zeros(512, np.int16), 44100, format='WAV')
    with pytest.raises(NativeContractError, match='Invalid audio source path'):
        NativeAudioStream(path)


@pytest.mark.parametrize('channels,rate', [(1, 44100), (2, 44100), (2, 48000), (4, 48000)])
def test_window_timebase_seek_and_pcm(tmp_path, channels, rate):
    import soxr
    path = tmp_path / 'window.wav'
    pcm = np.random.default_rng(42).integers(-8000, 8000, (rate * 2, channels), dtype=np.int16)
    sf.write(path, pcm, rate)
    expected = pcm[rate // 4:rate * 7 // 4].astype(np.float32) / 32768
    if channels > 2:
        expected = expected.mean(axis=1, keepdims=True)
    if rate != 44100:
        expected = soxr.resample(expected, rate, 44100, quality='HQ')
    with NativeAudioStream(path, duration=1.5, offset=.25) as stream:
        assert stream.samplerate == 44100
        assert (len(stream), stream.channels) == expected.shape
        assert stream.reader.metadata()['source_sample_rate'] == rate
        for start in (0, len(stream) - 513, 123):
            assert stream.seek(start) == stream.tell() == start
            data = stream.read(800, dtype='float32', always_2d=True)
            assert data.dtype == np.float32
            np.testing.assert_allclose(data, expected[start:start + 800], atol=1e-6)
            assert stream.tell() == start + len(data)
        stream.seek(0)
        integer = stream.read(512, dtype='int16', always_2d=True)
        assert integer.dtype == np.int16
        np.testing.assert_array_equal(integer, np.rint(expected[:512] * 32768))
