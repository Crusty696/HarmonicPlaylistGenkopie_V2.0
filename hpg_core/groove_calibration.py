"""Vorhersagen auf der Hörskala, getrennt von direkten Hörurteilen."""
import math
from collections import Counter, defaultdict
from itertools import combinations

import numpy as np

from .rating_scale import (WEIGHTS, bounded_prediction, grade_from_unit, hearing_grade,
                           unit_from_grade, weighted_grade)

FEATURES = ("local", "rhythm", "energy", "timbre", "pulse", "continuity", "bass_retention")
VERSION = "hpg-groove-grades-v3"
LEGACY_VERSION = "hpg-groove-grades-v2"
BOUNDARIES = ("entry", "handover", "exit")


def feature_grades(local, metrics):
    drop = metrics["post_drop_db"]
    if isinstance(drop, bool) or not math.isfinite(drop) or drop < 0:
        raise ValueError("Ungültiger Bassverlust")
    grades = {name: grade_from_unit(value) for name, value in zip(
        FEATURES, (local, *(metrics[k] for k in FEATURES[1:-1]), math.exp(-drop / 6)), strict=True)}
    if any(k in metrics for k in BOUNDARIES):
        grades.update({k: grade_from_unit(metrics[k]) for k in BOUNDARIES})
    return grades


def _vector(features, keys=FEATURES):
    return [unit_from_grade(features[k]) for k in keys]


class Calibration:
    """Ridge mit unbestraftem Mittelwert und fester Regularisierung auf 0..1-Eingaben."""

    def __init__(self, rows, *, legacy=False):
        if not rows:
            raise ValueError("Keine Trainingsbeispiele")
        for row in rows:
            hearing_grade(row["notes"])
        extended = all(set(BOUNDARIES) <= row["features"].keys() for row in rows)
        self.keys = FEATURES + BOUNDARIES if extended and not legacy else FEATURES
        x = np.array([_vector(row["features"], self.keys) for row in rows])
        y = np.array([[int(row["notes"][k]) for k in WEIGHTS] for row in rows])
        pairs = [tuple(sorted(r["tracks"])) for r in rows]
        counts = Counter(pairs)
        weights = np.ones(len(rows)) if legacy else np.array([1 / counts[p] for p in pairs])
        self.center = np.average(x, axis=0, weights=weights)
        self.mean = np.average(y, axis=0, weights=weights)
        x -= self.center
        xt = x.T * weights
        self.coef = np.linalg.solve(xt @ x + np.eye(len(self.keys)), xt @ (y - self.mean))

    def predict(self, features):
        values = self.mean + (_vector(features, self.keys) - self.center) @ self.coef
        return {key: bounded_prediction(value) for key, value in zip(WEIGHTS, values, strict=True)}


def validate_rows(rows):
    if not rows:
        raise ValueError("Keine Hörnoten")
    digests = set()
    for row in rows:
        if len(row["tracks"]) != 2 or len(set(row["tracks"])) != 2 or row["digest"] in digests:
            raise ValueError("Ungültiges Paar oder doppelte Hörprobe")
        digests.add(row["digest"])
        hearing_grade(row["notes"])
        _vector(row["features"])
        if any(k in row["features"] for k in BOUNDARIES):
            _vector(row["features"], BOUNDARIES)
        unit_from_grade(row["heuristic"])
        if "archived_grade" in row:
            unit_from_grade(row["archived_grade"])


def independent_rows(rows, tracks):
    excluded = set(tracks)
    return [r for r in rows if excluded.isdisjoint(r["tracks"])]


def preference_counts(rows, results, key):
    groups = defaultdict(list)
    for row, result in zip(rows, results, strict=True):
        groups[(row.get("session"), tuple(row["tracks"]))].append(result)
    counts = dict(correct=0, wrong=0, undecided=0, equal_ratings=0)
    for group in groups.values():
        for a, b in combinations(group, 2):
            target = a["grade"] - b["grade"]
            delta = a[key] - b[key]
            if target == 0:
                counts["equal_ratings"] += 1
            elif abs(delta) < 1e-9:
                counts["undecided"] += 1
            else:
                counts["correct" if target * delta > 0 else "wrong"] += 1
    return counts


def evaluate(rows, *, training=None):
    """Jede Vorhersage schließt beide Tracks samt aller anderen Varianten aus."""
    validate_rows(rows)
    if training is not None:
        validate_rows([*rows, *training])
    results = []
    for row in rows:
        train = independent_rows(rows if training is None else training, row["tracks"])
        model = Calibration(train)
        baseline = Calibration(train, legacy=True)
        previous = baseline.predict(row["features"])
        prediction = model.predict(row["features"])
        mean = dict(zip(WEIGHTS, model.mean.tolist(), strict=True))
        results.append(dict(clip=row["clip"], training=len(train), actual=row["notes"],
                            previous_mean_grade=weighted_grade(dict(zip(WEIGHTS, baseline.mean, strict=True))),
                            prediction=prediction, previous_grade=weighted_grade(previous),
                            mean=mean, heuristic=row["heuristic"],
                            grade=hearing_grade(row["notes"]), predicted_grade=weighted_grade(prediction),
                            mean_grade=weighted_grade(mean)))
    def mae(key):
        return sum(abs(r["grade"] - r[key]) for r in results) / len(results)
    errors = {k: mae(k) for k in ("predicted_grade", "previous_grade", "mean_grade",
                                  "previous_mean_grade", "heuristic")}
    if all("archived_grade" in row for row in rows):
        for result, row in zip(results, rows, strict=True):
            result["archived_grade"] = row["archived_grade"]
        errors["archived_grade"] = mae("archived_grade")
    return dict(clips=results, mae=errors, preferences={k: preference_counts(rows, results, k) for k in errors},
                dimension_mae={k: sum(abs(r["actual"][k] - r["prediction"][k])
                                      for r in results) / len(results) for k in WEIGHTS})
