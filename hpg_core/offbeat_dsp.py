"""Psytrance-Bassmuster in drei unabhängig bestätigten 16-s-Fenstern.

Ein Bit je Sechzehntel zwischen zwei Kicks. 010 ist der isolierte Einsatz
auf der Achtel dazwischen. Unsichere Fenster sind kein Beleg für einen Wechsel.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.fft import rfft
from scipy.signal import resample_poly

from .ai_models import native_audio_phase
from .downbeat import (
    BEATGRID_MAX_PHASE_ERROR_SECONDS, BEATGRID_MIN_FOLD_LOCK,
    BEATGRID_MIN_WINDOWS, DOWNBEAT_RELIABLE_MIN,
)
from .models import is_nonnegative_finite
from .pair_candidates import _phrase_points_usable

_SECONDS = 16
_LIMIT_MS = BEATGRID_MAX_PHASE_ERROR_SECONDS * 1000
_OTHER = frozenset({"011", "101", "111"})
_UNKNOWN = ("unknown", ())
fs = 3000  # Feste Modellrate, die Merkmalsindizes unten sind in Samples definiert.


def window_starts(track) -> tuple[float, ...]:
    """Wähle Anfang, Mitte und Ende nur unter geeigneten Rastermessungen."""
    try:
        if not (
            track.beatgrid_status == "verified"
            and type(track.beatgrid_windows_checked) is int
            and track.beatgrid_windows_checked >= BEATGRID_MIN_WINDOWS
            and is_nonnegative_finite(track.beatgrid_max_phase_error_ms)
            and track.beatgrid_max_phase_error_ms <= _LIMIT_MS
            and is_nonnegative_finite(track.downbeat_confidence)
            and DOWNBEAT_RELIABLE_MIN <= track.downbeat_confidence <= 1
            and is_nonnegative_finite(track.bpm)
            and 124.5 <= track.bpm < 151.5
            and is_nonnegative_finite(track.duration)
            and is_nonnegative_finite(track.first_downbeat)
            and track.first_downbeat < track.duration
            and _phrase_points_usable(track)
        ):
            return ()
        windows = track.measurement_diagnostics["grid"]["window_diagnostics"]
    except (AttributeError, KeyError, TypeError, ValueError):
        return ()
    if not isinstance(windows, (list, tuple)):
        return ()
    candidates = sorted(
        float(row["offset_seconds"]) for row in windows
        if isinstance(row, dict)
        and row.get("reason") == "measured"
        and row.get("duration_seconds") == _SECONDS
        and is_nonnegative_finite(row.get("phase_error_ms"))
        and row["phase_error_ms"] <= _LIMIT_MS
        and is_nonnegative_finite(row.get("offset_seconds"))
        and row["offset_seconds"] + _SECONDS <= track.duration + 1.e-6
    )
    starts = []
    for offset in candidates:
        if not starts or offset >= starts[-1] + _SECONDS:
            starts.append(offset)
    if len(starts) < max(3, BEATGRID_MIN_WINDOWS):
        return ()
    return starts[0], starts[(len(starts) - 1) // 2], starts[-1]


def classify_patterns(patterns: tuple[str, ...]) -> str:
    if len(patterns) != 3:
        return "unknown"
    kinds = set(patterns)
    if kinds == {"010"}:
        return "offbeat"
    if kinds <= _OTHER:
        return "other"
    if "010" in kinds and kinds - {"010"} <= _OTHER:
        return "mixed"
    return "unknown"


def _confirmed(audio, rate, beat, anchor, cancelled):
    """Prüfe die gesamte Messung und jede Vierergruppe inklusive Rest am Ende."""
    def matches(samples, expected, count):
        phase, lock = native_audio_phase.measure(
            samples, rate, beat, expected, minimum_beats=count,
        )
        return (
            phase is not None and lock >= BEATGRID_MIN_FOLD_LOCK
            and abs((phase - expected + beat / 2) % beat - beat / 2) <= BEATGRID_MAX_PHASE_ERROR_SECONDS
        )

    if not matches(audio, anchor, 8):
        return False
    size = math.ceil(4 * beat * rate)
    starts = list(range(0, len(audio) - size + 1, size))
    if not starts:
        return False
    if starts[-1] != len(audio) - size:
        starts.append(len(audio) - size)
    return all(
        not cancelled() and matches(audio[i:i + size], (anchor - i / rate) % beat, 4)
        for i in starts
    )


def folded(y, sr, beat, start):
    """Jeden vollständigen Schlag separat ausschneiden, nicht über die Kante rollen."""
    div = math.gcd(fs, sr)
    mono = resample_poly(y, fs // div, sr // div).astype("f")
    starts = np.arange(start, len(y) / sr - beat, beat)
    return mono[np.rint(fs * starts[:, None]).astype(int) + np.arange(int(fs * beat) - 1)]


def _remove_kick(x, beat):
    """Gedämpfte Schwingung vor der ersten Bassnote anpassen und ausblenden."""
    times = np.arange(x.shape[1]) / fs
    use = (times >= .036) & (times < min(.084, .25 * beat - .016))
    tau = np.array([.042, .085, .16])[:, None]
    frequencies = np.arange(36, 91, 2)

    def basis(t):
        angle = 2 * np.pi * frequencies[:, None] * t
        envelope = np.exp(-(t[None, :] - .055) / tau[:, None, :])
        wave = np.stack((np.sin(angle), np.cos(angle)), axis=1)
        return (envelope[:, :, None, :] * wave).reshape(-1, 2, len(t)).astype("f")

    functions = basis(times[use])
    inverse = np.linalg.pinv(functions).astype("f")
    fit = x[:, use]
    coefficients = (fit @ inverse.reshape(len(functions), -1, 2).transpose(1, 0, 2).reshape(
        fit.shape[1], -1)).reshape(len(x), len(functions), 2)
    prediction = np.einsum("bki,kij->bkj", coefficients, functions)
    error = ((prediction - fit[:, None, :]) ** 2).mean(2)
    best = error.argmin(1)
    rows = np.arange(len(x))
    strength = np.clip(1 - error[rows, best] / (1.e-8 + (fit ** 2).mean(1)), 0, 1)
    gain = .85 * np.clip((strength - .65) / .25, 0, 1)
    early = times < min(beat * .48, .19)
    t = times[early]
    fade = np.clip((t - .045) / .024, 0, 1) * np.clip((t[-1] - t) / .04, 0, 1)
    tail = np.einsum("bi,bij->bj", coefficients[rows, best], basis(t)[best])
    result = x.copy()
    result[:, early] -= tail * fade * gain[:, None]
    return result


def _bands(spectrum):
    return np.stack([
        np.linalg.norm(spectrum[..., i:j], axis=-1)
        for i, j in ((2, 9), (9, 16), (16, 25), (25, 40), (40, 61))
    ], axis=-1)


def _indicators(x, beat):
    """Pro Sechzehntel Spektrum, Pegelanstieg, Phasenwechsel und Wiederholung."""
    x = x / np.sqrt((x * x).mean() + 1.e-12)
    offsets = np.array([-.44, -.29, -.11, .07, .22, .4, .56, .70])
    at = np.rint((np.arange(1, 4)[:, None] + offsets) * (beat / 4) * fs).astype(int)
    radius = min(78, x.shape[1] - 1 - at.max())
    frames = x[:, at[:, :, None] + np.arange(-radius, radius + 1)]
    tapered = frames * np.hanning(frames.shape[-1]).astype("f")
    spectrum = np.abs(rfft(tapered, n=256, axis=-1))[..., :61] / max(radius, 1)
    bands = _bands(spectrum)
    pre = np.median(spectrum[:, :, :3, :], axis=2)
    post = np.median(spectrum[:, :, -4:, :], axis=2)
    gain = _bands(np.maximum(post - pre, 0))
    loss = _bands(np.maximum(pre - post, 0))
    novelty = gain / (.035 + _bands(post))
    minimum = bands[:, :, 1:4, 0].min(2)
    peak = bands[:, :, 4:, 0].max(2)
    contrast = (peak - minimum) / (.04 + peak + minimum)

    # Fehler der vor der Note geschätzten Periodenlänge nach dem Einsatz.
    def prediction_error(i):
        lag = np.arange(32, 94, 2)
        pos = at[:, 2, None, None] + np.arange(i, i + 72)[None, None, :]
        ref = x[:, pos]
        src = x[:, pos - lag[None, :, None]]
        return np.mean((ref - src) ** 2, axis=-1) / (np.mean(ref ** 2 + src ** 2, axis=-1) + .01)

    before = prediction_error(-83)
    after = prediction_error(38)
    best = np.argmin(before, axis=-1)
    excess = np.take_along_axis(after, best[..., None], axis=-1)[..., 0] - before.min(-1)
    p1 = pre[:, :, 2:10].argmax(-1)
    p2 = post[:, :, 2:10].argmax(-1)

    # Ähnlichkeit mit dem mittleren Einsatz mit höchstens 8 ms Versatz.
    ref = x[:, at[1, 3] + np.arange(0, 174, 2)]
    idx = at[:, 3, None, None] + np.arange(-24, 25, 4)[None, :, None] + np.arange(0, 174, 2)
    nearby = x[:, idx]
    corr = (nearby * ref[:, None, None, :]).sum(-1) / np.sqrt(
        (ref ** 2).sum(-1)[:, None, None] * (nearby ** 2).sum(-1) + 1.e-7)
    shape = np.stack([
        contrast, excess, before.min(-1), after.min(-1), p2, np.abs(p1 - p2), corr.max(-1),
    ], axis=-1)
    features = np.concatenate([bands.reshape(len(x), 3, -1), gain, loss, novelty, shape], axis=-1)
    return np.concatenate([np.median(features, axis=0), np.std(features, axis=0)], axis=-1).astype("f")


def extract(x, beat):
    """Reihenfolge ist Teil des Modells. Erst Rohsignal, dann mit Kick-Abzug."""
    return np.stack([_indicators(x, beat), _indicators(_remove_kick(x, beat), beat)])


def classify(track, cancelled=lambda: False) -> tuple[str, tuple[str, ...]]:
    """Liest nur die gewählten Stellen. Bei fehlender Evidenz bleibt der Stil offen."""
    starts = window_starts(track)
    if not starts or cancelled():
        return _UNKNOWN
    path = Path(track.filePath)
    beat = 60 / track.bpm
    features = []
    try:
        initial = path.stat()
        with sf.SoundFile(path) as source:
            rate = source.samplerate
            if source.channels not in (1, 2) or not 8000 <= rate <= 384000:
                return _UNKNOWN
            for second in starts:
                frame = round(rate * second)
                if cancelled() or source.seek(frame) != frame:
                    return _UNKNOWN
                y = source.read(rate * _SECONDS, dtype="float32", always_2d=True).mean(axis=1)
                if len(y) != rate * _SECONDS or not np.isfinite(y).all():
                    return _UNKNOWN
                anchor = (track.first_downbeat - second) % beat
                if not _confirmed(y, rate, beat, anchor, cancelled):
                    return _UNKNOWN
                bank = folded(y, rate, beat, anchor)
                if len(bank) < 12:
                    return _UNKNOWN
                features.append(extract(bank, beat))
        final = path.stat()
    except (OSError, sf.SoundFileError):
        return _UNKNOWN
    if (initial.st_size, initial.st_mtime_ns) != (final.st_size, final.st_mtime_ns):
        return _UNKNOWN
    if cancelled() or not np.isfinite(features).all():
        return _UNKNOWN
    from .offbeat_model import predict
    patterns = tuple(format(bitmask, "03b") for bitmask in predict(np.stack(features)))
    return classify_patterns(patterns), patterns
