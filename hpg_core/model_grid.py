"""Ein konstantes Trackraster aus den Beatfenstern beider Modelle.

Fuer Tracks ohne Rekordbox-Raster. Die Fenster liegen an kickreichen Stellen
quer ueber den Track; eine gemeinsame Gerade durch alle Beats liefert Tempo
und Anker. Das Ergebnis ist ein Kandidat und wird erst nach der Kickpruefung
am Audio uebernommen. Dieses Modul liest und schreibt keine Dateien.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .downbeat import (
    BEATGRID_MAX_INTERVAL_DEVIATION,
    BEATGRID_MIN_WINDOWS,
    DOWNBEAT_RELIABLE_MIN,
)

_MAX_FIT_ERROR_SECONDS = 0.010   # 95 % aller Modellbeats, ein Modellfeld
_MAX_TEMPO_DRIFT = 0.005         # Gerade gegen Median der Fenstertempi
_MIN_DOWNBEAT_SHARE = 0.75


@dataclass(frozen=True)
class ModelGrid:
    bpm: float
    anchor_s: float      # erste Takt-Eins ab Trackbeginn
    confidence: float    # Anteil der Takt-Eins-Stimmen, unter 1
    beats_used: int


def fit_model_grid(beat_windows) -> ModelGrid | None:
    """None, sobald ein Modell fehlt, sich widerspricht oder das Tempo schwankt."""
    if len(beat_windows) != BEATGRID_MIN_WINDOWS:
        return None
    tempos, beats = [], []
    for window in beat_windows:
        results = window.get("results") or []
        if window.get("status") != "evaluated" or len(results) != 2:
            return None
        for item in results:
            decoder = item.get("decoder")
            if (item.get("status") != "ok" or not decoder
                    or decoder.get("status") != "ok" or decoder.get("ambiguous")):
                return None
            tempos.append(float(decoder["bpm"]))
            beats.extend(decoder["beats"])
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
    if period <= 0 or abs(60.0 / period / rough - 1.0) > _MAX_TEMPO_DRIFT:
        return None
    error = np.abs(times - (offset + numbers * period))
    if float(np.percentile(error, 95)) > _MAX_FIT_ERROR_SECONDS:
        return None
    votes = np.zeros(4)
    for number, beat in zip(numbers, beats):
        if beat["position"] == 1:
            votes[int(number) % 4] += 1
    if votes.sum() <= 0:
        return None
    one = int(np.argmax(votes))
    share = float(votes[one] / votes.sum())
    confidence = min(share, 0.99)
    if share < _MIN_DOWNBEAT_SHARE or confidence < DOWNBEAT_RELIABLE_MIN:
        return None
    anchor = float((offset + one * period) % (4.0 * period))
    return ModelGrid(round(float(60.0 / period), 3), anchor, confidence, len(beats))
