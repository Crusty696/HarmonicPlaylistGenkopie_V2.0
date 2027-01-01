"""Gemeinsame JSON-Validierungshelfer fuer HPG."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def json_object_without_duplicates(
    pairs: Iterable[tuple[Any, Any]],
) -> dict[Any, Any]:
    """Lehnt doppelte JSON-Schluessel beim Laden als object_pairs_hook ab."""
    result: dict[Any, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Doppelter JSON-Schluessel: {key!r}")
        result[key] = value
    return result
