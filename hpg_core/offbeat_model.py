"""Drei Bassanschläge pro Schlag, entsprechend dem eingefrorenen Plus-Versuch.

Die Datei enthält nur numerische Baumknoten. Sie benötigt weder Pickle noch
eine lokale Trainingsumgebung. Erst die optionale Messung lädt das Modell.
"""
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import numpy as np

MODEL_HASH = "485690cff28497810ef56765324091328dcc05b09c7f0983644aa1eef2f566a7"


@lru_cache(maxsize=1)
def _trees():
    payload = (Path(__file__).parent / "data" / "offbeat_plus_v1.npz").read_bytes()
    if sha256(payload).hexdigest() != MODEL_HASH:
        raise ValueError("Offbeat-Modell fehlt oder wurde verändert.")
    with np.load(BytesIO(payload), allow_pickle=False) as model:
        return tuple(model[name] for name in (
            "roots", "left", "right", "feature", "threshold", "probability", "depth"
        ))


def predict(features) -> tuple[int, ...]:
    """Bit 4, 2 und 1 stehen für die drei Sechzehntel nach der Kick."""
    x = np.asarray(features, dtype=np.float32)
    if x.ndim != 4 or x.shape[1:] != (2, 3, 124) or not len(x) or not np.isfinite(x).all():
        raise ValueError("Ungültige Messwerte für die Offbeat-Erkennung.")
    roots, left, right, feature, threshold, probability, depth = _trees()
    x = x.reshape(len(x), -1)
    rows = np.arange(len(x))[:, None]
    nodes = roots[None, :]
    # Blätter verweisen auf sich selbst. Alle Fenster und Bäume parallel auswerten.
    for _ in range(int(depth)):
        low = x[rows, feature[nodes]] <= threshold[nodes]
        nodes = np.where(low, left[nodes], right[nodes])
    active = probability[nodes].mean(axis=1) >= 0.5
    return tuple(int(value) for value in active @ np.array([4, 2, 1]))
