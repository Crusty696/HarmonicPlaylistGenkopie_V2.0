"""Ein konstantes Trackraster aus den Beatfenstern beider Modelle.

Fuer Tracks ohne Rekordbox-Raster. Die Fenster liegen an kickreichen Stellen
quer ueber den Track; eine gemeinsame Gerade durch alle Beats liefert Tempo
und Anker. Das Ergebnis ist ein Kandidat und wird erst nach der Kickpruefung
am Audio uebernommen. Die Takt-Eins kommt aus den Abschnittswechseln des ganzen
Lieds: Clubmusik wechselt ihre Abschnitte auf einer Eins. Ohne klare Aussage
der Abschnitte zaehlen die Stimmen beider Modelle; sie koennen zwei Schlaege
daneben liegen. Dieses Modul liest und schreibt keine Dateien.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import butter, sosfiltfilt

from .downbeat import (
    BEATGRID_MAX_INTERVAL_DEVIATION,
    BEATGRID_MIN_WINDOWS,
    DOWNBEAT_RELIABLE_MIN,
    EXACT_BEAT_SYNC_TOLERANCE_SECONDS,
)

_MAX_FIT_ERROR_SECONDS = 0.010   # 95 % aller Modellbeats, ein Modellfeld
_MAX_TEMPO_DRIFT = 0.005         # Gerade gegen Median der Fenstertempi
_MIN_BEAT_WINDOWS = 2            # die Kickpruefung bestaetigt danach alle drei Fenster
_MIN_DOWNBEAT_SHARE = 0.75        # Modellstimmen, wenn die Abschnitte nichts Klares sagen
_SECTION_BANDS = ((30, 130), (130, 500), (500, 2500), (2500, 9000))
_SECTION_BEATS = 8               # Vergleich zwei Takte davor gegen zwei Takte danach
_SECTION_CHANGES = 64
# Vorsprung der Eins vor dem zweitbesten Schlag. Gemessen am 27.12.2026 an 160
# Titeln mit bestaetigtem Rekordbox-Raster: 141 entschieden, davon 96,5 % richtig.
_MIN_SECTION_LEAD = 0.15
_MIN_SECTION_EVIDENCE = 8        # so viele gleich starke Wechsel muessen die Eins tragen


@dataclass(frozen=True)
class ModelGrid:
    bpm: float
    anchor_s: float      # erste Takt-Eins ab Trackbeginn
    confidence: float    # Anteil der Takt-Eins-Stimmen, unter 1
    beats_used: int
    gap_fit: bool = False


def section_votes(audio, sr, period, offset):
    """Stimmenanteil je Schlag mod 4 aus den staerksten Abschnittswechseln.

    Je Schlaggrenze zaehlt, wie stark sich die Bandenergie dort sprunghaft
    aendert und danach zwei Takte lang anders bleibt. Steht vor jedem Wechsel
    ein lauter Fuellschlag, teilen sich zwei Schlaege die Stimmen; dann fehlt
    der Vorsprung und die Abschnitte sagen nichts Klares.
    """
    first = -int(np.floor(offset / period))
    count = int((len(audio) / sr - (offset + first * period)) / period)
    if count < 8 * _SECTION_BEATS:
        return None
    edges = ((offset + (first + np.arange(count + 1)) * period) * sr).astype(int).clip(0, len(audio))
    strength = np.zeros(count)
    centre = np.arange(_SECTION_BEATS, count - _SECTION_BEATS)
    for low, high in _SECTION_BANDS:
        band = sosfiltfilt(butter(4, [low, high], fs=sr, btype="bandpass", output="sos"), audio)
        total = np.concatenate(([0.0], np.cumsum(band.astype(np.float64) ** 2)))
        level = 10 * np.log10((total[edges[1:]] - total[edges[:-1]]) / np.maximum(1, np.diff(edges)) + 1e-7)
        summed = np.concatenate(([0.0], np.cumsum(level)))
        before = summed[centre] - summed[centre - _SECTION_BEATS]
        after = summed[centre + _SECTION_BEATS] - summed[centre]
        step = np.abs(level[centre] - level[centre - 1])
        strength[centre] += np.sqrt(np.abs(after - before) / _SECTION_BEATS * step)
    votes, squares = np.zeros(4), np.zeros(4)
    for _ in range(_SECTION_CHANGES):
        beat = int(strength.argmax())
        if strength[beat] <= 0:
            break
        votes[(beat + first) % 4] += strength[beat]
        squares[(beat + first) % 4] += strength[beat] ** 2
        strength[max(0, beat - 3):beat + 4] = 0
    best = int(votes.argmax())
    if votes[best] ** 2 < _MIN_SECTION_EVIDENCE * squares[best] or squares[best] <= 0:
        return None  # ein einzelner grosser Wechsel beweist keine Eins
    return votes / votes.sum()


def section_downbeat(audio, sr, period, offset):
    """``(Schlag mod 4, Sicherheit)`` der Takt-Eins, ``None`` ohne klaren Vorsprung."""
    votes = section_votes(audio, sr, period, offset)
    if votes is None:
        return None
    second, best = np.sort(votes)[-2:]
    confidence = min(float(best), 0.99)
    if best - second < _MIN_SECTION_LEAD or confidence < DOWNBEAT_RELIABLE_MIN:
        return None
    return int(np.argmax(votes)), confidence


def _model_downbeat(beat_windows, beats, numbers):
    """``(Schlag mod 4, Sicherheit)`` aus den Stimmen beider Modelle in allen Fenstern."""
    for window in beat_windows:
        results = window.get("results") or []
        if window.get("status") != "evaluated" or len(results) != 2 or any(
                item.get("status") != "ok" or (item.get("decoder") or {}).get("status") != "ok"
                or item["decoder"].get("ambiguous") for item in results):
            return None
    votes = np.zeros(4)
    for number, beat in zip(numbers, beats):
        if beat["position"] == 1:
            votes[int(number) % 4] += 1
    if votes.sum() <= 0:
        return None
    one = int(np.argmax(votes))
    share = float(votes[one] / votes.sum())
    if share < _MIN_DOWNBEAT_SHARE:
        return None
    return one, min(share, 0.99)


def _unique_gap_fit(times, rough):
    """Resolve integer beat counts over long gaps, never discard a model window."""
    span = times[-1] - times[0]
    estimated = span * rough / 60.
    if not np.isfinite(estimated) or not 1 <= estimated <= 6000:
        return None
    # Include the two endpoint residuals when bounding integer counts.
    radius = int(np.ceil(estimated * _MAX_TEMPO_DRIFT)) + 1
    candidate = None
    for count in range(max(1, round(estimated) - radius), round(estimated) + radius + 1):
        numbers = np.rint((times - times[0]) * count / span)
        period, offset = np.polyfit(numbers, times, 1)
        if period <= 0 or abs(60. / period / rough - 1.) > _MAX_TEMPO_DRIFT:
            continue
        residual = np.abs(times - (offset + numbers * period))
        # This extra recovery path needs every beat within one model frame.
        if not np.all(residual <= _MAX_FIT_ERROR_SECONDS):
            continue
        if candidate is not None:
            return None
        candidate = period, offset, numbers
    return candidate


def fit_model_grid(beat_windows, audio, sr, *, attack_windows=None) -> ModelGrid | None:
    """None, sobald Schlaege oder Takt-Eins unsicher sind oder das Tempo schwankt.

    ``audio`` ist das ganze Lied; seine Abschnittswechsel bestimmen die Takt-Eins.
    """
    if len(beat_windows) != BEATGRID_MIN_WINDOWS:
        return None
    tempos, beats, covered = [], [], 0
    for window in beat_windows:
        decoders = [item["decoder"] for item in window.get("results") or []
                    if item.get("status") == "ok" and (item.get("decoder") or {}).get("status") == "ok"
                    and not item["decoder"].get("ambiguous")]
        covered += bool(decoders)
        for decoder in decoders:
            tempos.append(float(decoder["bpm"]))
            beats.extend(decoder["beats"])
    if covered < _MIN_BEAT_WINDOWS:
        return None
    if not beats or min(tempos) <= 0 or max(tempos) / min(tempos) - 1.0 > BEATGRID_MAX_INTERVAL_DEVIATION:
        return None
    rough = float(np.median(tempos))
    beats = sorted(beats, key=lambda beat: beat["time_s"])
    times = np.array([beat["time_s"] for beat in beats], dtype=np.float64)
    period = 60.0 / rough
    numbers = np.concatenate(([0.0], np.cumsum(np.round(np.diff(times) / period))))
    for _ in range(3):
        period, offset = np.polyfit(numbers, times, 1)
        numbers = np.round((times - offset) / period)
    error = np.abs(times - (offset + numbers * period))
    gap_fit = (period <= 0 or abs(60.0 / period / rough - 1.0) > _MAX_TEMPO_DRIFT
               or float(np.percentile(error, 95)) > _MAX_FIT_ERROR_SECONDS)
    if gap_fit:
        if attack_windows is None or covered != BEATGRID_MIN_WINDOWS:
            return None
        unique = _unique_gap_fit(times, rough)
        if unique is None:
            return None
        period, offset, numbers = unique
    if attack_windows is not None:
        refined = _fit_attack_times(attack_windows, sr, period, offset)
        if refined is None:
            return None
        period, offset = refined
        # Dieselben Modellschläge mit denselben Nummern müssen weiter passen.
        error = np.abs(times - (offset + numbers * period))
        if (abs(60.0 / period / rough - 1.0) > _MAX_TEMPO_DRIFT
                or float(np.percentile(error, 100 if gap_fit else 95)) > _MAX_FIT_ERROR_SECONDS):
            return None
    downbeat = section_downbeat(audio, sr, period, offset)
    if not gap_fit and downbeat is None:
        downbeat = _model_downbeat(beat_windows, beats, numbers)
    if downbeat is None:
        return None
    one, confidence = downbeat
    anchor = float((offset + one * period) % (4.0 * period))
    bpm = round(float(60.0 / period), 3)
    if gap_fit:
        from .audio_origin import _agrees
        if not _agrees(beat_windows, bpm, anchor):
            return None
    return ModelGrid(bpm, anchor, confidence, len(beats), gap_fit)


def common_phase(candidate, period, residuals):
    """Fit a single phase to three bass and three attack measurements, in seconds."""
    if (len(residuals) != 2 or any(len(rows) != BEATGRID_MIN_WINDOWS for rows in residuals)
            or not np.isfinite(period) or period <= 0 or not np.isfinite(candidate)):
        return None
    offsets = [v for rows in residuals for v in rows]
    if any(v is None or not np.isfinite(v) for v in offsets):
        return None
    low, high = min(offsets), max(offsets)
    tolerance = EXACT_BEAT_SYNC_TOLERANCE_SECONDS
    if high - low > 2 * tolerance:
        return None
    if max(abs(low), abs(high)) <= tolerance:
        return candidate
    # Minimise the worst residual. Never tune the two detectors separately.
    return float((candidate + (low + high) / 2) % period)


def _fit_attack_times(windows, sr, period, offset):
    """Nur eine gemeinsame Gerade durch alle drei gemessenen Anschläge.

    Die Phase der Faltung gilt für die Fenstermitte. Modellzeiten bestimmen
    die Schlagnummer, niemals die genaue Lage des Anschlags. Die Bestätigung
    außerhalb dieser Fenster übernimmt der Aufrufer.
    """
    from .downbeat import validate_beatgrid_windows
    from .grid_evidence import MAX_CONSTANT_OFFSET_MS

    if len(windows) != BEATGRID_MIN_WINDOWS:
        return None
    measurement = validate_beatgrid_windows(
        windows, sr, 60. / period, anchor=offset % period,
        collect_diagnostics=True, phase_method="native_attack_v1")
    if (measurement.windows_checked != BEATGRID_MIN_WINDOWS
            or len(measurement.window_diagnostics) != BEATGRID_MIN_WINDOWS):
        return None
    indices, attacks = [], []
    for row in measurement.window_diagnostics:
        if (row.signed_phase_error_ms is None
                or not abs(row.signed_phase_error_ms) <= MAX_CONSTANT_OFFSET_MS):
            return None
        middle = row.offset_seconds + row.duration_seconds / 2
        number = round((middle - offset) / period)
        indices.append(number)
        attacks.append(offset + number * period + row.signed_phase_error_ms / 1000.)
    if len(set(indices)) != BEATGRID_MIN_WINDOWS:
        return None
    slope, intercept = np.polyfit(indices, attacks, 1)
    residual = np.abs(np.asarray(attacks) - (intercept + slope * np.asarray(indices)))
    if (not np.isfinite(residual).all() or abs(slope / period - 1.) > _MAX_TEMPO_DRIFT
            or max(residual) > EXACT_BEAT_SYNC_TOLERANCE_SECONDS):
        return None
    return slope, intercept
