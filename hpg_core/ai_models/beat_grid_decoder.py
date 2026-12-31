"""Beatraster aus Beat-/Downbeat-Aktivierungen, ohne Aufruf von rekordbox.exe.

Eingang ist die Ausgabe der Beat-Modelle: 100 Felder je Sekunde, Spalte 0 fuer
Beats ohne Takt-Eins, Spalte 1 fuer die Takt-Eins. Angenommen wird ein im
Fenster konstantes Tempo im 4/4-Takt. Das Ergebnis ist ein Kandidat; die
Freigabe geben erst Modellvergleich und Audiopruefung der Analyse.
"""
from __future__ import annotations

import numpy as np


CONTRACT_VERSION = "hpg-beat-grid-constant-tempo-v1"
MAX_FRAMES = 6000
FRAME_RATE = 100.0
SAMPLE_RATE = 44100
_MIN_BPM, _MAX_BPM, _BPM_STEP = 70.0, 180.0, 0.05
_MIN_PEAK = 0.05          # unterhalb davon gilt ein Feld als stumm
_MIN_BEATS = 4
_HARMONIC_SHARE = 0.8     # das tiefste fast gleich starke Tempo ist der Grundschlag
_MIN_PULSE_STRENGTH = 0.5  # Anteil der Aktivierung, der phasengleich liegen muss
_SNAP_FRAMES = 7
_NO_GRID = {"bpm": 0.0, "grid": []}


def _coarse_pulse(salience: np.ndarray) -> tuple[float, float] | None:
    """Grundschlag als (Periode, erster Beat) in Feldern, sonst None."""
    weights = np.where(salience >= _MIN_PEAK, salience, 0.0)
    total = float(weights.sum())
    if total <= 0.0:
        return None
    frames = np.flatnonzero(weights)
    tempos = np.arange(_MIN_BPM, _MAX_BPM + _BPM_STEP / 2, _BPM_STEP)
    periods = 60.0 * FRAME_RATE / tempos
    angles = 2.0 * np.pi * frames[None, :] / periods[:, None]
    sums = np.exp(1j * angles) @ weights[frames]
    strength = np.abs(sums) / total
    best = float(strength.max())
    if best < _MIN_PULSE_STRENGTH:
        return None
    strong = np.flatnonzero(strength >= _HARMONIC_SHARE * best)
    # Erste zusammenhaengende Gruppe = tiefstes starkes Tempo; darin das Maximum.
    breaks = np.flatnonzero(np.diff(strong) > 1)
    group = strong[: breaks[0] + 1] if breaks.size else strong
    index = int(group[np.argmax(strength[group])])
    period = float(periods[index])
    offset = float(np.angle(sums[index]) / (2.0 * np.pi) * period) % period
    return period, offset


def _peak_near(salience: np.ndarray, center: float) -> tuple[float, float] | None:
    """Feldgenaue Spitze nahe center, per Parabel auf Bruchteile verfeinert."""
    first = max(0, int(round(center)) - _SNAP_FRAMES)
    last = min(len(salience), int(round(center)) + _SNAP_FRAMES + 1)
    if last <= first:
        return None
    index = first + int(np.argmax(salience[first:last]))
    height = float(salience[index])
    if height < _MIN_PEAK:
        return None
    shift = 0.0
    if 0 < index < len(salience) - 1:
        left, right = float(salience[index - 1]), float(salience[index + 1])
        curve = left - 2.0 * height + right
        if curve < 0.0:
            shift = float(np.clip(0.5 * (left - right) / curve, -0.5, 0.5))
    return index + shift, height


def decode(activations) -> dict:
    """Liefert {'bpm': float, 'grid': [{'pos': Sample, 'numBar': 1..4}]}."""
    values = np.asarray(activations, dtype=np.float64)
    if (values.ndim != 2 or values.shape[1] != 2 or not 1 <= len(values) <= MAX_FRAMES + 1
            or not np.isfinite(values).all()):
        raise ValueError("Invalid beat activations")
    salience = values.sum(axis=1)
    pulse = _coarse_pulse(salience)
    if pulse is None:
        return dict(_NO_GRID, grid=[])
    period, offset = pulse
    numbers, stamps, heights = [], [], []
    # Die zyklische Phase kann knapp unter einer vollen Periode liegen.
    # Dann fällt der vorige Puls nach derselben Rundung wie in _peak_near
    # noch auf Feld 0 und muss als möglicher Messpunkt berücksichtigt werden.
    first_number = -1 if round(offset - period) == 0 else 0
    for number in range(first_number, int((len(salience) - offset) / period) + 1):
        peak = _peak_near(salience, offset + number * period)
        if peak is not None:
            numbers.append(number)
            stamps.append(peak[0])
            heights.append(peak[1])
    if len(numbers) < _MIN_BEATS:
        return dict(_NO_GRID, grid=[])
    # Eine Gerade durch alle Spitzen: ein Tempo und ein Versatz fuer das Fenster.
    period, offset = np.polyfit(numbers, stamps, 1, w=np.sqrt(heights))
    first = int(np.ceil(-offset / period - 1e-9))
    last = int(np.floor((len(salience) - 1 - offset) / period + 1e-9))
    beats = [max(0.0, offset + number * period) for number in range(first, last + 1)]
    if len(beats) < _MIN_BEATS:
        return dict(_NO_GRID, grid=[])
    downbeat = np.zeros(4)
    counted = np.zeros(4)
    for place, stamp in enumerate(beats):
        center = int(round(stamp))
        downbeat[place % 4] += values[max(0, center - 2): center + 3, 1].max(initial=0.0)
        counted[place % 4] += 1
    one = int(np.argmax(downbeat / np.maximum(counted, 1)))
    return {
        "bpm": float(60.0 * FRAME_RATE / period),
        "grid": [{"pos": int(round(stamp / FRAME_RATE * SAMPLE_RATE)),
                  "numBar": (place - one) % 4 + 1}
                 for place, stamp in enumerate(beats)],
    }
