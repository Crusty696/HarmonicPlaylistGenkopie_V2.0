"""Blockweiser HPG-Reader mit planarer Float32-Ausgabe bei 44,1 kHz."""
from functools import lru_cache
import math
import os
from pathlib import Path

import numpy as np

from .feature_audio import mono_downmix
from .native_contract import NativeContractError, _source_identity

CONTRACT = 'hpg-file-reader-v36'
# Historische Herkunft bleibt lesbar. Neue Analysen verwenden nur CONTRACT.
READABLE_CONTRACTS = (CONTRACT, 'hpg-file-reader-v35', 'rb-7.2.19-file-reader-v34',
                      'rb-7.2.19-file-reader-v33')
RATE = 44100
MAX_SECONDS = 7200


def _finite_number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, ValueError):
        return False


def _resampled_frames(source_frames, source_rate):
    """SoXR rundet auf den nächsten Frame, auch beim letzten Audioread-Block."""
    return (2 * source_frames * RATE + source_rate) // (2 * source_rate)


@lru_cache(maxsize=256)
def _mp3_frames(path, identity):
    """MP3-Header können das Ende überschätzen. Vor Seek und len() linear zählen."""
    import soundfile as sf

    frames = 0
    with sf.SoundFile(str(path)) as source:
        while True:
            block = source.read(65536, dtype='float32', always_2d=True)
            if not len(block):
                break
            frames += len(block)
            if frames > source.samplerate * MAX_SECONDS:
                raise NativeContractError('Native reader duration exceeded')
    if tuple(_source_identity(path)) != identity:
        raise NativeContractError('Source changed during MP3 decode')
    if not frames:
        raise ValueError('Empty MP3 decode')
    return frames


def _audio_source(path):
    """Prüfe Quellpfad und Linkziel, ohne eine Installation zu suchen."""
    roots = [Path(r'C:\Program Files\rekordbox')]
    configured = os.environ.get('HPG_REKORDBOX_ROOT', '').strip()
    if configured:
        roots.append(Path(os.path.abspath(configured)))

    def check(candidate):
        if (candidate.suffix.lower() in ('.exe', '.dll')
                or any(candidate.is_relative_to(root) for root in roots)):
            raise NativeContractError('Invalid audio source path')

    check(Path(os.path.abspath(path)))
    resolved = Path(path).resolve(strict=True)
    check(resolved)
    return resolved


class NativeAudioReader:
    """image und use_rekordbox bleiben nur zur Aufrufkompatibilität erhalten."""

    def __init__(self, image, path, *, max_seconds=MAX_SECONDS, start_seconds=0.0,
                 use_rekordbox=True):
        self.path = _audio_source(path)
        self.identity = _source_identity(self.path)
        self._soundfile_state = None
        self._audioread_state = None
        if type(use_rekordbox) is not bool:
            raise NativeContractError('Invalid native reader selection')
        if (not _finite_number(max_seconds)
                or not 0 < max_seconds <= MAX_SECONDS):
            raise NativeContractError('Invalid native reader duration limit')
        self.max_seconds = float(max_seconds)
        if (not _finite_number(start_seconds)
                or start_seconds < 0 or start_seconds + self.max_seconds > MAX_SECONDS):
            raise NativeContractError('Invalid native reader start/duration')
        self.start_seconds = float(start_seconds)
        self._open_hpg()

    def _reset_soundfile_stream(self):
        state = self._soundfile_state
        if state is None:
            raise NativeContractError('SoundFile stream is closed')
        state['source'].seek(state['frame_offset'])
        state['source_read'] = 0
        state['resampler'] = (None if state['source_rate'] == RATE else
            state['resampler_factory'](state['source_rate'], RATE, state['channels'],
                                       dtype='float32', quality='HQ'))
        state['pending'] = np.empty((0, state['channels']), np.float32)
        state['position'] = 0
        state['generated'] = 0
        state['eof'] = False

    def _pull_soundfile_stream(self):
        state = self._soundfile_state
        count = min(65536, state['window_frames']-state['source_read'])
        decoded = state['source'].read(count, dtype='float32', always_2d=True)
        if (decoded.ndim != 2 or decoded.shape[1] != state['source_channels']
                or len(decoded) != count or not np.isfinite(decoded).all()):
            raise NativeContractError('Incomplete SoundFile decode block')
        state['source_read'] += len(decoded)
        if state['source_channels'] > 2:
            decoded = mono_downmix(decoded)
        last = state['source_read'] == state['window_frames']
        if state['resampler'] is not None:
            decoded = state['resampler'].resample_chunk(decoded, last=last)
        state['eof'] = last
        if (decoded.ndim != 2 or decoded.shape[1] != state['channels']
                or not np.isfinite(decoded).all()):
            raise NativeContractError('Invalid SoundFile resampler output')
        state['generated'] += len(decoded)
        return np.ascontiguousarray(decoded, dtype=np.float32)

    def _replay_soundfile_stream_to(self, target):
        state = self._soundfile_state
        while state['position'] < target:
            if not len(state['pending']):
                if state['eof']:
                    raise NativeContractError('SoundFile stream ended before requested frame')
                state['pending'] = self._pull_soundfile_stream()
            discard = min(target-state['position'], len(state['pending']))
            if not discard:
                raise NativeContractError('SoundFile stream made no forward progress')
            state['pending'] = state['pending'][discard:]
            state['position'] += discard

    def _read_soundfile_stream(self, start, count):
        import soundfile as sf

        state = self._soundfile_state
        if state is None:
            raise NativeContractError('SoundFile stream is closed')
        if start != state['position']:
            try:
                if start < state['position']:
                    self._reset_soundfile_stream()
                self._replay_soundfile_stream_to(start)
            except sf.LibsndfileError:
                raise
            except Exception as error:
                raise NativeContractError('SoundFile stream could not reposition consistently') from error
        while len(state['pending']) < count and not state['eof']:
            decoded = self._pull_soundfile_stream()
            if len(decoded):
                state['pending'] = (decoded if not len(state['pending']) else
                                    np.concatenate((state['pending'], decoded), axis=0))
        if len(state['pending']) < count:
            raise NativeContractError('Incomplete SoundFile stream window')
        samples = state['pending'][:count]
        state['pending'] = state['pending'][count:]
        state['position'] += count
        if state['position'] == self.frames and state['complete_window']:
            extra = len(state['pending'])
            if extra > 2:
                raise NativeContractError('SoundFile stream exceeded source duration')
            state['pending'] = np.empty((0, state['channels']), np.float32)
            while not state['eof']:
                extra += len(self._pull_soundfile_stream())
                if extra > 2:
                    raise NativeContractError('SoundFile stream exceeded source duration')
            if abs(state['generated']-state['expected_output_frames']) > 2:
                raise NativeContractError('SoundFile stream duration mismatch')
        left = np.ascontiguousarray(samples[:, 0])
        right = (np.ascontiguousarray(samples[:, 1]) if self.channels == 2
                 else left.copy())
        return left, right

    @staticmethod
    def _audioread_source(path):
        import audioread
        from ..audio_decoder import configure_audioread_ffmpeg
        configure_audioread_ffmpeg()
        return audioread.audio_open(str(path))

    def _count_audioread_frames(self):
        source = self._audioread_source(self.path)
        try:
            rate, channels = int(source.samplerate), int(source.channels)
            if not 0 < rate <= 384000 or not 1 <= channels <= 32:
                raise NativeContractError('Unsupported audioread dimensions')
            frame_bytes = channels * 2
            frames = 0
            for block in source:
                if len(block) % frame_bytes:
                    raise NativeContractError('Audioread returned a partial PCM frame')
                frames += len(block) // frame_bytes
                if frames > rate * MAX_SECONDS:
                    raise NativeContractError('Native reader duration exceeded')
            if frames < 1:
                raise NativeContractError('Audioread returned no audio frames')
            return rate, channels, frames
        finally:
            source.close()

    def _fill_audioread_pending(self, needed):
        state = self._audioread_state
        while len(state['pending']) < needed and not state['source_eof']:
            try:
                block = next(state['iterator'])
            except StopIteration:
                state['source_eof'] = True
                break
            if not block:
                state['empty_blocks'] += 1
                if state['empty_blocks'] > 2:
                    raise NativeContractError('Audioread decoder stalled')
                continue
            state['empty_blocks'] = 0
            frame_bytes = state['source_channels'] * 2
            if len(block) % frame_bytes:
                raise NativeContractError('Audioread returned a partial PCM frame')
            values = np.frombuffer(block, dtype='<i2')
            values = values.reshape(-1, state['source_channels']).astype(np.float32)
            values *= np.float32(1. / 32768.)
            state['pending'] = (values if not len(state['pending']) else
                                np.concatenate((state['pending'], values), axis=0))

    def _skip_audioread_frames(self, count):
        state = self._audioread_state
        skipped = 0
        while skipped < count:
            self._fill_audioread_pending(min(65536, count-skipped))
            discard = min(count-skipped, len(state['pending']))
            if not discard:
                raise NativeContractError('Audioread ended before selected source window')
            state['pending'] = state['pending'][discard:]
            skipped += discard

    def _reset_audioread_stream(self):
        state = self._audioread_state
        if state is None:
            raise NativeContractError('Audioread stream is closed')
        state['source'].close()
        state['source'] = self._audioread_source(self.path)
        state['iterator'] = iter(state['source'])
        state['pending'] = np.empty((0, state['source_channels']), np.float32)
        state['pending_output'] = np.empty((0, state['channels']), np.float32)
        state['source_eof'] = False
        state['empty_blocks'] = 0
        state['source_read'] = 0
        state['resampler'] = (None if state['source_rate'] == RATE else
            state['resampler_factory'](state['source_rate'], RATE, state['channels'],
                                       dtype='float32', quality='HQ'))
        state['position'] = 0
        state['generated'] = 0
        state['eof'] = False
        self._skip_audioread_frames(state['frame_offset'])

    def _pull_audioread_stream(self):
        state = self._audioread_state
        count = min(65536, state['window_frames']-state['source_read'])
        self._fill_audioread_pending(count)
        if len(state['pending']) < count:
            raise NativeContractError('Audioread ended before declared duration')
        decoded = state['pending'][:count]
        state['pending'] = state['pending'][count:]
        state['source_read'] += count
        if state['source_channels'] > 2:
            decoded = mono_downmix(decoded)
        last = state['source_read'] == state['window_frames']
        if state['resampler'] is not None:
            decoded = state['resampler'].resample_chunk(decoded, last=last)
        state['eof'] = last
        if (decoded.ndim != 2 or decoded.shape[1] != state['channels']
                or not np.isfinite(decoded).all()):
            raise NativeContractError('Invalid audioread resampler output')
        state['generated'] += len(decoded)
        return np.ascontiguousarray(decoded, dtype=np.float32)

    def _replay_audioread_stream_to(self, target):
        state = self._audioread_state
        while state['position'] < target:
            if not len(state['pending_output']):
                if state['eof']:
                    raise NativeContractError('Audioread stream ended before requested frame')
                state['pending_output'] = self._pull_audioread_stream()
            discard = min(target-state['position'], len(state['pending_output']))
            if not discard:
                raise NativeContractError('Audioread stream made no forward progress')
            state['pending_output'] = state['pending_output'][discard:]
            state['position'] += discard

    def _read_audioread_stream(self, start, count):
        state = self._audioread_state
        if state is None:
            raise NativeContractError('Audioread stream is closed')
        if start != state['position']:
            try:
                if start < state['position']:
                    self._reset_audioread_stream()
                self._replay_audioread_stream_to(start)
            except Exception as error:
                raise NativeContractError('Audioread stream could not reposition consistently') from error
        while len(state['pending_output']) < count and not state['eof']:
            decoded = self._pull_audioread_stream()
            if len(decoded):
                state['pending_output'] = (decoded if not len(state['pending_output']) else
                    np.concatenate((state['pending_output'], decoded), axis=0))
        if len(state['pending_output']) < count:
            raise NativeContractError('Incomplete audioread stream window')
        samples = state['pending_output'][:count]
        state['pending_output'] = state['pending_output'][count:]
        state['position'] += count
        if state['position'] == self.frames and state['complete_window']:
            extra = len(state['pending_output'])
            if extra > 2:
                raise NativeContractError('Audioread stream exceeded source duration')
            state['pending_output'] = np.empty((0, state['channels']), np.float32)
            while not state['eof']:
                extra += len(self._pull_audioread_stream())
                if extra > 2:
                    raise NativeContractError('Audioread stream exceeded source duration')
            if abs(state['generated']-state['expected_output_frames']) > 2:
                raise NativeContractError('Audioread stream duration mismatch')
        left = np.ascontiguousarray(samples[:, 0])
        right = (np.ascontiguousarray(samples[:, 1]) if self.channels == 2
                 else left.copy())
        return left, right

    def close(self):
        """Schließe aktive Decoder und gib blockweise Audioressourcen frei."""
        errors = []
        stream, self._soundfile_state = self._soundfile_state, None
        if stream is not None:
            try:
                stream['source'].close()
            except Exception as error:
                errors.append(error)
        audio_stream, self._audioread_state = self._audioread_state, None
        if audio_stream is not None:
            try:
                audio_stream['source'].close()
            except Exception as error:
                errors.append(error)
        if errors:
            raise NativeContractError('Audio reader cleanup failed') from errors[0]

    def __del__(self):
        try:
            self.close()
        except Exception:
            # Interpreter-Shutdown darf keine nativen Fehler weiterreichen.
            pass

    def _open_hpg(self):
        """Nutze HPG-Decoder ohne den vollständigen Track in RAM zu laden."""
        import soundfile as sf
        import soxr

        source_rate = source_channels = source_frames = bit_depth = None
        source = None
        try:
            info = sf.info(str(self.path))
            source_rate, source_channels, source_frames = int(info.samplerate), int(info.channels), int(info.frames)
            subtype = str(info.subtype)
            bit_depth = next((bits for marker, bits in (
                ('PCM_U8', 8), ('PCM_16', 16), ('PCM_24', 24),
                ('PCM_32', 32), ('FLOAT', 32), ('DOUBLE', 64)) if marker in subtype), 0)
            if not 0 < source_rate <= 384000 or not 1 <= source_channels <= 32 or source_frames < 1:
                raise NativeContractError('Unsupported fallback audio dimensions')
            self._is_mp3 = self.path.suffix.lower() == '.mp3' or getattr(info, 'format', None) == 'MP3'
            if self._is_mp3:
                source_frames = _mp3_frames(self.path, tuple(self.identity))
            if source_frames > source_rate * MAX_SECONDS:
                raise NativeContractError('Native reader duration exceeded')
            frame_offset = round(self.start_seconds * source_rate)
            window_frames = min(math.ceil(self.max_seconds * source_rate),
                                source_frames - frame_offset)
            if window_frames < 1:
                raise NativeContractError('Fallback audio window starts beyond source')
            source = sf.SoundFile(str(self.path))
            if int(source.samplerate) != source_rate or int(source.channels) != source_channels:
                raise NativeContractError('Fallback decoder metadata mismatch')
            source.seek(frame_offset)
            output_channels = 1 if source_channels > 2 else source_channels
            expected_output_frames = _resampled_frames(window_frames, source_rate)
            self.frames = min(expected_output_frames, math.ceil(self.max_seconds * RATE))
            stream_resampler = (soxr.ResampleStream(
                source_rate, RATE, output_channels, dtype='float32', quality='HQ')
                if source_rate != RATE else None)
            backend = ('hpg-libsndfile-mono-downmix-44100' if source_channels > 2 else
                       'hpg-libsndfile-soxr-hq-44100' if source_rate != RATE else
                       'hpg-libsndfile-pcm16-44100' if bit_depth != 16 else
                       'hpg-libsndfile')
            self._soundfile_state = dict(
                source=source, source_rate=source_rate, source_channels=source_channels,
                channels=output_channels, frame_offset=frame_offset, window_frames=window_frames,
                source_read=0, resampler=stream_resampler, resampler_factory=soxr.ResampleStream,
                pending=np.empty((0, output_channels), np.float32), position=0, generated=0,
                eof=False, expected_output_frames=expected_output_frames,
                complete_window=(frame_offset+window_frames == source_frames),
            )
            self.source_rate = source_rate
            self.source_channels = source_channels
            self.channels = output_channels
            self.bit_depth = bit_depth
            self.source_frames = source_frames
            self.backend = backend
            return
        except NativeContractError:
            if source is not None:
                source.close()
            raise
        except Exception:
            if source is not None:
                source.close()
                source = None
            self._open_audioread()

    def _open_audioread(self):
        import soxr

        source = None
        # Audioread zählt und streamt Decoderformate, die libsndfile nicht abdeckt.
        try:
            source_rate, source_channels, source_frames = self._count_audioread_frames()
            if (not 0 < source_rate <= 384000 or not 1 <= source_channels <= 32
                    or source_frames < 1 or source_frames > source_rate * MAX_SECONDS):
                raise NativeContractError('Unsupported fallback audio dimensions')
            frame_offset = round(self.start_seconds * source_rate)
            window_frames = min(math.ceil(self.max_seconds * source_rate),
                                source_frames - frame_offset)
            if window_frames < 1:
                raise NativeContractError('Fallback audio window starts beyond source')
            output_channels = 1 if source_channels > 2 else source_channels
            expected_output_frames = _resampled_frames(window_frames, source_rate)
            self.frames = min(expected_output_frames, math.ceil(self.max_seconds * RATE))
            source = self._audioread_source(self.path)
            if (int(source.samplerate) != source_rate
                    or int(source.channels) != source_channels):
                source.close()
                source = None
                raise NativeContractError('Audioread source changed between passes')
            resampler = (soxr.ResampleStream(
                source_rate, RATE, output_channels, dtype='float32', quality='HQ')
                if source_rate != RATE else None)
            backend = ('hpg-audioread-mono-downmix-44100' if source_channels > 2 else
                       'hpg-audioread-soxr-hq-44100' if source_rate != RATE else
                       'hpg-audioread-pcm16-44100')
            self._audioread_state = dict(
                source=source, iterator=iter(source), source_rate=source_rate,
                source_channels=source_channels, channels=output_channels,
                frame_offset=frame_offset, window_frames=window_frames, source_read=0,
                pending=np.empty((0, source_channels), np.float32), source_eof=False,
                empty_blocks=0,
                resampler=resampler, resampler_factory=soxr.ResampleStream,
                pending_output=np.empty((0, output_channels), np.float32),
                position=0, generated=0, eof=False,
                expected_output_frames=expected_output_frames,
                complete_window=(frame_offset+window_frames == source_frames),
            )
            self._skip_audioread_frames(frame_offset)
            bit_depth = 0
            self.source_rate = source_rate
            self.source_channels = source_channels
            self.channels = output_channels
            self.bit_depth = bit_depth
            self.source_frames = source_frames
            self.backend = backend
            return
        except NativeContractError:
            if source is not None:
                source.close()
            self._audioread_state = None
            raise
        except Exception as error:
            if source is not None:
                source.close()
            self._audioread_state = None
            raise NativeContractError('No HPG decoder accepts source format') from error

    def read(self, start, count):
        if (type(start) is not int or type(count) is not int or start < 0
                or not 1 <= count <= 512 or start + count > self.frames):
            raise NativeContractError('Invalid native reader window')
        if self._audioread_state is not None:
            return self._read_audioread_stream(start, count)
        if self._soundfile_state is not None:
            import soundfile as sf
            try:
                return self._read_soundfile_stream(start, count)
            except sf.LibsndfileError as error:
                if not self._is_mp3:
                    raise NativeContractError('SoundFile decode failed') from error
                # A seek can fail even after a successful linear count.
                dimensions = (self.channels, self.frames)
                self.close()
                self._open_audioread()
                if (self.channels, self.frames) != dimensions:
                    self.close()
                    raise NativeContractError('Incompatible MP3 fallback window') from error
                return self._read_audioread_stream(start, count)
        raise NativeContractError('No active audio stream')

    def metadata(self):
        if _source_identity(self.path) != self.identity:
            raise NativeContractError('Source changed during native reading')
        return dict(contract=CONTRACT, source_sample_rate=self.source_rate,
                    source_channels=self.source_channels, output_channels=self.channels,
                    source_bit_depth=self.bit_depth,
                    source_frames=self.source_frames,
                    output_sample_rate=RATE, output_frames=self.frames,
                    backend=self.backend)


class NativeAudioStream:
    """SoundFile-artige Leseansicht über den HPG-Reader."""
    subtype = 'PCM_16'

    def __init__(self, path, *, duration=None, offset=0.0, use_rekordbox=True):
        path = Path(path)
        if type(use_rekordbox) is not bool:
            raise NativeContractError('Invalid native reader selection')
        if (duration is not None
                and (not _finite_number(duration)
                     or duration <= 0)):
            raise NativeContractError('Invalid audio-reader duration')
        if (not _finite_number(offset)
                or offset < 0):
            raise NativeContractError('Invalid audio-reader offset')
        remaining = MAX_SECONDS - float(offset)
        if remaining <= 0:
            raise NativeContractError('Invalid audio-reader start/duration')
        limit = remaining if duration is None else min(remaining, float(duration))
        if limit <= 0:
            raise NativeContractError('Invalid audio-reader start/duration')
        self.reader = NativeAudioReader(None, path, max_seconds=limit,
                                        start_seconds=offset, use_rekordbox=False)
        self.frames = min(self.reader.frames, math.ceil(limit * RATE))
        self.samplerate = RATE
        self.channels = self.reader.channels
        self.backend = self.reader.backend
        self.position = 0
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
        return False

    def close(self):
        """Schließe den aktiven HPG-Decoder."""
        if self.closed:
            return
        try:
            self.reader.close()
        finally:
            self.closed = True

    def __len__(self):
        return self.frames

    def tell(self):
        if self.closed:
            raise NativeContractError('Audio reader is closed')
        return self.position

    def seek(self, frame):
        if self.closed or type(frame) is not int or not 0 <= frame <= self.frames:
            raise NativeContractError('Invalid audio-reader seek')
        self.position = frame
        return frame

    def read(self, count, *, dtype, always_2d):
        if (self.closed or dtype not in ('float32', 'int16') or always_2d is not True
                or type(count) is not int or count < 0):
            raise NativeContractError('Invalid audio-reader request')
        start = self.position
        end = min(self.frames, start + count)
        blocks = []
        position = self.position
        while position < end:
            amount = min(512, end-position)
            left, right = self.reader.read(position, amount)
            blocks.append(np.column_stack((left, right))[:, :self.channels])
            position += amount
        samples = np.concatenate(blocks, axis=0) if blocks else np.empty(
            (0, self.channels), dtype=np.float32)
        self.position = end
        self.backend = self.reader.backend
        if len(samples) != end-start:
            raise NativeContractError('Incomplete decoded audio window')
        if _source_identity(self.reader.path) != self.reader.identity:
            raise NativeContractError('Source changed during native audio read')
        if dtype == 'int16':
            return np.clip(np.rint(samples * 32768.0), -32768, 32767).astype(np.int16)
        return np.ascontiguousarray(samples, dtype=np.float32)
