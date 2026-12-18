"""Lokale Hörtest-Heuristiken. Keine Freigabe für die Standardplanung."""
from __future__ import annotations

import math

import numpy as np
from scipy.signal import butter, sosfilt

from .models import seconds_per_bar
from .pair_candidates import _renderer_source_b_rate


def _boundaries(track, start, bar):
    """Nur lokal beobachtete Abschnittsgrenzen und bestätigte PSSI-Punkte."""
    times = [s.get("start_time") for s in getattr(track, "sections", ()) if isinstance(s, dict)]
    if getattr(track, "verified_pssi_phrase_grid", False):
        times.extend(track.phrase_grid)
    return {(t - start) / bar for t in times
            if isinstance(t, (int, float)) and math.isfinite(t) and t >= 0}


def choose_swap(a, b, pc) -> float:
    """Zusätzliche Variante neben der Mitte, ohne die Mixpunkte zu verschieben."""
    if not all(math.isfinite(x) and x > 0 for x in (a.bpm, b.bpm, pc.overlap_sec)):
        raise ValueError("Tempo und Blendenlänge müssen positiv und endlich sein")
    bar = seconds_per_bar(a.bpm)
    rate = _renderer_source_b_rate(a.bpm, b.bpm, pc.bpm_relation)
    length = pc.overlap_sec / bar
    points_a = _boundaries(a, pc.t_out, bar)
    points_b = _boundaries(b, pc.t_in, bar * rate)

    def priority(i):
        # Eine zeitgleiche Grenze beider Decks ist aussagekräftiger als
        # eine einzelne. Sonst Viertel der Blende als rhythmische Alternative.
        matches = sum(any(abs(t - i) < 0.125 for t in points)
                      for points in (points_a, points_b))
        return -matches, abs(min(i, length - i) - length / 4), i

    options = [i for i in range(1, min(pc.blend_bars, math.floor(length + 1e-6)))
               if abs(i - length / 2) >= 0.49]
    return min(options, key=priority) / length if options else 0.5


def _power(audio, edges):
    # Kanalenergien mitteln, damit gegenphasige Stereosignale erhalten bleiben.
    squares = np.einsum("ij,ij->i", audio, audio, dtype=np.float64) / audio.shape[1]
    return np.add.reduceat(squares[:edges[-1]], edges[:-1]) / np.diff(edges)


def _db(power):
    return 10 * np.log10(np.maximum(power, 1e-12))


def _pulse_continuity(bass):
    """Bewerte den schwächsten halben Takt im gesamten Hörfenster."""
    # Jeder Start auf einer Sechzehntelposition ist zulässig. Über zwei
    # Schläge mitteln, damit ein einzelnes Fill den Puls nicht auslöscht.
    windows = np.lib.stride_tricks.sliding_window_view(bass, 8)
    pattern = (windows[:, :4] + windows[:, 4:]) / 2
    power = pattern.sum(axis=1)
    # Ein flacher Dauerton und eine Basspause verlieren beide den Akzent.
    # Der lokale Nenner begrenzt die Skala, der typische Pegel verhindert
    # einen scheinbar kräftigen Puls in fast lautlosen Resten.
    typical = max(float(np.median(power)), 1e-12)
    accents = np.ptp(pattern, axis=1) / np.maximum(power, typical * 0.25)
    strength = np.clip(accents / 0.25, 0.0, 1.0)
    # Kein Aufsummieren von Abzügen je Takt. Ein kurzer Einbruch bleibt
    # auch in langen Blenden sichtbar, ohne die gesamte Wertung zu nullen.
    return 0.7 * strength.min() + 0.3 * strength.mean()


def _handover(power, bass, highs, start, swap, end):
    """Pegel und Beatmuster beiderseits von Einsatz, Basswechsel und Ausstieg."""
    width = min(32, start, swap-start, end-swap, len(power)-end)
    width -= width % 4
    if width < 4:
        raise ValueError("Zu wenig Material für die Übergabe")

    def difference(at):
        left, right = slice(at-width, at), slice(at, at+width)
        # Relative Bandenergie und die Form eines Schlags sind pegelunabhängig.
        changes = []
        for band in (power, bass, highs):
            changes.append(abs(float(_db(band[left].mean()) - _db(band[right].mean()))))
        def pattern(part):
            beats = bass[part].reshape(-1, 4).mean(axis=0)
            return beats / max(beats.sum(), 1e-12)
        shape = 1 - min(1., float(np.abs(pattern(left)-pattern(right)).sum()) / 2)
        return math.exp(-sum(changes) / 18) * shape

    return dict(zip(("entry", "handover", "exit"), map(difference, (start, swap, end)), strict=True))


def evaluate_mix(audio, sr, bpm, start, duration, swap_fraction) -> dict[str, float]:
    """Bewerte den fertigen Mix ab Blendenstart (Sekunden) mit Vor- und Nachlauf.

    Die Skalen sind explizite Pilotannahmen, keine trainierten Hörnoten.
    Ungenügendes Material ist kein erfolgreicher Übergang.
    """
    if swap_fraction is None:
        swap_fraction = 0.5  # dieselbe Voreinstellung wie im Renderer
    samples = np.asarray(audio)
    if samples.ndim == 1:
        samples = samples[:, None]
    if (samples.ndim != 2 or samples.shape[1] not in (1, 2)
            or not np.issubdtype(samples.dtype, np.floating)
            or not all(math.isfinite(x) for x in (sr, bpm, start, duration, swap_fraction))
            or sr < 1000 or bpm <= 0 or duration <= 0 or not 0 < swap_fraction < 1):
        raise ValueError("Ungültige Audiodaten oder Blendenparameter")

    bar = seconds_per_bar(bpm)
    swap = start + duration * swap_fraction
    end = start + duration
    side = min(4, math.floor(min(swap - start, end - swap) / bar + 1e-6))
    before = min(4, math.floor(start / bar + 1e-6))
    after = min(8, math.floor((len(samples) / sr - end) / bar + 1e-4))
    if min(side, before, after) < 1 or bar * sr < 16:
        raise ValueError("Zu wenig Vorlauf, Blende oder Nachlauf für Groove-Vergleich")

    # Sechzehntel am Basswechsel verankern. Randfenster dürfen wegen
    # der Sample-Rundung um höchstens ein Sample abweichen.
    step = bar * sr / 16
    left = round((swap - start) * sr / step)
    right = round((end - swap) * sr / step)
    center = before * 16 + left
    stop = center + right
    edges = np.rint(swap * sr + np.arange(-center, right + after * 16 + 1) * step).astype(int)
    if edges[0] < -1 or edges[-1] > len(samples) + 1:
        raise ValueError("Messfenster außerhalb des Clips")
    edges = edges.clip(0, len(samples))
    window = samples[edges[0]:edges[-1]]
    edges -= edges[0]
    if not np.isfinite(window).all():
        raise ValueError("Messfenster enthält keine verwertbaren Audiodaten")

    power = _power(window, edges)
    if not np.isfinite(power).all() or power.mean() < 1e-10:
        raise ValueError("Messfenster zu leise für Groove-Vergleich")
    bass = _power(sosfilt(butter(2, 140, fs=sr, output="sos"), window, axis=0), edges)
    highs = _power(sosfilt(butter(2, min(2000, sr * 0.35), btype="highpass",
                                  fs=sr, output="sos"), window, axis=0), edges)
    span = side * 16
    incoming = slice(center - span, center)
    outgoing = slice(center, center + span)

    def accents(part):
        beats = bass[part].reshape(-1, 4)
        return (beats / np.maximum(beats.sum(axis=1, keepdims=True), 1e-12)).mean(axis=0)

    first, second = accents(incoming), accents(outgoing)
    rhythm = max(0.0, 1 - np.abs(first - second).sum() / 2)
    # Gleichförmige Flächen sind kein Nachweis für identische Bassakzente.
    pulse = min(1.0, min(np.ptp(first), np.ptp(second)) / 0.25)
    contrast = _db(highs) - _db(power)
    timbre = math.exp(-abs(contrast[incoming].mean() - contrast[outgoing].mean()) / 12)

    # Halb-Takte erfassen Aussetzer auch fern vom eigentlichen Basswechsel.
    envelope = _db(np.convolve(power, np.ones(8) / 8, mode="valid"))
    loss = max(0.0, np.median(envelope) - np.min(envelope))
    energy = math.exp(-loss / 12)
    post_drop = max(0.0, _db(bass[stop - span:stop].mean()) - _db(bass[stop:].mean()))
    measurements = dict(rhythm=float(rhythm), energy=float(energy), timbre=float(timbre),
                        post_drop_db=float(post_drop), pulse=float(pulse),
                        continuity=float(_pulse_continuity(bass)))
    return dict(quality=mix_quality(measurements), **measurements,
                **_handover(power, bass, highs, before * 16, center, stop))


def mix_quality(metrics):
    # Zusammenwirken und schwächstes Glied, damit gleichmäßiger Pegel
    # einen Rhythmusbruch nicht vollständig aufwiegt.
    factors = [metrics["rhythm"] * (0.5 + 0.5 * metrics["pulse"]), metrics["timbre"],
               metrics["energy"], math.exp(-metrics["post_drop_db"] / 6), metrics["continuity"]]
    return 0.7 * math.prod(factors) ** (1 / len(factors)) + 0.3 * min(factors)
