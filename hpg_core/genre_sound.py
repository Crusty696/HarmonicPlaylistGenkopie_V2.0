"""Vergleicht das Genre aus der Datei mit dem Klang: Psytrance oder Techno.

Feinere Genres trennt der Klang nicht verlaesslich (63 % richtig). Gemessen am
27.12.2026 an 1554 Titeln mit bestaetigtem Takt, Kuenstler zwischen Lernen und
Pruefen getrennt: 96 % richtig. Ab 95 % Sicherheit gibt es fuer 90 % der Titel
eine Aussage, davon stimmen 98 % mit der Datei ueberein. Das Genre aus der
Datei bleibt immer gueltig.
"""
import math

from .genres import PSYTRANCE_WORLD, TECHNO_WORLD, WORLD_BPM_HALF_MAX, genre_world

MIN_CERTAINTY = 0.95
FIELDS = ("energy", "bass_intensity", "brightness", "danceability", "avg_bass", "avg_mids",
          "avg_highs", "percussive_ratio", "spectral_flatness", "bpm")
_BIAS = -81.1238
_WEIGHTS = (
    -0.0625232, 0.0232166, 0.00546252, -0.445119, 0.177446, -0.329252,
    0.984024, -5.47609, -9.54987, 0.818706, 0.00391987, 0.0317106,
    -0.0329959, -0.0388724, -0.0245119, 0.0257438, -0.0368363, 0.00968789,
    0.0477693, 0.0649, 0.036696, -0.0026051, 0.00337896, -0.00508875,
    0.0388957, -0.0119912, 0.0116008, -0.0133918, -0.0144615, -0.058565,
    -0.0341104, -0.00288124, -0.00652325, -0.0928806, -0.0596029, -0.0880581,
)


def _values(track):
    if getattr(track, "beatgrid_status", "") != "verified":
        return None  # ohne bestaetigten Takt ist oft auch das Tempo falsch
    values = [getattr(track, name, None) for name in FIELDS]
    for name in ("mfcc_fingerprint", "timbre_fingerprint"):
        part = list(getattr(track, name, None) or ())
        if len(part) != 13:
            return None
        values += part
    try:
        values = [float(value) for value in values]
    except (TypeError, ValueError):
        return None
    tempo = FIELDS.index("bpm")
    if values[tempo] <= 0:
        return None
    if values[tempo] <= WORLD_BPM_HALF_MAX:  # halbiert erkanntes Tempo
        values[tempo] *= 2
    return values if all(map(math.isfinite, values)) else None


def sound_world(track):
    """``(Welt, Sicherheit)`` nach dem Klang, ``None`` ohne vollstaendige Messwerte."""
    values = _values(track)
    if values is None:
        return None
    score = _BIAS + sum(w * v for w, v in zip(_WEIGHTS, values, strict=True))
    certainty = 1 / (1 + math.exp(-min(500.0, abs(score))))
    return (PSYTRANCE_WORLD if score > 0 else TECHNO_WORLD), certainty


def genre_contradiction(track):
    """Welt nach dem Klang, wenn sie dem Genre aus der Datei sicher widerspricht."""
    if getattr(track, "genre_source", "") != "id3_tag":
        return None
    world = genre_world(track, by_tempo=False)
    sound = sound_world(track) if world in (PSYTRANCE_WORLD, TECHNO_WORLD) else None
    if sound is None or sound[1] < MIN_CERTAINTY or sound[0] == world:
        return None
    return sound[0]
