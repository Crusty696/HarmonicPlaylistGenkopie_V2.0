"""Auswahl der Sammlung nach BPM und Genre, bevor eine Playlist entsteht."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence

from .genres import resolve_track_genre

OTHER = "Sonstige"
# Ein fester Wert meint auch 139,98 oder 140,4.
FIXED_BPM_TOLERANCE = 0.5


def genre_options(
    tracks: Iterable,
    *,
    own: Iterable[str] | None = None,
    keep: Iterable[str] = (),
) -> list[tuple[str, int]]:
    """Genres der Sammlung mit Anzahl, haeufigste zuerst.

    Ein Genre mit nur einem Titel bekommt keinen eigenen Eintrag; diese Titel
    stehen gemeinsam unter "Sonstige", damit sie waehlbar bleiben.
    ``own`` legt die Genres mit eigenem Eintrag fest, ``keep`` haelt gewaehlte
    Eintraege auch dann sichtbar, wenn sie sonst wegfielen.
    """
    counts = Counter(resolve_track_genre(track) for track in tracks)
    kept = set(keep)
    if own is None:
        names = {name for name, n in counts.items() if n > 1 and name != "Unknown"}
        names |= kept - {OTHER}
    else:
        names = set(own)
    entries = sorted(((name, counts[name]) for name in names),
                     key=lambda item: (-item[1], item[0]))
    rest = sum(counts.values()) - sum(n for _, n in entries)
    if rest or OTHER in kept:
        entries.append((OTHER, rest))
    return entries


def filter_tracks(
    tracks: Sequence,
    *,
    genres: Iterable[str] = (),
    bpm_values: Iterable[float] = (),
    bpm_range: tuple[float, float] | None = None,
    own_genres: Iterable[str] | None = None,
) -> list:
    """Titel, die zu den gewaehlten Genres UND zur BPM-Vorgabe passen.

    Feste Werte und Bereich ergaenzen sich (eines von beiden reicht).
    Ohne Auswahl wird nichts eingeschraenkt. ``own_genres`` sind die Genres,
    die beim Start einen eigenen Eintrag hatten; alle anderen sind "Sonstige".
    """
    wanted = set(genres)
    values = tuple(bpm_values)
    if own_genres is None:
        own = {name for name, _ in genre_options(tracks) if name != OTHER}
    else:
        own = set(own_genres)

    def genre_fits(track) -> bool:
        if not wanted:
            return True
        name = resolve_track_genre(track)
        return name in wanted or (name not in own and OTHER in wanted)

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
