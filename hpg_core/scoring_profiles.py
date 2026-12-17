"""Validierung und Gewichtsausgleich von Genreprofilen für die Playlistbewertung."""

from __future__ import annotations

import math
from collections.abc import Mapping
from copy import deepcopy


def _validate_candidate_profile_genre(genre, path: str) -> str:
    """Akzeptiert nur kanonische Genres und den expliziten Unknown-Fallback."""
    from .genres import CANONICAL_GENRES

    allowed_genres = frozenset(CANONICAL_GENRES) | {"Unknown"}
    if type(genre) is not str or genre not in allowed_genres:
        raise ValueError(f"{path} enthaelt unbekanntes Genre {genre!r}")
    return genre


def _validate_candidate_tolerance_profile(profile, path: str) -> dict:
    """Validiert ein partielles Profil nach seiner realen Konsumsemantik."""
    from .tolerances import (
        ERLAUBTE_TOLERANZ_SCHLUESSEL,
        KANDIDATEN_GEWICHT_SCHLUESSEL,
        TRACK_GEWICHT_SCHLUESSEL,
    )

    if not isinstance(profile, Mapping):
        raise ValueError(f"{path} muss ein Mapping sein")
    profile = deepcopy(dict(profile))
    unknown_keys = sorted(
        set(profile) - ERLAUBTE_TOLERANZ_SCHLUESSEL, key=repr
    )
    if unknown_keys:
        raise ValueError(
            f"{path} enthaelt unbekannte Profil-Schluessel: "
            + ", ".join(repr(key) for key in unknown_keys)
        )

    weight_keys = frozenset(
        TRACK_GEWICHT_SCHLUESSEL + KANDIDATEN_GEWICHT_SCHLUESSEL
    )
    normalized = {}
    for key, value in profile.items():
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
        ):
            if key in weight_keys:
                raise ValueError(
                    f"{path}[{key!r}] ist kein endliches Gewicht zwischen 0 und 1"
                )
            raise ValueError(f"{path}[{key!r}] muss eine endliche Zahl sein")
        number = float(value)
        if key in weight_keys and not 0.0 <= number <= 1.0:
            raise ValueError(
                f"{path}[{key!r}] ist kein endliches Gewicht zwischen 0 und 1"
            )
        if key == "groove_sim_floor" and not 0.0 <= number <= 1.0:
            raise ValueError(f"{path}[{key!r}] muss zwischen 0 und 1 liegen")
        if key in {"bass_delta_max", "brightness_delta_max"} and number <= 0.0:
            raise ValueError(f"{path}[{key!r}] muss groesser als 0 sein")
        normalized[key] = number
    return normalized


def merge_candidate_profile(base, profile, weight_keys, path: str) -> dict:
    """Ergänzt ein validiertes Teilprofil und verteilt das Restgewicht proportional."""
    supplied_weights = {
        key: profile[key] for key in weight_keys if key in profile
    }

    base_profile = deepcopy(base)
    if supplied_weights:
        supplied_sum = sum(float(value) for value in supplied_weights.values())
        remaining_keys = [
            key for key in weight_keys if key not in supplied_weights
        ]
        if remaining_keys and supplied_sum > 1.0 + 1e-12:
            raise ValueError(
                f"{path} angegebene Gewichte "
                f"summieren auf {supplied_sum}, maximal erlaubt ist 1.0"
            )
        if not remaining_keys and not math.isclose(
            supplied_sum, 1.0, rel_tol=0.0, abs_tol=1e-6
        ):
            raise ValueError(
                f"{path} vollstaendige Gewichte "
                f"summieren auf {supplied_sum}, erwartet ist 1.0"
            )
        if remaining_keys:
            remaining_sum = sum(
                float(base_profile[key]) for key in remaining_keys
            )
            rest = max(0.0, 1.0 - supplied_sum)
            if remaining_sum <= 0.0 and rest > 1e-12:
                raise ValueError(
                    f"{path} hat keine positive "
                    "Basis fuer die nicht angegebenen Gewichte"
                )
            for key in remaining_keys:
                base_profile[key] = (
                    float(base_profile[key]) / remaining_sum * rest
                    if remaining_sum > 0.0
                    else 0.0
                )
        for key, value in supplied_weights.items():
            base_profile[key] = float(value)
    base_profile.update({
        key: value for key, value in profile.items()
        if key not in supplied_weights
    })
    return base_profile


def validated_schema_ranks(ranks, known_schemas, path: str) -> list:
    """Übernimmt nur eindeutige bekannte Schemata in der gelieferten Reihenfolge."""
    if (
        not isinstance(ranks, (list, tuple))
        or any(
            not isinstance(rank, str) or rank not in known_schemas
            for rank in ranks
        )
        or len(set(ranks)) != len(ranks)
    ):
        raise ValueError(
            f"{path} muss eine eindeutige Liste "
            "bekannter Schemata sein"
        )
    return list(ranks)
