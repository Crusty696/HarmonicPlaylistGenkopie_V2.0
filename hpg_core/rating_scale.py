"""Gemeinsame Hörnoten. 1 ist die schwächste und 5 die stärkste Wertung."""
import math
from numbers import Real

NOTES = (1, 2, 3, 4, 5)
NOTE_TEXT = frozenset(map(str, NOTES))
OPTIONAL_NOTE_TEXT = NOTE_TEXT | {""}
WEIGHTS = {"track_note": 25, "technik_note": 35, "gesamt_note": 40}


def _number(value, low, high):
    if (isinstance(value, bool) or not isinstance(value, Real)
            or not math.isfinite(value) or not low <= value <= high):
        raise ValueError(f"Wert außerhalb {low} bis {high}")
    return float(value)


def bounded_prediction(value):
    """Nur Regressionsausgaben dürfen über den Skalenrand hinausreichen."""
    return min(5., max(1., _number(value, -math.inf, math.inf)))


def grade_from_unit(value):
    return 1 + 4 * _number(value, 0, 1)


def unit_from_grade(value):
    return (_number(value, 1, 5) - 1) / 4


def weighted_grade(notes):
    if not WEIGHTS.keys() <= notes.keys():
        raise ValueError("Unvollständige Noten")
    return math.fsum(_number(notes[k], 1, 5) * w for k, w in WEIGHTS.items()) / 100


def hearing_grade(notes):
    values = {}
    for key in WEIGHTS:
        value = notes.get(key)
        if type(value) not in (int, str) or str(value) not in NOTE_TEXT:
            raise ValueError(f"Ungültige oder fehlende Note: {key}")
        values[key] = int(value)
    return weighted_grade(values)
