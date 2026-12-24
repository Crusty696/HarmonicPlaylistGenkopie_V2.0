"""Dateinamen, Audiotags und ergänzende Sammlungsmetadaten für die Analyse."""

from __future__ import annotations

import logging
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar

import mutagen

from .mix_analyser_metadata import metadata_signature, read_collection_metadata

logger = logging.getLogger(f"{__package__}.analysis")
_collection_snapshot = ContextVar("hpg_collection_snapshot", default=None)


def _metadata_name(value):
    return value.strip() if isinstance(value, str) and value.strip() not in ("", "Unknown") else None


@contextmanager
def collection_metadata_snapshot(file_path, metadata, consumed=None):
    """Ein Lesestand der Sammlung fuer die ganze Analyse."""
    token = _collection_snapshot.set((str(file_path), metadata, consumed))
    try:
        yield
    finally:
        _collection_snapshot.reset(token)


def collection_name_provenance(file_path, metadata, *, preferred_artist=None, preferred_title=None):
    """Tags nur lesen, wenn externe Namen ueberhaupt gebraucht werden koennten."""
    if not any(_metadata_name(metadata.get(name)) and not preferred
               for name, preferred in (("artist", preferred_artist), ("title", preferred_title))):
        return None, {}
    consumed = {}
    with collection_metadata_snapshot(file_path, metadata, consumed):
        values = extract_metadata(file_path)
    if preferred_artist:
        consumed.pop("artist", None)
    if preferred_title:
        consumed.pop("title", None)
    return values, consumed


def external_provenance(file_path, metadata, rekordbox_data=None):
    """Tagwerte und Signatur der externen Werte, die die Analyse wirklich nutzt.

    Rekordbox geht vor: Mit Rekordbox-Tempo zaehlen externes Tempo und Key nicht.
    """
    values, names = collection_name_provenance(
        file_path, metadata, preferred_artist=getattr(rekordbox_data, "artist", None),
        preferred_title=getattr(rekordbox_data, "title", None))
    tempo_and_key = {} if getattr(rekordbox_data, "bpm", None) else metadata
    return values, metadata_signature(tempo_and_key, consumed_names=names)


def parse_filename_for_metadata(file_path: str) -> tuple[str, str] | tuple[None, None]:
    """Erkennt zuerst Bindestrich-, dann Unterstrich-Trennung mit optionaler Tracknummer."""
    stem = os.path.splitext(os.path.basename(file_path))[0]
    for pattern in (
        # Ein eigener Trenner hat Vorrang vor Bindestrichen im Künstlernamen.
        r"^(?:\d+[\s.-]+)?(.+?)\s+-\s+(.+)$",
        r"^(?:\d+[\s.-]*)?([^-]+?)\s*-\s*(.+)$",
        r"^(?:\d+[\s._-]*)?([^_]+?)_(.+)$",
    ):
        match = re.match(pattern, stem)
        if match:
            artist, title = (value.strip() for value in match.groups())
            if 1 <= len(artist) <= 100 and 1 <= len(title) <= 200:
                return artist, title
    return None, None


def _mutagen_text_value(container, key: str) -> str | None:
    """Liest einen Textwert aus Easy-Tags oder rohen Mutagen-Frames."""
    if container is None:
        return None
    sources = (container, getattr(container, "tags", None))
    for source in sources:
        if source is None:
            continue
        try:
            value = source.get(key)
        except Exception:
            continue
        if hasattr(value, "text"):
            value = value.text
        if isinstance(value, (list, tuple)):
            value = next(
                (
                    item.strip()
                    for item in value
                    if isinstance(item, str) and item.strip()
                ),
                None,
            )
        if isinstance(value, str):
            value = value.strip()
            if value:
                return value
    return None


def extract_metadata(file_path: str) -> tuple[str, str, str]:
    """
    Liest Artist, Titel und Genre aus Easy-Tags oder rohen ID3-Frames.

    Fehlende Easy-Felder werden einmalig mit TPE1/TIT2/TCON nachgelesen.
    Für fehlende Artist-/Titelwerte folgen die Sammlung und der Dateiname.
    Ein fehlendes Genre wird zu ``Unknown``.

    Returns:
        tuple: (artist, title, genre)
    """
    artist = None
    title = None
    genre = None

    audio_easy = None
    try:
        audio_easy = mutagen.File(file_path, easy=True)
    except Exception as e:
        logger.warning(f"Easy-Tags nicht lesbar fuer {file_path}: {e}")
    if audio_easy is not None:
        artist = _mutagen_text_value(audio_easy, "artist")
        title = _mutagen_text_value(audio_easy, "title")
        genre = _mutagen_text_value(audio_easy, "genre")
        if not artist:
            artist = _mutagen_text_value(audio_easy, "TPE1")
        if not title:
            title = _mutagen_text_value(audio_easy, "TIT2")
        if not genre:
            genre = _mutagen_text_value(audio_easy, "TCON")

    if not artist or not title or not genre:
        audio_raw = None
        try:
            audio_raw = mutagen.File(file_path, easy=False)
        except Exception as e:
            logger.warning(f"Rohe ID3-Tags nicht lesbar fuer {file_path}: {e}")
        if audio_raw is not None:
            if not artist:
                artist = _mutagen_text_value(audio_raw, "TPE1")
            if not title:
                title = _mutagen_text_value(audio_raw, "TIT2")
            if not genre:
                genre = _mutagen_text_value(audio_raw, "TCON")

    if not artist or not title or artist == "Unknown" or title == "Unknown":
        snapshot = _collection_snapshot.get()
        if snapshot is not None and snapshot[0] == str(file_path):
            external, consumed = snapshot[1:]
        else:
            external, consumed = read_collection_metadata(file_path), None
        if not artist or artist == "Unknown":
            artist = _metadata_name(external.get("artist"))
            if artist is not None and consumed is not None:
                consumed["artist"] = artist
        if not title or title == "Unknown":
            title = _metadata_name(external.get("title"))
            if title is not None and consumed is not None:
                consumed["title"] = title
        parsed_artist, parsed_title = parse_filename_for_metadata(file_path)

        if not artist or artist == "Unknown":
            artist = parsed_artist or "Unknown"
        if not title or title == "Unknown":
            title = parsed_title or os.path.basename(file_path)

    if not genre:
        genre = "Unknown"

    return artist, title, genre


def extract_bpm_from_tags(file_path: str) -> float | None:
    """
    Liest BPM direkt aus ID3/AIFF-Tags (kein Librosa).

    Der gelesene Wert ist nur Metadaten-Rohmaterial. ``analyze_track`` prueft
    bekannte Faktorfehler spaeter gegen Audio und kanonisches ID3-Genre.

    Returns:
        float: BPM-Wert aus Tags, oder None wenn nicht vorhanden
    """
    try:
        audio = mutagen.File(file_path, easy=True)
        if audio is not None:
            # easy=True normalisiert Tags auf lowercase-Keys
            for key in ("bpm", "tempo"):
                bpm_val = audio.get(key)
                if not bpm_val:
                    continue
                try:
                    bpm = float(str(bpm_val[0]).strip())
                except (TypeError, ValueError, IndexError):
                    continue
                if 20.0 < bpm < 300.0:  # Plausibilitaetscheck
                    return round(bpm, 2)
        # Fallback: mutagen ohne easy=True fuer nicht-standardisierte Tags
        audio_raw = mutagen.File(file_path)
        if audio_raw is not None:
            for key in ("TBPM", "BPM", "bpm", "tempo"):
                if key in audio_raw:
                    tag = audio_raw[key]
                    try:
                        raw_val = str(tag.text[0]) if hasattr(tag, "text") else str(tag)
                        bpm = float(raw_val.strip())
                    except (TypeError, ValueError, IndexError):
                        continue
                    if 20.0 < bpm < 300.0:
                        return round(bpm, 2)
    except Exception as e:
        logger.warning(f"Fehler beim Lesen der BPM in ID3-Tags fuer {file_path}: {e}", exc_info=True)
    return None
