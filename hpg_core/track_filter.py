"""Auswahl der Sammlung nach BPM und Richtung, bevor eine Playlist entsteht."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence

from .genres import OTHER_WORLD as OTHER, PSYTRANCE_WORLD, TECHNO_WORLD, genre_world
from .models import is_valid_bpm

# Ein fester Wert meint auch 139,98 oder 140,4.
FIXED_BPM_TOLERANCE = 0.5


def genre_options(tracks: Iterable, *, keep: Iterable[str] = ()) -> list[tuple[str, int]]:
    """Richtungen der Sammlung mit Anzahl; ``keep`` bleibt auch leer sichtbar."""
    counts = Counter(genre_world(track) for track in tracks)
    kept = set(keep)
    return [(name, counts[name]) for name in (TECHNO_WORLD, PSYTRANCE_WORLD, OTHER)
            if counts[name] or name in kept]


def mixed_worlds(tracks: Iterable) -> list[str]:
    """Richtungen einer Auswahl, wenn es mehr als eine ist; sonst leer.

    Titel ohne gueltiges Tempo zaehlen nicht, sie kommen in keine Playlist.
    """
    names = [name for name, _ in genre_options(
        track for track in tracks if is_valid_bpm(getattr(track, "bpm", None)))]
    return names if len(names) > 1 else []


def mixed_message(names: Sequence[str]) -> str:
    return (f"Die Auswahl enthält {' und '.join(names)}. "
            "Bitte unter „Filter“ eine Richtung wählen.")


def filter_tracks(
    tracks: Sequence,
    *,
    genres: Iterable[str] = (),
    bpm_values: Iterable[float] = (),
    bpm_range: tuple[float, float] | None = None,
) -> list:
    """Titel, die zu den gewaehlten Richtungen UND zur BPM-Vorgabe passen.

    Feste Werte und Bereich ergaenzen sich (eines von beiden reicht).
    Ohne Auswahl wird nichts eingeschraenkt.
    """
    wanted = set(genres)
    values = tuple(bpm_values)

    def genre_fits(track) -> bool:
        return not wanted or genre_world(track) in wanted

    def bpm_fits(track) -> bool:
        if not values and bpm_range is None:
            return True
        bpm = float(getattr(track, "bpm", 0.0) or 0.0)
        if bpm <= 0:
            return False
        if any(abs(bpm - value) <= FIXED_BPM_TOLERANCE for value in values):
            return True
        return bpm_range is not None and bpm_range[0] <= bpm <= bpm_range[1]

    return [track for track in tracks if genre_fits(track) and bpm_fits(track)]
