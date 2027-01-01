"""
Rekordbox Database Importer

Imports analyzed track data from Rekordbox 6/7 master.db database.
Provides BPM, Key, Cue Points, and metadata from Rekordbox's professional analysis.

Features:
- Automatic Rekordbox database detection
- BPM import (Rekordbox analyzed)
- Musical Key import with Rekordbox → Camelot conversion
- Cue Point import (Memory Cues, Hot Cues)
- Fast lookup by file path
- Graceful fallback if Rekordbox not available
"""

import logging
from functools import lru_cache
import math
import os
import ntpath
import hashlib
import json
import operator
import re
import unicodedata
import mutagen
from copy import deepcopy
from typing import Optional, Dict, List
from dataclasses import dataclass, field
from contextlib import contextmanager
from contextvars import ContextVar
import threading
from time import monotonic
from .models import CAMELOT_MAP
from .rekordbox_readonly import ReadOnlyRekordboxError

logger = logging.getLogger(__name__)
_detail_uncertain = ContextVar("rekordbox_detail_uncertain", default=False)


# Rekordbox speichert ganze Sekunden. Reserve fuer Rundung und Encoder-Padding.
_DURATION_TOLERANCE = 2.0
# Bis hier gilt eine andere Dateigroesse als reine Tagaenderung.
_TAG_EDIT_BYTES = 64 * 1024


@lru_cache(maxsize=4096)
def _header_duration(path, size, mtime_ns, ctime_ns, inode):
    """Nur Metadaten lesen. Ein defekter Xing-Header kann die Dauer verdoppeln."""
    info = mutagen.File(path).info
    length = float(info.length)
    if not math.isfinite(length) or length <= 0:
        return None
    if os.path.splitext(path)[1].lower() == ".mp3":
        bitrate = getattr(info, "bitrate", 0)
        if not bitrate or getattr(info, "sketchy", False):
            return None
        # Die Bitrate dient nur als Plausibilitaetsveto. Taggroessen oder
        # eine andere Dateigroesse in Rekordbox sind kein Ablehnungsgrund.
        if abs(size * 8 / bitrate - length) > max(5.0, length * 0.05):
            return None
    return length


def _duration_conflicts(path, recorded):
    if not recorded:
        return False
    try:
        stat = os.stat(path)
        actual = _header_duration(os.path.abspath(path), stat.st_size, stat.st_mtime_ns,
                                  stat.st_ctime_ns, stat.st_ino)
    except (OSError, mutagen.MutagenError, AttributeError, TypeError, ValueError, OverflowError):
        return False
    if actual is None or abs(actual - recorded) <= _DURATION_TOLERANCE:
        return False
    logger.warning("Rekordbox-Pfad verworfen: Dauer %.3f s statt %.3f s (%s)",
                   actual, recorded, path)
    return True


def _tag_evidence(files, keys):
    """Tag-Abwesenheit nur bestaetigen, wenn Zugriff ohne unbekannten Fehler gelang."""
    present = False
    try:
        for file in files:
            for key in keys:
                if hasattr(type(file), "__contains__") and key not in file:
                    continue
                getter = getattr(file, "get_tag", None)
                tag = getter(key) if callable(getter) else getattr(file, key, None)
                if callable(getter) and tag is None:
                    return "unverified"
                if tag is not None:
                    present = True
    except ReadOnlyRekordboxError:
        raise
    except Exception:
        return "unverified"
    return "present" if present else "missing"


@contextmanager
def _opaque_phrase_logging():
    """Hilfsmodul darf keine fremden Exceptiontexte dieses Aufrufs protokollieren."""
    thread_id = threading.get_ident()

    class Opaque(logging.Filter):
        def filter(self, record):
            if record.thread == thread_id:
                if record.levelno >= logging.WARNING:
                    _detail_uncertain.set(True)
                record.msg = "Rekordbox-Phrasendetail konnte nicht vollstaendig gelesen werden."
                record.args = ()
                record.exc_info = None
                record.exc_text = None
            return True

    target = logging.getLogger("hpg_core.rekordbox_phrases")
    filter_ = Opaque()
    target.addFilter(filter_)
    try:
        yield
    finally:
        target.removeFilter(filter_)

try:
    # Historischer Name bleibt als Mock-Einstieg erhalten; kein schreibender
    # pyrekordbox-Konstruktor darf hier mehr aufgerufen werden.
    from .rekordbox_readonly import open_rekordbox_readonly as Rekordbox6Database
    from pyrekordbox.db6 import tables
    from sqlalchemy.orm import joinedload

    REKORDBOX_AVAILABLE = True
except ImportError:
    REKORDBOX_AVAILABLE = False
    logger.info("pyrekordbox nicht installiert. Rekordbox-Import nicht verfuegbar.")
    logger.info("Installation: pip install pyrekordbox")


# Diese Werte fliessen nicht in die Messung ein. Titel und Interpret werden
# bei einer belegten Uebernahme vor der Rueckgabe aktualisiert.
RB_DISPLAY_FIELDS = ("artist", "title", "album", "rating", "color")


@dataclass
class RekordboxTrackData:
    """Container for Rekordbox analyzed track data"""

    bpm: Optional[float] = None
    key: Optional[str] = None  # Rekordbox notation (e.g., "Am", "C")
    camelot_code: Optional[str] = None  # Converted to Camelot (e.g., "8A", "8B")
    duration: Optional[float] = None
    title: Optional[str] = None
    artist: Optional[str] = None
    genre: Optional[str] = None
    album: Optional[str] = None
    rating: Optional[int] = None
    cue_points: Optional[List[Dict]] = None
    color: Optional[str] = None
    # Downbeat-Feature 2026-07-17: DB-Content-ID fuer den lazy ANLZ-Zugriff
    # (Beatgrid/PQTZ liegt in den .DAT-Analysedateien, nicht in master.db)
    content_id: Optional[str] = None
    file_size: Optional[int] = None
    isrc: Optional[str] = None
    path_match: str = "exact_path"



@dataclass
class RekordboxCoverage:
    """Wie viele Tracks eines Laufs konnten Rekordbox-Daten nutzen?

    Trennt analysierte, unanalysierte und nicht sicher zugeordnete Pfade.
    `not_in_collection` bedeutet kein eindeutiger Eintrag mit identischem
    Pfad; ein Eintrag unter anderem Pfad bleibt moeglich.
    """

    available: bool = False
    total: int = 0
    with_analysis: int = 0
    without_analysis: int = 0
    ambiguous: int = 0
    not_in_collection: int = 0
    examples_without_analysis: List[str] = field(default_factory=list)
    examples_ambiguous: List[str] = field(default_factory=list)

    @property
    def degraded(self) -> int:
        """Tracks, die Rekordbox-Daten haetten haben koennen, aber keine hatten."""
        return self.without_analysis + self.ambiguous


def _hat_tag(anlz_file, key: str) -> bool:
    """True, wenn die ANLZ-Datei den Tag `key` liefert (pyrekordbox wirft sonst)."""
    try:
        anlz_file.get_tag(key)
        return True
    except Exception:
        return False


class RekordboxImporter:
    """
    Imports track analysis data from Rekordbox 6/7 database

    Usage:
        importer = RekordboxImporter()
        if importer.is_available():
            data = importer.get_track_data("/path/to/track.wav")
            print(f"BPM: {data.bpm}, Key: {data.camelot_code}")
    """

    # Rekordbox stores keys in MIXED formats:
    # - Most tracks: Camelot codes (1A-12A, 1B-12B)
    # - Some tracks: Musical notation (Am, Fm, C, etc.)
    # We need to handle both!

    # Rohdateien belegen mehrere MB je Titel, gebraucht wird nur der laufende.
    _ANLZ_KEEP = 4

    def __init__(self):
        """Initialize Rekordbox Importer"""
        self.db = None
        self._retry_at = 0.0
        self._retry_delay = 0.0
        self.track_cache: Dict[str, RekordboxTrackData] = {}
        # Mehrere master.db-Records koennen auf dieselbe Datei zeigen. Bei
        # widerspruechlichen Analysewerten ist auch der exakte Pfad unsicher.
        self._ambiguous_paths: set[str] = set()
        # Mehrdeutige Basenames duerfen nie stillschweigend den ersten Track
        # liefern: bei verschobenen Dateien waeren BPM/Key/Cues sonst falsch.
        self.basename_cache: Dict[str, Optional[RekordboxTrackData]] = {}
        # Memo fuer lazy geparste ANLZ-Downbeats (content_id -> Sekunden oder None)
        self._downbeat_cache: Dict[str, Optional[float]] = {}
        # Vollstaendiger PQTZ-Verlauf; notwendig fuer Driftpruefung und
        # Cache-Invalidierung nach manueller Gridkorrektur in Rekordbox.
        self._beatgrid_cache: Dict[str, List[Dict]] = {}
        # PSSI-Ende haengt von der effektiven Trackdauer ab. Ein expliziter
        # Analysewert darf daher den parameterlosen Signaturwert nicht vergiften.
        self._phrases_cache: Dict[tuple[str, float], List[Dict]] = {}
        # Ein ANLZ-Snapshot je content_id. Signatur, Beatgrid, Downbeat und
        # Phrasen eines Analyselaufs muessen aus exakt denselben Dateien stammen.
        # Nur die zuletzt gelesenen Titel bleiben im Speicher (_ANLZ_KEEP).
        self._anlz_cache: Dict[str, list] = {}
        # Dateityp erhalten: PSSI kommt aus EXT, das zugehoerige PQTZ aus DAT.
        self._anlz_files_by_kind: Dict[str, Dict[str, List[tuple[Optional[str], object]]]] = {}
        # Nur Lesebelege, niemals Teil der bisherigen Nutzdaten/Signatur.
        self._anlz_read_status: Dict[str, dict] = {}
        self._read_status_cache: Dict[tuple, str] = {}

        # Debug-/Validierungs-Schalter (2026-07-17): erzwingt die volle
        # Librosa-Analyse, auch wenn Tracks in der Rekordbox-DB stehen
        if os.environ.get("HPG_DISABLE_REKORDBOX"):
            logger.info("Rekordbox-Import per HPG_DISABLE_REKORDBOX deaktiviert")
            return

        if REKORDBOX_AVAILABLE:
            try:
                self.db = Rekordbox6Database()
                self._build_track_cache()
                logger.info(f"Rekordbox-DB geladen: {len(self.track_cache)} Tracks")
            except ReadOnlyRekordboxError:
                self.close()
                logger.warning("Rekordbox-Quelle konnte nicht sicher schreibgeschuetzt gelesen werden.")
            except Exception:
                # Treibertexte koennen SQLCipher-Schluessel enthalten.
                self.close()
                logger.warning("Rekordbox-Quelle konnte nicht geladen werden.")

    def close(self) -> None:
        """Reader freigeben und jeden davon abhaengigen Teilzustand verwerfen."""
        db, self.db = self.db, None
        self.track_cache.clear()
        self.basename_cache.clear()
        self._ambiguous_paths.clear()
        self._downbeat_cache.clear()
        self._beatgrid_cache.clear()
        self._phrases_cache.clear()
        self._anlz_cache.clear()
        self._anlz_files_by_kind.clear()
        getattr(self, "_anlz_read_status", {}).clear()
        getattr(self, "_read_status_cache", {}).clear()
        if db is not None:
            closer = getattr(db, "close", None)
            if closer is not None:
                try:
                    closer()
                except Exception:
                    logger.warning("Rekordbox-Reader konnte nicht vollstaendig freigegeben werden.")

    def is_available(self) -> bool:
        """Check if Rekordbox database is available"""
        return self.db is not None and len(self.track_cache) > 0

    @staticmethod
    def _safe_bpm(raw_bpm) -> Optional[float]:
        """Sicherer BPM-Wert aus Rekordbox (BPM * 100 gespeichert).

        Audit-Fix 2026-07-17: Sanity-Range — ein Feld, das ausnahmsweise schon
        in BPM steht (oder Muell enthaelt), darf nicht als 1.36-BPM-Track
        durchrutschen und spaeter jeden BPM-Gate reissen.
        """
        if not raw_bpm:
            return None
        try:
            bpm = float(raw_bpm) / 100.0
            if 40.0 <= bpm <= 250.0:
                return bpm
            # Vielleicht war der Rohwert bereits in BPM?
            raw = float(raw_bpm)
            if 40.0 <= raw <= 250.0:
                return raw
            return None
        except (ValueError, TypeError):
            return None

    @staticmethod
    def _safe_duration(raw_duration) -> Optional[float]:
        """Uebernimmt nur endliche positive Rekordbox-Dauern."""
        if isinstance(raw_duration, bool):
            return None
        try:
            duration = float(raw_duration)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(duration) or duration <= 0.0:
            return None
        return duration

    def _build_track_cache(self):
        """Build fast lookup cache of all Rekordbox tracks"""
        if not self.db:
            return

        try:
            # Query the database directly to eagerly load related tables
            # This avoids the N+1 problem when accessing properties like Cues, KeyName, etc.
            if hasattr(self.db, "query"):
                query = self.db.query(tables.DjmdContent).options(
                    joinedload(tables.DjmdContent.Cues),
                    joinedload(tables.DjmdContent.Key),
                    joinedload(tables.DjmdContent.Artist),
                    joinedload(tables.DjmdContent.Genre),
                    joinedload(tables.DjmdContent.Album),
                    joinedload(tables.DjmdContent.Color),
                )
                content_iterator = query
            else:
                # Fallback if DB layout changes
                content_iterator = self.db.get_content()

            for content in content_iterator:
                try:
                    self._cache_content_record(content)
                except ReadOnlyRekordboxError:
                    raise
                except Exception as error:
                    try:
                        file_name = getattr(content, "FileNameL", None) or getattr(
                            content, "FileNameS", None
                        )
                    except Exception:
                        file_name = "<unlesbar>"
                    try:
                        content_id = getattr(content, "ID", None)
                    except Exception:
                        content_id = "<unlesbar>"
                    logger.warning(
                        "Defekter Rekordbox-Track verworfen (ID=%r, Datei=%r): %s",
                        content_id,
                        file_name,
                        error,
                    )

        except Exception:
            # Auch Abfrageabbrueche duerfen keinen scheinbar gueltigen
            # Teilimport publizieren. Der Konstruktor uebernimmt die Meldung.
            self.close()
            raise

    def _cache_content_record(self, content) -> None:
        """Validiert und uebernimmt genau einen Rekordbox-Content-Record."""
        # DjmdContent.FolderPath ist bereits der volle Dateipfad.
        folder_path = content.FolderPath or ""
        file_name = content.FileNameL or content.FileNameS or ""
        if not file_name:
            return

        if folder_path:
            full_path = ntpath.normcase(ntpath.normpath(folder_path))
        else:
            logger.debug(
                "Rekordbox-Track ohne FolderPath, nur Basename-Zuordnung: %s",
                file_name,
            )
            full_path = ""

        data = RekordboxTrackData(
            bpm=self._safe_bpm(content.BPM),
            key=content.KeyName if hasattr(content, "KeyName") else None,
            duration=self._safe_duration(getattr(content, "Length", None)),
            title=content.Title,
            artist=content.ArtistName if hasattr(content, "ArtistName") else None,
            genre=content.GenreName if hasattr(content, "GenreName") else None,
            album=content.AlbumName if hasattr(content, "AlbumName") else None,
            rating=content.Rating if content.Rating else None,
            color=content.ColorName if hasattr(content, "ColorName") else None,
            content_id=str(content.ID) if hasattr(content, "ID") else None,
            file_size=self._safe_file_size(getattr(content, "FileSize", None)),
            isrc=self._safe_identity_text(getattr(content, "ISRC", None)),
        )

        if data.key:
            data.camelot_code = self._convert_key_to_camelot(data.key)
            if not data.camelot_code:
                logger.debug(
                    "Rekordbox-Key nicht konvertierbar: %r (%s)",
                    data.key,
                    file_name,
                )

        if hasattr(content, "Cues") and content.Cues:
            data.cue_points = self._extract_cue_points(content.Cues)

        basename = (
            os.path.basename(full_path)
            if full_path
            else os.path.basename(file_name).lower()
        )
        if full_path:
            existing_path_data = self.track_cache.get(full_path)
            if existing_path_data is None:
                self.track_cache[full_path] = data
            elif self._track_data_conflicts(existing_path_data, data):
                self._ambiguous_paths.add(full_path)
                logger.warning(
                    "Widerspruechliche Rekordbox-Records fuer Pfad verworfen: %s",
                    full_path,
                )
            elif self._track_data_quality(data) > self._track_data_quality(
                existing_path_data
            ):
                self.track_cache[full_path] = data

        if basename:
            existing = self.basename_cache.get(basename)
            if existing is None and basename in self.basename_cache:
                return
            if existing is not None and existing is not data:
                self.basename_cache[basename] = None
            else:
                self.basename_cache[basename] = data

    @staticmethod
    def _track_data_quality(data: RekordboxTrackData) -> int:
        """Bewertet, wie belastbar ein Rekordbox-Record analysiert ist."""
        return sum(
            value is not None
            for value in (data.bpm, data.camelot_code, data.duration, data.title)
        ) + len(data.cue_points or [])

    @staticmethod
    def _safe_file_size(value):
        if isinstance(value, bool):
            return None
        if isinstance(value, float) and not value.is_integer():
            return None
        try:
            result = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return result if result > 0 else None

    @staticmethod
    def _safe_identity_text(value):
        if value is None:
            return None
        if isinstance(value, (list, tuple)):
            value = value[0] if value else None
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @classmethod
    def _source_evidence(cls, file_path):
        """Direkte Quelldatei-Tags, fehlende als None; nie aus dem Dateinamen."""
        try:
            stat_size = os.stat(file_path).st_size
            audio = mutagen.File(file_path, easy=False)
            if not stat_size or audio is None or audio.info is None:
                return None
            duration = float(audio.info.length)
            if not math.isfinite(duration) or duration <= 0:
                return None
            tags = audio.tags or {}

            def direct(*keys):
                for key in keys:
                    try:
                        value = tags.get(key)
                    except Exception:
                        value = None
                    if value is None:
                        continue
                    if hasattr(value, "text"):
                        value = value.text
                    if isinstance(value, (list, tuple)):
                        value = value[0] if value else None
                    text = cls._safe_identity_text(value)
                    if text:
                        return text
                return None

            return {
                "file_size": int(stat_size),
                "duration": round(duration),
                "isrc": direct("TSRC", "ISRC", "isrc"),
                "title": direct("TIT2", "TITLE", "title"),
                "artist": direct("TPE1", "ARTIST", "artist"),
            }
        except Exception:
            return None

    @classmethod
    def _source_identity(cls, file_path):
        """Vollstaendiger Identitaetsnachweis oder None."""
        identity = cls._source_evidence(file_path)
        return identity if identity and all(identity.values()) else None

    @staticmethod
    def _names_agree(left, right, *, artist=None, is_title=True):
        """Vollstaendige Namen vergleichen, nur erkennbare Tag-Zusaetze ausnehmen."""
        def normalized(text):
            plain = "".join(char for char in unicodedata.normalize("NFKD", text)
                            if not unicodedata.combining(char))
            return "".join(re.findall(r"[^\W_]+", plain.casefold()))

        def matches_with_extras(text, expected):
            # Titel-Tags koennen das Dateischema "Cm - 136.00 - Artist - Titel" tragen.
            if is_title:
                text = re.sub(r"^\s*(?:[A-G][#b]?m?|(?:1[0-2]|[1-9])[AB])\s+-\s+"
                              r"\d{2,3}(?:[.,]\d+)?\s+-\s+", "", text, flags=re.I)
            if is_title and artist:
                artist_key = normalized(artist)
                for separator in re.finditer(r"\s+-\s+", text):
                    if artist_key and normalized(text[:separator.start()]) == artist_key:
                        text = text[separator.end():]
                        break
            if normalized(text) == expected:
                return True
            # Ein Bindestrich im Gastnamen ist erlaubt, ein Versionszusatz nicht.
            credit = re.search(r"\s+[\[(]?(?:feat|ft|featuring)\.?\s+([^\[\]()]+)[\])]?\s*$",
                               text, flags=re.I)
            if not credit or re.search(r"\s+[-–—]\s+|(?:^|[\W_])(?:remix|edit)\s*$",
                                       credit.group(1), flags=re.I):
                return False
            return normalized(text[:credit.start()]) == expected

        a, b = normalized(left), normalized(right)
        if not a or not b:
            return False
        if a == b or matches_with_extras(right, a) or matches_with_extras(left, b):
            return True
        # Den neutralen Mixzusatz beidseitig, den Gast nur einseitig entfernen.
        original_mix = r"\s*[\[(]original[ _]+mix[\])]\s*$"
        if not re.search(original_mix, left, re.I) and not re.search(original_mix, right, re.I):
            return False
        left = re.sub(original_mix, "", left, flags=re.I)
        right = re.sub(original_mix, "", right, flags=re.I)
        a, b = normalized(left), normalized(right)
        return bool(a and b) and (a == b or matches_with_extras(right, a) or matches_with_extras(left, b))

    @staticmethod
    def _normalized_isrc(value):
        if not isinstance(value, str) or not any(ch.isalnum() for ch in value):
            return ""
        return re.sub(r"\W", "", value).casefold()

    @classmethod
    def _identity_verdict(cls, data, source) -> Optional[bool]:
        """True belegt dieselbe Aufnahme, False widerspricht, None ist offen."""
        pairs = {field: (cls._safe_identity_text(getattr(data, field)), (source or {}).get(field))
                 for field in ("isrc", "title", "artist")}
        isrc = pairs.pop("isrc")
        if all(isrc):
            left, right = map(cls._normalized_isrc, isrc)
            # Two separator-only tags cannot establish identity. Check names instead.
            if left or right:
                return left == right
        names = [cls._names_agree(*pair, artist=pairs["artist"][0], is_title=field == "title")
                 for field, pair in pairs.items() if all(pair)]
        if not all(names):
            return False
        return True if len(names) == 2 else None

    @staticmethod
    def _path_without_drive(path):
        if not isinstance(path, str):
            return None
        drive, tail = ntpath.splitdrive(ntpath.normpath(path))
        if len(drive) != 2 or drive[1] != ":" or not tail.startswith("\\"):
            return None
        return ntpath.normcase(tail)

    @staticmethod
    def _identity_matches(data, source):
        if not source or not RekordboxImporter._normalized_isrc(source.get("isrc")):
            return False
        try:
            db_duration = round(float(data.duration))
        except (TypeError, ValueError, OverflowError):
            return False
        return all((
            data.file_size == source["file_size"],
            abs(db_duration - source["duration"]) <= 1,
            data.isrc == source["isrc"],
            RekordboxImporter._safe_identity_text(data.title) == source["title"],
            RekordboxImporter._safe_identity_text(data.artist) == source["artist"],
        )) and all(source.get(key) not in (None, "") for key in source)

    @staticmethod
    def _track_data_conflicts(
        left: RekordboxTrackData, right: RekordboxTrackData
    ) -> bool:
        """Erkennt widerspruechliche Werte, nicht nur doppelte Content-IDs."""
        for left_value, right_value in (
            (left.bpm, right.bpm),
            (left.camelot_code, right.camelot_code),
            (left.duration, right.duration),
            (left.title, right.title),
            (left.artist, right.artist),
            (left.genre, right.genre),
            (left.file_size, right.file_size),
            (left.isrc, right.isrc),
        ):
            if left_value is not None and right_value is not None and left_value != right_value:
                return True
        if (
            left.content_id
            and right.content_id
            and left.content_id != right.content_id
        ):
            return True
        if left.cue_points and right.cue_points:
            left_cues = sorted(
                json.dumps(cue, sort_keys=True, default=str)
                for cue in left.cue_points
            )
            right_cues = sorted(
                json.dumps(cue, sort_keys=True, default=str)
                for cue in right.cue_points
            )
            if left_cues != right_cues:
                return True
        return False

    def _convert_key_to_camelot(self, rekordbox_key: str) -> Optional[str]:
        """
        Convert/validate Rekordbox key to Camelot code using central definition.
        """
        key = rekordbox_key.strip()

        # 1. Check if it's already a Camelot code (Value in CAMELOT_MAP)
        if key in CAMELOT_MAP.values():
            return key

        # 2. Convert Musical Notation -> Camelot
        # Detect Mode
        if key.endswith("m"):
            mode = "Minor"
            note = key[:-1]
        else:
            mode = "Major"
            note = key

        # Handle Flat -> Sharp conversion (CAMELOT_MAP uses Sharps)
        flat_to_sharp = {"Db": "C#", "Eb": "D#", "Gb": "F#", "Ab": "G#", "Bb": "A#"}
        if note in flat_to_sharp:
            note = flat_to_sharp[note]

        return CAMELOT_MAP.get((note, mode))

    def _extract_cue_points(self, cues) -> List[Dict]:
        """
        Extract cue points from Rekordbox Cues relationship

        Args:
            cues: Rekordbox Cues objects

        Returns:
            List of cue point dictionaries with position and name
        """
        cue_list = []

        for cue in cues:
            try:
                # Audit-Fix 2026-07-17: Memory-Cues ohne Position liefern
                # InMsec = -1/None — nicht als Cue bei -0.001s durchreichen
                raw_msec = getattr(cue, "InMsec", None)
                # Rekordbox-Cues nennen das Feld explizit InMsec.
                position = self._milliseconds_to_seconds(raw_msec)
                if position is None:
                    continue
                cue_data = {
                    "position": position,
                    "name": cue.Comment if hasattr(cue, "Comment") else None,
                    "type": cue.Kind if hasattr(cue, "Kind") else None,
                    "hot_cue_number": (
                        cue.HotCueBankNumber
                        if hasattr(cue, "HotCueBankNumber")
                        else None
                    ),
                    "color": cue.ColorID if hasattr(cue, "ColorID") else None,
                }
                cue_list.append(cue_data)
            except Exception as error:
                logger.warning("Defekter Rekordbox-Cue verworfen: %s", error)

        return cue_list

    def get_first_downbeat(self, file_path: str) -> Optional[float]:
        """
        Liest den ersten Downbeat (Sekunden) aus dem Rekordbox-Beatgrid.

        Downbeat-Feature 2026-07-17: Der echte Beatgrid liegt in den
        ANLZ-Analysedateien (.DAT, PQTZ-Tag) — jeder Tick traegt seine
        Beat-Nummer 1..4; der erste Tick mit beat==1 ist die erste "1".
        Lazy geparst (nur bei Bedarf, memoisiert), da ANLZ-Dateien nicht
        beim Cache-Aufbau geladen werden.

        Returns:
            Sekunden des ersten Downbeats oder None (nicht verfuegbar).

        Vertrag: Dieser Importer liefert ausschliesslich ``first_downbeat``,
        also den Takt-Anker der ersten "1". ``phrase_anchor`` wird downstream
        aus der Phrasen-Erkennung gewaehlt und kann bei ausreichender
        Konfidenz spaeter auf einer anderen Phrasengrenze liegen.
        """
        data = self.get_track_data(file_path)
        if not data or not data.content_id or self.db is None:
            return None

        if data.content_id in self._downbeat_cache:
            return self._downbeat_cache[data.content_id]

        result = next(
            (point["time"] for point in self.get_beatgrid(file_path)
             if point["beat"] == 1),
            None,
        )

        self._downbeat_cache[data.content_id] = result
        return result

    def get_beatgrid(self, file_path: str) -> List[Dict]:
        """Liefert den vollstaendigen normalisierten PQTZ-Beatverlauf."""
        data = self.get_track_data(file_path)
        if not data or not data.content_id:
            return []
        if data.content_id in self._beatgrid_cache:
            return deepcopy(self._beatgrid_cache[data.content_id])
        if self.db is None:
            return []
        result: List[Dict] = []
        state = "unverified"
        token = _detail_uncertain.set(False)
        try:
            files = self._read_anlz_files(data.content_id)
            result = self._extract_beatgrid_from_anlz(files)
            evidence = _tag_evidence(files, ("PQTZ", "PQT2", "beat_grid", "beats"))
            source = getattr(self, "_anlz_read_status", {}).get(data.content_id, {})
            if evidence == "unverified" or _detail_uncertain.get():
                state = "unverified"
            elif result:
                state = "ok"
            elif evidence == "missing" and (source.get("all") or source.get("dat")):
                state = "missing"
            elif source.get("error") and not source.get("dat"):
                state = "error"
        except ReadOnlyRekordboxError:
            self.close()
            raise
        except Exception:
            state = "error"
            logger.warning("Rekordbox-Beatgrid konnte nicht gelesen werden.")
        finally:
            _detail_uncertain.reset(token)
        self._store_read_status(data, "beatgrid", None, state)
        self._beatgrid_cache[data.content_id] = deepcopy(result)
        return deepcopy(self._beatgrid_cache[data.content_id])

    def _read_anlz_files(self, content_id: str) -> list:
        """Alle ANLZ-Dateien (DAT/EXT/2EX) eines Tracks, robust gegen die
        pyrekordbox-API.

        AUDIT-FIX RB-01 (2026-07-24, aus get_first_downbeat hierher
        verschoben): Vorher wurde ausschliesslich
        `read_anlz_file(content_id, "DAT")` + flache `.beats`/`.times`
        probiert — beides passt nicht zur aktuellen API, der Aufruf
        scheiterte still (DEBUG-Log) und der exakte Downbeat-Pfad war
        damit IMMER tot (nie confidence 1.0). Jetzt: mehrere API-Formen
        versuchen; per-Entry-Zugriff (.beat/.time) liegt beim Aufrufer.
        """
        cache = getattr(self, "_anlz_cache", None)
        if cache is None:
            cache = self._anlz_cache = {}
        if content_id in cache:
            cache[content_id] = cache.pop(content_id)  # zuletzt benutzt
            return list(cache[content_id])
        by_kind = {}
        anlz_files = []
        if self.db is None:
            return anlz_files
        status = {"all": False, "dat": False, "error": False}
        for reader, args in (
            (getattr(self.db, "read_anlz_files", None), (content_id,)),
            (getattr(self.db, "read_anlz_file", None), (content_id, "DAT")),
        ):
            if reader is None:
                continue
            try:
                res = reader(*args)
            except ReadOnlyRekordboxError:
                self.close()
                raise
            except Exception:
                status["error"] = True
                continue
            # Erfolgreiches Gesamtlesen belegt auch fehlende optionale Dateien.
            if len(args) == 1:
                status["all"] = isinstance(res, dict)
            else:
                # Ein API-Aufruf ohne Exception ist kein Lesebeleg, wenn er
                # ``None`` liefert. Sonst wird ein fehlendes/fehlgeschlagenes
                # DAT fälschlich als vollständig gelesene Datei klassifiziert.
                status["dat"] = res is not None
            if res is None:
                continue
            # read_anlz_files liefert dict {path: AnlzFile}, read_anlz_file ein Objekt
            if isinstance(res, dict):
                for key, anlz_file in res.items():
                    anlz_files.append(anlz_file)
                    kind, group = self._anlz_identity_from_key(key)
                    if kind:
                        by_kind.setdefault(kind, []).append((group, anlz_file))
            else:
                anlz_files.append(res)
                if len(args) == 2 and args[1] == "DAT":
                    by_kind.setdefault("DAT", []).append((None, res))
            if anlz_files:
                break
        cache[content_id] = list(anlz_files)
        self._anlz_files_by_kind[content_id] = by_kind
        self.__dict__.setdefault("_anlz_read_status", {})[content_id] = status
        while len(cache) > self._ANLZ_KEEP:
            self._forget_anlz(next(iter(cache)))
        return list(anlz_files)

    def _forget_anlz(self, content_id: str) -> None:
        """Rohdateien und alles daraus Abgeleitete eines Titels nur gemeinsam
        verwerfen, damit nie zwei ANLZ-Staende gemischt werden."""
        for name in ("_anlz_cache", "_anlz_files_by_kind", "_anlz_read_status",
                     "_beatgrid_cache", "_downbeat_cache"):
            getattr(self, name, {}).pop(content_id, None)
        phrases = getattr(self, "_phrases_cache", {})
        for cache_key in tuple(phrases):
            if cache_key[0] == content_id:
                phrases.pop(cache_key, None)

    @staticmethod
    def _anlz_identity_from_key(key) -> tuple[Optional[str], Optional[str]]:
        """Liefert Dateityp und ANLZ-Stamm nur, wenn der Schluessel ihn traegt."""
        try:
            raw = os.fspath(key)
        except (TypeError, ValueError):
            raw = str(key)
        value = str(raw).strip().upper()
        if value in {"DAT", "EXT", "2EX"}:
            return value, None
        basename = ntpath.basename(value)
        stem, suffix = ntpath.splitext(basename)
        kind = suffix.lstrip(".")
        if kind not in {"DAT", "EXT", "2EX"}:
            return None, None
        return kind, stem or None

    def _get_anlz_phrase_pair(self, content_id: str):
        """PSSI/EXT und PQTZ/DAT nur aus einem eindeutigen ANLZ-Stamm verbinden."""
        files = self._read_anlz_files(content_id)
        by_kind = self._anlz_files_by_kind.get(content_id, {})
        ext_files = [(group, file) for group, file in by_kind.get("EXT", [])
                     if _hat_tag(file, "PSSI")]
        dat_files = [(group, file) for group, file in by_kind.get("DAT", [])
                     if _hat_tag(file, "PQTZ")]
        pairs = [
            (ext_file, dat_file)
            for ext_group, ext_file in ext_files
            for dat_group, dat_file in dat_files
            if (
                ext_group == dat_group
                or (
                    (ext_group is None or dat_group is None)
                    and len(ext_files) == 1
                    and len(dat_files) == 1
                )
            )
        ]
        if len(pairs) == 1:
            return pairs[0]
        # Aeltere Reader koennen genau ein anonymes Kombinationsobjekt liefern.
        # Mehrere nicht zuordenbare Dateien werden nie nach Listenfolge gepaart.
        if not by_kind and len(files) == 1:
            file = files[0]
            if _hat_tag(file, "PSSI") and _hat_tag(file, "PQTZ"):
                return file, file
        return None, None

    def get_phrases(
        self, file_path: str, *, duration: Optional[float] = None
    ) -> List[Dict]:
        """Rekordbox-Phrasen (PSSI) eines Tracks in Sekunden, memoisiert.

        Leer, wenn kein Rekordbox-Eintrag, keine EXT-Datei oder kein PSSI-Tag.
        Zeiten stammen aus dem PQTZ-Beatgrid derselben ANLZ-Gruppe.
        """
        from .rekordbox_phrases import phrases_from_anlz

        data = self.get_track_data(file_path)
        if not data or not data.content_id:
            return []
        effective_duration = 0.0
        for candidate in (duration, data.duration):
            try:
                value = float(candidate)
            except (OverflowError, TypeError, ValueError):
                continue
            if math.isfinite(value) and value > 0.0:
                effective_duration = value
                break
        cache_key = (data.content_id, effective_duration)
        # Memo-Treffer vor der db-Pruefung: einmal gelesene Phrasen bleiben
        # gueltig, auch wenn die DB-Verbindung spaeter wegfaellt.
        if cache_key in self._phrases_cache:
            return deepcopy(self._phrases_cache[cache_key])
        if self.db is None:
            return []
        result: List[Dict] = []
        state = "unverified"
        token = _detail_uncertain.set(False)
        try:
            files = self._read_anlz_files(data.content_id)
            ext, dat = self._get_anlz_phrase_pair(data.content_id)
            with _opaque_phrase_logging():
                result = phrases_from_anlz(ext, dat, effective_duration)
            pssi = _tag_evidence(files, ("PSSI",))
            pqtz = _tag_evidence(files, ("PQTZ",))
            source = getattr(self, "_anlz_read_status", {}).get(data.content_id, {})
            if "unverified" in (pssi, pqtz) or _detail_uncertain.get():
                state = "unverified"
            elif result:
                state = "ok"
            elif "missing" in (pssi, pqtz) and source.get("all"):
                state = "missing"
            elif source.get("error") and not source.get("dat"):
                state = "error"
        except ReadOnlyRekordboxError:
            self.close()
            raise
        except Exception:
            state = "error"
            logger.warning("Rekordbox-Phrasen konnten nicht gelesen werden.")
        finally:
            _detail_uncertain.reset(token)
        self._store_read_status(data, "phrases", effective_duration, state)
        # Teilweise gelesene PSSI-Daten dürfen keine bestätigte Struktur liefern.
        # Der Lesestatus bleibt erhalten; die Audiostruktur übernimmt den Fallback.
        if state != "ok":
            result = []
        self._phrases_cache[cache_key] = deepcopy(result)
        return deepcopy(self._phrases_cache[cache_key])

    @staticmethod
    def _extract_first_downbeat_from_anlz(anlz_files) -> Optional[float]:
        """Extrahiert die erste '1' aus PQTZ-Tags, robust gegen mehrere
        pyrekordbox-Tag-Formen (flache .beats/.times ODER per-Entry .beat/.time).
        AUDIT-FIX RB-01."""
        return next(
            (point["time"] for point in
             RekordboxImporter._extract_beatgrid_from_anlz(anlz_files)
             if point["beat"] == 1),
            None,
        )

    @staticmethod
    def _extract_beatgrid_from_anlz(anlz_files) -> List[Dict]:
        """Extrahiert alle gueltigen Beatnummern und Zeiten eines PQTZ-Tags."""
        for anlz_file in anlz_files:
            for tag_key in ("PQTZ", "PQT2", "beat_grid", "beats"):
                tag = None
                try:
                    getter = getattr(anlz_file, "get_tag", None)
                    tag = getter(tag_key) if getter else None
                except Exception:
                    tag = None
                if tag is None:
                    tag = getattr(anlz_file, tag_key, None)
                if tag is None:
                    continue

                points: List[Dict] = []
                # Form A: flache Parallel-Listen
                beats = getattr(tag, "beats", None)
                times = getattr(tag, "times", None)
                if beats is not None and times is not None:
                    try:
                        equal_lengths = len(beats) == len(times)
                    except TypeError:
                        equal_lengths = False
                    if not equal_lengths:
                        _detail_uncertain.set(True)
                    for beat_num, raw_time in zip(beats, times):
                        try:
                            # pyrekordbox normalisiert ``PQTZAnlzTag.times``
                            # bereits von Millisekunden auf Sekunden.
                            position = float(raw_time)
                            # Kein int(float): 1.9 wuerde sonst still zu Beat 1
                            # und damit zu einem falschen Downbeat-Anker.
                            if isinstance(beat_num, bool):
                                raise TypeError("bool ist keine Beatnummer")
                            beat = operator.index(beat_num)
                            if (
                                1 <= beat <= 4
                                and math.isfinite(position)
                                and position >= 0.0
                            ):
                                points.append({"beat": beat, "time": position})
                            else:
                                _detail_uncertain.set(True)
                        except (OverflowError, TypeError, ValueError):
                            _detail_uncertain.set(True)
                            continue
                    if points:
                        return points

                # Form B: iterierbare Entries mit .beat/.time
                entries = getattr(tag, "entries", None) or (tag if hasattr(tag, "__iter__") else None)
                if entries is not None:
                    try:
                        for entry in entries:
                            try:
                                beat = getattr(entry, "beat", None)
                                t = getattr(entry, "time", None)
                                position = RekordboxImporter._milliseconds_to_seconds(t)
                                if isinstance(beat, bool):
                                    raise TypeError("bool ist keine Beatnummer")
                                beat = operator.index(beat) if beat is not None else 0
                                if 1 <= beat <= 4 and position is not None:
                                    points.append({"beat": beat, "time": position})
                                else:
                                    _detail_uncertain.set(True)
                            except (AttributeError, OverflowError, TypeError, ValueError):
                                _detail_uncertain.set(True)
                                logger.warning(
                                    "Defekter Rekordbox-PQTZ-Eintrag verworfen.",
                                )
                    except (TypeError, ValueError):
                        _detail_uncertain.set(True)
                        logger.warning("Rekordbox-PQTZ-Liste nicht lesbar.")
                        continue
                    if points:
                        return points
        return []

    @staticmethod
    def _milliseconds_to_seconds(raw_time) -> Optional[float]:
        """Normalisiert einen Rekordbox-Zeitwert aus Millisekunden."""
        try:
            value = float(raw_time)
        except (OverflowError, TypeError, ValueError):
            return None
        if not math.isfinite(value) or value < 0:
            return None
        return round(value / 1000.0, 4)

    def get_track_data(self, file_path: str) -> Optional[RekordboxTrackData]:
        """
        Get Rekordbox analysis data for a specific track

        Args:
            file_path: Absolute path to audio file

        Returns:
            RekordboxTrackData object with analysis data, or None if not found
        """
        if not self.is_available():
            return None

        # Normalize path for lookup
        normalized_path = ntpath.normcase(ntpath.normpath(file_path))

        # Try exact match
        if normalized_path in self._ambiguous_paths:
            logger.warning(
                "Mehrdeutige Rekordbox-Pfadzuordnung verworfen: %s", normalized_path
            )
            return None
        if normalized_path in self.track_cache:
            record = self.track_cache[normalized_path]
            if _duration_conflicts(file_path, record.duration):
                return None
            # Derselbe Pfad belegt nicht dieselbe Datei. Widersprechende Tags
            # und Aenderungen seit der ersten Beobachtung schliessen aus.
            try:
                stat = os.stat(file_path)
            except OSError:
                return record  # reine Metadatenabfrage; die Analyse prueft die Existenz
            from .caching import generate_cache_key
            observed_key = generate_cache_key(file_path)
            if observed_key is None:
                return None
            observations = getattr(self, "_exact_source_observations", None)
            if observations is None:
                observations = self._exact_source_observations = {}
            previous = observations.get(normalized_path)
            if previous == observed_key:
                return record
            verdict = self._identity_verdict(record, self._source_evidence(file_path))
            if verdict is False:
                logger.warning("Rekordbox-Datensatz widerspricht den Datei-Tags: %s", file_path)
                return None
            if previous is not None and verdict is not True:
                # Seit der ersten Zuordnung geaendert: Nur passende Tags belegen denselben Titel.
                logger.warning("Datei seit der ersten Rekordbox-Zuordnung geaendert: %s", file_path)
                return None
            expected_size = self._safe_file_size(record.file_size)
            if (verdict is None and expected_size is not None
                    and abs(expected_size - stat.st_size) > _TAG_EDIT_BYTES):
                logger.warning("Rekordbox-Datensatz passt nicht zur Dateigroesse: %s", file_path)
                return None
            if generate_cache_key(file_path) != observed_key:
                return None
            observations[normalized_path] = observed_key
            return record

        # Ein gleicher Dateiname belegt keine identischen Audiobytes. Auch
        # eindeutige Basenames duerfen BPM, Key, Cues und ANLZ nicht freigeben.
        source_suffix = self._path_without_drive(file_path)
        if source_suffix is None:
            return None
        candidates = [
            data for path, data in self.track_cache.items()
            if path.endswith(source_suffix)  # Schluessel sind bereits normalisiert
            and path not in self._ambiguous_paths
            and self._path_without_drive(path) == source_suffix
        ]
        if len(candidates) != 1:
            return None
        source_identity = self._source_identity(file_path)
        candidate = candidates[0]
        if not self._identity_matches(candidate, source_identity):
            return None
        rebound = deepcopy(candidate)
        rebound.path_match = "volume_rebind"
        return rebound

    @staticmethod
    def _read_context(data) -> str:
        return json.dumps(data.__dict__, sort_keys=True, default=str)

    def _store_read_status(self, data, detail, duration, state):
        self.__dict__.setdefault("_read_status_cache", {})[
            (data.content_id, self._read_context(data), detail, duration)] = state

    def get_track_read_status(self, file_path: str) -> Dict[str, str]:
        """Nur aktuelle Match-/Statusmemos lesen, niemals ANLZ oder DB oeffnen."""
        unknown = {"beatgrid": "unverified", "phrases": "unverified"}
        data = self.get_track_data(file_path)
        if data is None or not data.content_id:
            return unknown
        context = self._read_context(data)
        duration = 0.0
        try:
            candidate = float(data.duration)
            if math.isfinite(candidate) and candidate > 0:
                duration = candidate
        except (TypeError, ValueError, OverflowError):
            pass
        return {name: getattr(self, "_read_status_cache", {}).get(
                    (data.content_id, context, name, value), "unverified")
                for name, value in (("beatgrid", None), ("phrases", duration))}

    @staticmethod
    def _named_cues(cues) -> Optional[list]:
        """Zeit und Name der von Hand benannten Cues, unabhaengig von der Reihenfolge."""
        named = sorted(
            (cue["position"], name) for cue in cues or []
            if (name := (cue.get("name") or "").strip())
            and not name.upper().startswith("CUE(AUTO)")
        )
        return named or None

    def get_track_signature(self, file_path: str) -> str:
        """Liefert eine stabile Signatur der importierten RB-Metadaten.

        Die Audio-Datei kann unveraendert bleiben, waehrend BPM, Key oder Cues
        in Rekordbox geaendert werden. Diese Signatur bindet solche Aenderungen
        an den HPG-Cache-Key.

        Von den Cues zaehlen nur die benannten. Automatische und unbenannte
        schreibt Rekordbox selbst um; das darf keine Neuanalyse der ganzen
        Bibliothek ausloesen (21.12.2026: 2662 von 2706 Titeln).
        """
        data = self.get_track_data(file_path)
        if data is None:
            return ""
        if data.content_id:
            self._forget_anlz(data.content_id)
            for status_key in tuple(getattr(self, "_read_status_cache", {})):
                if status_key[0] == data.content_id:
                    self._read_status_cache.pop(status_key, None)
        return self._payload_signature(self._signature_payload(file_path, data))

    def _signature_payload(self, file_path, data):
        # Beide Detailwerte stammen aus demselben ANLZ-Snapshot. Ein Vergleich
        # mit einem alten Schluessel darf diesen Snapshot nicht zuruecksetzen.
        return {**vars(data), "cue_points": self._named_cues(data.cue_points),
                "beatgrid": self.get_beatgrid(file_path), "phrases": self.get_phrases(file_path)}

    @staticmethod
    def _payload_signature(payload_data):
        payload = json.dumps(payload_data, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def compatible_signatures(self, file_path, data, current, *, allow_rating, previous=()):
        """Belegt alte v184-Schluessel durch vollstaendigen Vergleich, nie durch BPM-Naehe."""
        payload = self._signature_payload(file_path, data)
        if self._payload_signature(payload) != current:
            return
        if data.content_id and any(status not in ("ok", "missing")
                                   for status in self.get_track_read_status(file_path).values()):
            return
        # Vor der Umstellung auf benannte Cues enthielt der Hash die Rohdaten.
        # Nur ein exakter Treffer ist ein Beleg. Auch bei Sternen bleiben alle
        # Ticks, Phrasen, der Importkontext und alle anderen Felder gebunden.
        raw = {**payload, "cue_points": data.cue_points}
        yield self._payload_signature(raw)
        if allow_rating:
            # Ausschliesslich bekannte Anzeigeattribute ersetzen, niemals
            # beliebige Felder aus der Datenbank in den Vergleich aufnehmen.
            for display in previous:
                if isinstance(display, dict) and set(display) == set(RB_DISPLAY_FIELDS):
                    yield self._payload_signature({**payload, **display})
            # Auch eine nachtraeglich gesetzte Trackfarbe kann einen vormals
            # farblosen Datensatz betreffen. Nur die volle Uebereinstimmung gilt.
            for color in dict.fromkeys((data.color, None)):
                for rating in (None, 1, 2, 3, 4, 5):
                    if (rating, color) != (data.rating, data.color):
                        for variant in (payload, raw):
                            yield self._payload_signature({**variant, "rating": rating, "color": color})

    def summarize_coverage(self, file_paths) -> "RekordboxCoverage":
        """Zaehlt aus, wie viele der Dateien Rekordbox-Daten liefern konnten.

        Ohne diese Auswertung faellt HPG bei unanalysierten Collection-Tracks
        still auf die Librosa-Vollanalyse zurueck — das Ergebnis ist brauchbar,
        aber langsamer und ohne Rekordbox-Beatgrid, und niemand erfaehrt davon.
        """
        summary = RekordboxCoverage(available=self.is_available())
        if not summary.available:
            return summary

        for file_path in file_paths:
            summary.total += 1
            data = self.get_track_data(file_path)
            if data is not None and data.bpm:
                summary.with_analysis += 1
                continue

            name = os.path.basename(file_path)
            if data is not None:
                # Record vorhanden, aber in Rekordbox nie analysiert (BPM 0).
                summary.without_analysis += 1
                if len(summary.examples_without_analysis) < 3:
                    summary.examples_without_analysis.append(name)
                continue

            normalized = os.path.normpath(file_path).lower()
            is_ambiguous = normalized in self._ambiguous_paths
            if is_ambiguous:
                summary.ambiguous += 1
                if len(summary.examples_ambiguous) < 3:
                    summary.examples_ambiguous.append(name)
            else:
                summary.not_in_collection += 1

        return summary

    def get_available_count(self) -> int:
        """Get number of tracks available in Rekordbox database"""
        return len(self.track_cache) - len(self._ambiguous_paths)

    def has_track(self, file_path: str) -> bool:
        """Check if track exists in Rekordbox database"""
        return self.get_track_data(file_path) is not None

    def get_statistics(self) -> Dict:
        """Get statistics about Rekordbox database content"""
        if not self.is_available():
            return {
                "available": False,
                "total_tracks": 0,
            }

        available_paths = set(self.track_cache) - self._ambiguous_paths
        available_data = [self.track_cache[path] for path in available_paths]
        stats = {
            "available": True,
            "total_tracks": len(available_paths),
            "tracks_with_bpm": sum(1 for d in available_data if d.bpm),
            "tracks_with_key": sum(
                1 for d in available_data if d.camelot_code
            ),
            "tracks_with_cues": sum(
                1 for d in available_data if d.cue_points
            ),
            "average_bpm": None,
        }

        # Calculate average BPM
        bpms = [d.bpm for d in available_data if d.bpm]
        if bpms:
            stats["average_bpm"] = sum(bpms) / len(bpms)

        return stats


# Global singleton instance
_rekordbox_importer: Optional[RekordboxImporter] = None
_importer_lock = threading.Lock()


def get_rekordbox_importer() -> RekordboxImporter:
    """Geschlossene Reader kontrolliert ersetzen, auch in langlebigen Workern."""
    global _rekordbox_importer
    with _importer_lock:
        previous = _rekordbox_importer
        if previous is not None:
            # Eine geöffnete, leere Sammlung ist kein Lesefehler.
            if (previous.db is not None or not REKORDBOX_AVAILABLE
                    or os.environ.get("HPG_DISABLE_REKORDBOX")
                    or monotonic() < previous._retry_at):
                return previous

        reader = RekordboxImporter()
        # Nach dem ersten Laufzeitfehler sofort neu öffnen. Auch ein erfolgreicher
        # Vollscan kann beim nächsten ANLZ-Zugriff wieder an der Sperre scheitern.
        if reader is not None and (previous is not None or reader.db is None):
            delay = previous._retry_delay if previous is not None else 0.0
            reader._retry_delay = min(60.0, max(5.0, delay * 2))
            reader._retry_at = monotonic() + reader._retry_delay
        _rekordbox_importer = reader
        return reader


def is_rekordbox_running() -> bool:
    """True, wenn gerade ein Rekordbox-Prozess laeuft.

    Rekordbox haelt seine Aenderungen im SQLite-WAL und checkpointet erst beim
    Beenden nach master.db. Solange die App laeuft, liest HPG daher womoeglich
    einen veralteten Stand — frisch analysierte Tracks fehlen dann noch.
    """
    if not REKORDBOX_AVAILABLE:
        return False
    try:
        from pyrekordbox.utils import get_rekordbox_pid

        return bool(get_rekordbox_pid())
    except Exception as exc:  # psutil-Ausfall darf den Start nicht kippen
        logger.debug("Rekordbox-Prozesspruefung fehlgeschlagen: %s", exc)
        return False
