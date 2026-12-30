"""Kickreiche Messfenster und Bewertung eines Rekordbox-Rasters je Track.

Hintergrund (Messung 2026-12-06 an 40 Tracks): Die feste Fensterwahl
(Anfang, Mitte, Ende) trifft Intros und Breakdowns ohne Kick, und die
Bass-Fold-Messung liegt je nach Kickform um 7 bis 34 ms neben dem
Kickanfang. Rekordbox-Raster bestanden deshalb nicht, obwohl sie auf den
Kickanfang gesetzt sind. Dieses Modul misst deshalb

* nur in Fenstern, in denen jede Sekunde kraeftige Bassenergie hat, und
* zusaetzlich mit der Attack-Messung (``native_attack_v1``), die den
  Kickanfang trifft und keine Rekordbox-Programmdatei braucht.

Die 6-ms-Grenze bleibt unveraendert. Ein konstanter Versatz (typisch bei
MP3 durch Encoder-/Decoderverzoegerung) wird nur dann als Korrektur
gemeldet, wenn er in allen Fenstern gleich ist. Ein schwankender Versatz
bleibt abgelehnt. Das Modul liest und schreibt keine Dateien.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .ai_models.native_evidence_energy import eligible_starts, second_energy
from .downbeat import (
    BEATGRID_MIN_WINDOWS,
    EXACT_BEAT_SYNC_TOLERANCE_SECONDS,
    validate_beatgrid_windows,
)

WINDOW_SECONDS = 16.0
# Groesster Versatz, der noch als Decoder-/Encoderverzoegerung gilt. Gemessen
# wurden 16,8 bis 26,6 ms. Groessere konstante Abweichungen sind eher ein von
# Hand verschobenes Raster und werden nicht still ausgeglichen.
MAX_CONSTANT_OFFSET_MS = 40.0
METHODS = ('native_attack_v1', 'bass_fold')


@dataclass(frozen=True)
class GridEvidence:
    """Ergebnis der Bewertung eines Rasters an kickreichen Fenstern."""

    verdict: str  # aligned | constant_offset | rejected | unmeasurable
    method: str | None
    offset_ms: float
    max_error_ms: float
    window_starts: tuple[float, ...]


class ReferenceGrid(list):
    """Rekordbox-Raster (Liste aus ``{'time','beat'}``) mit Messkontext.

    Eine echte ``list``, damit alle bestehenden Pruefungen unveraendert
    greifen. Die Zusatzfelder tragen die je Track gewaehlte Messung durch
    Tempo- und Ankerauswahl, ohne deren Signaturen zu aendern:

    * ``phase_method``: Messverfahren, mit dem das Raster geprueft wird.
    * ``window_starts``: kickreiche Pruefstarts (Sekunden) oder ``None``.
    * ``offset_ms``: festgestellter, bereits eingerechneter Versatz.
    * ``verdict``: Ergebnis aus ``evaluate_grid``.
    """

    phase_method = 'bass_fold'
    window_starts = None
    offset_ms = 0.0
    verdict = 'unmeasured'


def shift_grid(grid, offset_ms: float) -> 'ReferenceGrid':
    """Alle Ticks um ``offset_ms`` verschieben (negativ = frueher).

    Ticks, die vor den Audiostart rutschen, entfallen: ein negativer Anker
    verletzt den Mess- und Cache-Vertrag. Die Taktphase bleibt erhalten.
    """
    seconds = float(offset_ms) / 1000.0
    return ReferenceGrid(
        {**point, 'time': float(point['time']) + seconds} for point in grid
        if float(point['time']) + seconds >= 0.0
    )


def shift_phrases(phrases, offset_ms: float, *, duration: float = float("inf")):
    """Phrasen verschieben und auf die dekodierte Audiodauer begrenzen."""
    seconds = float(offset_ms) / 1000.0
    shifted = []
    for phrase in phrases:
        start = max(0.0, float(phrase['start_s']) + seconds)
        end = min(duration, float(phrase['end_s']) + seconds)
        if end > start:
            shifted.append({**phrase, 'start_s': start, 'end_s': end})
    return shifted


def shift_cues(cues, offset_ms: float, *, duration: float = float("inf")):
    """Cue-Zeiten in Sekunden verschieben (Kopie).

    Erkennt sowohl rohe Rekordbox-Cues (``position``) als auch normalisierte
    Cues (``t``); Eintraege ohne Zeit bleiben unveraendert.
    """
    seconds = float(offset_ms) / 1000.0
    shifted = []
    for cue in cues or []:
        key = 't' if cue.get('t') is not None else (
            'position' if cue.get('position') is not None else None)
        if key is None:
            shifted.append(dict(cue))
            continue
        time_s = max(0.0, float(cue[key]) + seconds)
        if time_s <= duration:
            shifted.append({**cue, key: time_s})
    return shifted


def pick_kick_rich_starts(
    energy, span: float = WINDOW_SECONDS, count: int = BEATGRID_MIN_WINDOWS,
    *, exclude=(),
) -> tuple[float, ...] | None:
    """Waehlt ``count`` ueberlappungsfreie Starts, verteilt ueber den Track.

    Nur Starts, deren Fenster in jeder Sekunde kraeftige Bassenergie hat
    (``eligible_starts``). ``None``, wenn weniger als ``count`` getrennte
    Fenster existieren; dann bleibt der Track ungemessen statt geraten.
    """
    eligible = sorted(start for start in eligible_starts(energy, span)
                      if all(abs(start - used) >= span for used in exclude))
    if len(eligible) < count:
        return None
    chosen: list[int] = []
    for quantile in np.linspace(0.05, 0.95, count):
        target = eligible[int(quantile * (len(eligible) - 1))]
        index = eligible.index(target)
        for start in eligible[index:] + eligible[:index][::-1]:
            if all(abs(start - other) >= span for other in chosen):
                chosen.append(start)
                break
    if len(chosen) != count:
        # Die Quantile können ein passendes Fensterpaar zerschneiden.
        # Bei gleicher Länge lässt der früheste freie Start maximalen Restplatz.
        chosen.clear()
        for start in eligible:
            if not chosen or start - chosen[-1] >= span:
                chosen.append(start)
                if len(chosen) == count:
                    break
        if len(chosen) != count:
            return None
    return tuple(float(start) for start in sorted(chosen))


def kick_rich_starts_for_audio(audio, sr: int, span: float = WINDOW_SECONDS):
    """Bequemer Einstieg: Energie je Sekunde berechnen und Starts waehlen."""
    return pick_kick_rich_starts(second_energy(audio, sr), span)


def evaluate_grid(
    windows: list[tuple[float, np.ndarray]], sr: int, bpm: float, anchor: float,
    *, grid_times: list[float] | None = None,
) -> GridEvidence:
    """Bewertet ein Raster an vorgegebenen Fenstern mit beiden Messverfahren.

    ``aligned``: mindestens ein Verfahren haelt die 6-ms-Grenze in allen
    Fenstern. ``constant_offset``: in allen Fenstern gleicher Versatz
    (Streuung innerhalb 6 ms) bis ``MAX_CONSTANT_OFFSET_MS``. Sonst
    ``rejected``; ``unmeasurable`` nur, wenn kein Verfahren genug Fenster
    messen konnte.
    """
    starts = tuple(float(offset) for offset, _ in windows)
    # Die Attack-Messung trifft den Kickanfang, auf den Rekordbox das Raster
    # setzt, und entscheidet allein, sobald sie messen kann. Die Bass-Fold-
    # Messung liegt je nach Kickform 7 bis 34 ms daneben; ihr "verified" kann
    # einen MP3-Versatz zufaellig aufheben. Sie dient nur als Rueckfall, wenn
    # die Attack-Messung gar nichts messen konnte.
    for method in METHODS:
        result = validate_beatgrid_windows(
            windows, sr, bpm, anchor=anchor, grid_times=grid_times,
            collect_diagnostics=True, phase_method=method,
        )
        if result.status not in {'verified', 'mismatch'}:
            continue  # nicht messbar: naechstes Verfahren
        if result.status == 'verified':
            return GridEvidence(
                'aligned', method, 0.0, result.max_phase_error_ms, starts,
            )
        center = result.phase_center_ms
        if (result.phase_pattern == 'consistent_offset'
                and center is not None and math.isfinite(center)
                and EXACT_BEAT_SYNC_TOLERANCE_SECONDS * 1000.0
                < abs(center) <= MAX_CONSTANT_OFFSET_MS):
            return GridEvidence(
                'constant_offset', method, float(center),
                result.max_phase_error_ms, starts,
            )
        return GridEvidence('rejected', method, 0.0, result.max_phase_error_ms, starts)
    return GridEvidence('unmeasurable', None, 0.0, -1.0, starts)
