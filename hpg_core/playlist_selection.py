"""Auswahl und Exportrotation fuer begrenzte Playlists.

Die Auswahl laeuft vor der bestehenden Playlist-Strategie. Sie aendert weder
Scoring noch Paar-Gates und schreibt Exporthistorie erst nach Erfolg.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import json
import hashlib
import struct
import os
from pathlib import Path
import random
import tempfile
import time

from .caching import file_lock
from .genres import resolve_track_genre
from .models import is_valid_bpm

HISTORY_VERSION = 1
MAX_PLAYLIST_LENGTH = 1000
_LOCK_TIMEOUT = 15.0


@dataclass(frozen=True)
class SelectionReport:
    requested: int | None
    eligible: int
    selected: int
    avoided_previous_set: bool
    local_search_limited: bool = False


def validate_playlist_length(value: object) -> int | None:
    """Liefert None fuer Alle oder eine gueltige ganzzahlige Trackzahl."""
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= MAX_PLAYLIST_LENGTH:
        raise ValueError("Playlist-Laenge muss Alle oder eine ganze Zahl von 1 bis 1000 sein")
    return None if value == 0 else value


def _track_id(track: object) -> str:
    value = getattr(track, "track_id", None)
    if not isinstance(value, str) or not value.strip():
        path = getattr(track, "filePath", None)
        if not isinstance(path, str) or not path.strip():
            raise ValueError("Track hat keine stabile Datei-Identitaet")
        value = os.path.normcase(os.path.abspath(os.path.normpath(path)))
    return value


class MembershipIdentity:
    """Lazy, per-run exact audio-file identity; Track.track_id remains a path."""
    def __init__(self, *, require_source=False, cancel_check=None):
        self.require_source = require_source
        self.cancel_check = cancel_check
        self._cache = {}
        self._snapshots = {}

    def __call__(self, track):
        if self.cancel_check and self.cancel_check():
            raise InterruptedError()
        identity = _track_id(track)
        if identity not in self._cache:
            path = getattr(track, "filePath", "")
            if Path(path).is_file():
                from .caching import audio_content_identity, _file_snapshot
                with open(path, "rb") as handle:
                    before = _file_snapshot(handle)
                # Stable file SHA detects exact copies, even if the format
                # cannot be decoded by libsndfile. Decoded PCM identity also
                # ignores retagging/container differences for identical PCM.
                content = audio_content_identity(path)
                if content:
                    try:
                        import soundfile as sf
                        digest = hashlib.sha256()
                        with sf.SoundFile(path) as source:
                            digest.update(struct.pack("<QQQ", source.samplerate, source.channels, len(source)))
                            total = 0
                            for block in source.blocks(blocksize=32768, dtype="float32", always_2d=True):
                                if self.cancel_check and self.cancel_check():
                                    raise InterruptedError()
                                total += len(block)
                                digest.update(block.astype("<f4", copy=False).tobytes())
                            if total == len(source):
                                content = "pcm-sha256:" + digest.hexdigest()
                            else:
                                raise ValueError("Unvollstaendige PCM-Identitaet")
                    except InterruptedError:
                        raise
                    except (OSError, RuntimeError, ValueError):
                        # Byte identity still proves exact-copy equality, but
                        # never establishes lossy or undecodable equivalence.
                        content = "file-sha256:" + content
                with open(path, "rb") as handle:
                    after = _file_snapshot(handle)
                if not content or before != after:
                    raise ValueError(f"Audioidentitaet nicht messbar: {path}")
                self._cache[identity] = content
                self._snapshots[identity] = after
            else:
                if self.require_source:
                    raise ValueError(f"Audioquelle fehlt: {path}")
                # Missing sources remain path-identifiable for offline plans;
                # actual audio verification independently rejects their use.
                self._cache[identity] = identity
        return self._cache[identity]

    def assert_unchanged(self, track):
        key = _track_id(track)
        self(track)
        if key in self._snapshots:
            from .caching import _file_snapshot
            with open(track.filePath, "rb") as handle:
                if _file_snapshot(handle) != self._snapshots[key]:
                    raise ValueError(f"Audioquelle waehrend Generierung geaendert: {track.filePath}")
        return self._cache[key]


def novelty_previous(requested, history):
    last = set((history or {}).get("last_set", ()))
    return last if requested == 15 and len(last) == 15 else set()


def previous_member(track, identity, previous):
    return identity(track) in previous or _track_id(track) in previous


def validate_selected_membership(tracks, requested, previous, identity):
    if len(tracks) != requested:
        if previous:
            raise ValueError(f"Nur {len(tracks)} von {requested} Titeln unter der 8-neu/7-alt-Regel gefunden.")
        raise ValueError(f"Nur {len(tracks)} von {requested} Titeln gefunden.")
    identities = [identity(track) for track in tracks]
    if len(set(identities)) != len(identities):
        raise ValueError("Playlist enthaelt doppelte Musikidentitaeten.")
    old = sum(previous_member(t, identity, previous) for t in tracks)
    if previous and old > 7:
        raise ValueError(f"Nur {requested-old} neue Titel gefunden; mindestens 8 erforderlich.")
    return identities


def record_generated_membership(path, identities, *, expected_previous=None):
    """Persist only a successfully published generation, not an export/edit."""
    target = Path(path)
    if len(set(identities)) != len(identities):
        raise ValueError("Ungueltige generierte Playlist-Mitgliedschaft.")
    with file_lock(f"{target}.lock", timeout=_LOCK_TIMEOUT):
        history = load_history(target)
        if expected_previous is not None and history["last_set"] != list(expected_previous):
            raise ValueError("Generierungshistorie wurde waehrend des Laufs geaendert.")
        timestamp = time.time_ns()
        history["last_set"] = list(identities)
        for identity in identities:
            history["last_exported"][identity] = timestamp
        _atomic_write(target, history)
        return history


def direction_fits(first, second, mode):
    import math
    if math.isclose(first.bpm, second.bpm, abs_tol=1e-9):
        return True
    if mode == "Warm-Up":
        return first.bpm <= second.bpm
    if mode == "Cool-Down":
        return first.bpm >= second.bpm
    return True


def _eligible_unique(tracks: Sequence[object]) -> list[object]:
    result = []
    seen = set()
    for track in tracks:
        if not is_valid_bpm(getattr(track, "bpm", None)):
            continue
        identity = _track_id(track)
        if identity in seen:
            continue
        seen.add(identity)
        result.append(track)
    return result


def _selection_pool(tracks, length, identity):
    """Apply the mandatory pair anchor gate before decoding candidate identities."""
    pool = _eligible_unique(tracks)
    if length <= 1 or not getattr(identity, "require_source", False):
        return pool
    from .pair_candidates import _phrase_points_usable

    # Both endpoints of every transition need this same gate. A separate
    # audio anchor or verified PSSI grid counts even without a verified grid label.
    usable = [track for track in pool if _phrase_points_usable(track)]
    if len(usable) < length:
        raise ValueError(
            f"Nur {len(usable)} von {len(pool)} Titeln mit nutzbarem Taktanker "
            f"für {length} Plätze verfügbar."
        )
    return usable


def retain_membership(source_tracks: Sequence[object], current_tracks: Sequence[object]) -> list[object]:
    """Nutzt aktualisierte Trackobjekte bei gleicher Playlist-Mitgliedschaft."""
    available: dict[str, list[object]] = {}
    for track in source_tracks:
        available.setdefault(_track_id(track), []).append(track)
    retained = []
    for current in current_tracks:
        identity = _track_id(current)
        matches = available.get(identity)
        if not matches:
            raise ValueError(f"Playlist-Track fehlt im aktuellen Analyselauf: {identity}")
        retained.append(matches.pop(0))
    return retained


def empty_history() -> dict:
    return {"version": HISTORY_VERSION, "last_exported": {}, "last_set": []}


def validate_history(value: object) -> dict:
    if not isinstance(value, Mapping) or set(value) != {"version", "last_exported", "last_set"}:
        raise ValueError("Playlist-Exporthistorie hat ein ungueltiges Schema")
    if type(value["version"]) is not int or value["version"] != HISTORY_VERSION:
        raise ValueError("Playlist-Exporthistorie hat eine unbekannte Version")
    exported = value["last_exported"]
    last_set = value["last_set"]
    if not isinstance(exported, Mapping) or not isinstance(last_set, list):
        raise ValueError("Playlist-Exporthistorie hat ungueltige Werte")
    for identity, timestamp in exported.items():
        if (not isinstance(identity, str) or not identity.strip()
                or type(timestamp) is not int or timestamp < 0):
            raise ValueError("Playlist-Exporthistorie enthaelt einen ungueltigen Trackeintrag")
    if (any(not isinstance(identity, str) or not identity.strip() for identity in last_set)
            or len(last_set) != len(set(last_set))):
        raise ValueError("Playlist-Exporthistorie enthaelt eine ungueltige letzte Playlist")
    return {
        "version": HISTORY_VERSION,
        "last_exported": dict(exported),
        "last_set": list(last_set),
    }


def load_history(path: str | os.PathLike[str]) -> dict:
    target = Path(path)
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return empty_history()
    try:
        value = json.loads(raw)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Playlist-Exporthistorie ist nicht lesbares JSON") from exc
    return validate_history(value)


def _atomic_write(path: Path, history: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(history, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def record_successful_export(
    path: str | os.PathLike[str], tracks: Sequence[object], *, timestamp: int | None = None,
) -> dict:
    """Speichert Trackzeiten atomar; ungueltige Historie bleibt unangetastet."""
    target = Path(path)
    identities = list(dict.fromkeys(_track_id(track) for track in tracks))
    if not identities:
        raise ValueError("Leere Playlist kann nicht in die Exporthistorie aufgenommen werden")
    if timestamp is None:
        timestamp = time.time_ns()
    if type(timestamp) is not int or timestamp < 0:
        raise ValueError("Exportzeitpunkt muss eine nichtnegative Ganzzahl sein")
    with file_lock(f"{target}.lock", timeout=_LOCK_TIMEOUT):
        history = load_history(target)
        for identity in identities:
            history["last_exported"][identity] = timestamp
        history["last_set"] = identities
        _atomic_write(target, history)
        return history


def transition_history_key(first, second):
    """Bindet ein gerichtetes Paar an die Musikrichtung beider Tracks."""
    return tuple((resolve_track_genre(track), _track_id(track)) for track in (first, second))


def load_transition_rotation(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, ()
    if (type(data) is not dict or set(data) not in ({"version", "pairs"}, {"version", "pairs", "last_order"})
            or type(data["version"]) is not int or data["version"] != 1
            or type(data["pairs"]) is not list):
        raise ValueError("Übergangsrotation hat ein ungültiges Format.")
    history = {}
    for row in data["pairs"]:
        if (type(row) is not list or len(row) != 5
                or any(not isinstance(value, str) or not value for value in row[:4])
                or type(row[4]) is not int or row[4] <= 0):
            raise ValueError("Übergangsrotation enthält ein ungültiges Paar.")
        key = (tuple(row[:2]), tuple(row[2:4]))
        if key in history:
            raise ValueError("Übergangsrotation enthält ein doppeltes Paar.")
        history[key] = row[4]
    last_order = data.get("last_order", [])
    if (type(last_order) is not list
            or any(type(row) is not list or len(row) != 2
                   or any(not isinstance(value, str) or not value for value in row)
                   for row in last_order)):
        raise ValueError("Übergangsrotation enthält eine ungültige letzte Reihenfolge.")
    return history, tuple(tuple(row) for row in last_order)


def load_transition_history(path):
    return load_transition_rotation(path)[0]


def record_generated_transitions(path, result):
    """Zählt ausschließlich veröffentlichte und tatsächlich geplante Grenzen."""
    pairs = [
        transition_history_key(first, second)
        for rec, first, second in zip(result.recommendations, result.tracks, result.tracks[1:])
        if rec.plan is not None
    ]
    if not pairs:
        return
    target = Path(path)
    with file_lock(f"{target}.lock", timeout=_LOCK_TIMEOUT):
        history = load_transition_history(target)
        for key in pairs:
            history[key] = history.get(key, 0) + 1
        _atomic_write(target, {
            "version": 1,
            "pairs": [[*first, *second, count] for (first, second), count in sorted(history.items())],
            "last_order": [(resolve_track_genre(track), _track_id(track)) for track in result.tracks],
        })


def _weights(identities: list[str], history: dict) -> list[int]:
    exported = history["last_exported"]
    ordered = sorted(enumerate(identities), key=lambda item: (exported.get(item[1], 0), item[0]))
    by_identity = {identity: len(identities) - rank for rank, (_, identity) in enumerate(ordered)}
    return [by_identity[identity] for identity in identities]


def select_tracks(
    tracks: Sequence[object], requested: int | None, history: Mapping | None = None,
    *, rng: random.Random | random.SystemRandom | None = None,
    compatibility: Callable[[object, object], int] | None = None,
    transition_score: Callable[[object, object], int] | None = None,
    identity=None, previous_generation=None, cancel_check=None,
) -> tuple[list[object], SelectionReport]:
    """Waehlt ohne Zuruecklegen; die existierende Strategie sortiert danach."""
    requested = validate_playlist_length(requested)
    if requested is None:
        return list(tracks), SelectionReport(
            requested=None, eligible=len(tracks), selected=len(tracks),
            avoided_previous_set=False,
        )
    eligible = _selection_pool(tracks, requested, identity)
    checked_history = validate_history(history if history is not None else empty_history())
    limit = min(requested, len(eligible))
    previous_quota = novelty_previous(requested, checked_history if previous_generation is None else previous_generation)
    strict = identity is not None or bool(previous_quota)
    local_search_limited = False
    identity = identity or MembershipIdentity()
    if previous_quota and len(eligible) < requested:
        raise ValueError(f"Nur {len(eligible)} geeignete Titel fuer 15 Plaetze.")
    if limit >= len(eligible) and not strict:
        selected = list(eligible)
        avoided = False
    else:
        generator = rng or random.SystemRandom()
        identities = [_track_id(track) for track in eligible]
        weights = _weights(identities, checked_history)
        remaining = list(zip(eligible, weights))
        selected = []
        previous = set(checked_history["last_set"])
        avoided = False
        used_content = set()
        old_count = 0
        cached_scores = {}
        cached_ranks = {}
        while remaining and len(selected) < limit:
            if cancel_check and cancel_check():
                raise InterruptedError()
            candidates = list(range(len(remaining)))
            if (not previous_quota and transition_score is not None and len(previous) == limit
                    and len(selected) == limit - 1
                    and all(_track_id(t) in previous for t in selected)):
                alternatives = [i for i in candidates if _track_id(remaining[i][0]) not in previous]
                if alternatives:
                    candidates = alternatives
                    avoided = True
            if compatibility is not None and selected:
                last_id = _track_id(selected[-1])
                scores = []
                for track, _ in remaining:
                    if cancel_check and cancel_check():
                        raise InterruptedError()
                    key = last_id, _track_id(track)
                    if key not in cached_scores:
                        cached_scores[key] = compatibility(selected[-1], track)
                    scores.append(cached_scores[key])
                if transition_score is None:
                    strongest = max(scores[i] for i in candidates)
                    candidates = [i for i in candidates if scores[i] == strongest]
                else:
                    # Actual mix-window scoring reads local evidence.
                    candidates.sort(key=lambda i: (scores[i], remaining[i][1]), reverse=True)
                    # Compare every eligible local objective, not just the
                    # first shortlist containing a positive score. Preserve
                    # global compatibility as the secondary tie-breaker.
                    # Keep all positive hard compatibility scores; inspect
                    # later groups rather than terminating at the first positive
                    # local score. For huge libraries, consider a deterministic
                    # stratified sample plus a top-ranked block; remaining
                    # tracks stay available to the verified repair search.
                    positive = [i for i in candidates if scores[i] > 0]
                    if positive:
                        candidates = positive
                    max_evaluations = 128
                    if len(candidates) > max_evaluations:
                        top = candidates[:64]
                        tail = candidates[64:]
                        sample = [tail[j * (len(tail)-1)//63] for j in range(64)]
                        candidates = top + sample
                        local_search_limited = True
                    strongest = None
                    winners = []
                    started = time.monotonic()
                    for i in candidates:
                        if cancel_check and cancel_check():
                            raise InterruptedError()
                        key = last_id, _track_id(remaining[i][0])
                        if key not in cached_ranks:
                            if strongest is not None and time.monotonic() - started >= 3.:
                                local_search_limited = True
                                break
                            cached_ranks[key] = transition_score(selected[-1], remaining[i][0])
                        rank = (cached_ranks[key], scores[i])
                        if strongest is None or rank > strongest:
                            strongest, winners = rank, [i]
                        elif rank == strongest:
                            winners.append(i)
                    candidates = winners
            index = generator.choices(
                candidates, weights=[remaining[i][1] for i in candidates], k=1
            )[0]
            track = remaining.pop(index)[0]
            if strict:
                try:
                    key = identity(track)
                    old = previous_member(track, identity, previous_quota)
                except InterruptedError:
                    raise
                except (OSError, ValueError):
                    # A missing/changed/unreadable audio identity cannot be
                    # a new track. Continue to other candidates.
                    continue
                if key in used_content or (previous_quota and old and old_count >= 7):
                    continue
                used_content.add(key)
                old_count += old
            selected.append(track)
            cached_scores.clear()
            cached_ranks.clear()
        selected_ids = {_track_id(track) for track in selected}
        if (not previous_quota and selected_ids == previous and previous
                and len(eligible) > limit and limit > 0):
            remaining_ids = {_track_id(track) for track, _ in remaining}
            replacements = []
            for track in eligible:
                if _track_id(track) not in remaining_ids:
                    continue
                try:
                    if not strict or identity(track) not in used_content:
                        replacements.append(track)
                except InterruptedError:
                    raise
                except (OSError, ValueError):
                    continue
            replacement = min(
                replacements,
                key=lambda track: (checked_history["last_exported"].get(_track_id(track), 0), _track_id(track)), default=None,
            )
            replace_index = max(
                range(len(selected)),
                key=lambda index: (
                    checked_history["last_exported"].get(_track_id(selected[index]), 0),
                    index,
                ),
            )
            if replacement is not None:
                selected[replace_index] = replacement
                avoided = True
    if previous_quota:
        validate_selected_membership(selected, requested, previous_quota, identity)
        avoided = True
    return selected, SelectionReport(
        requested=requested, eligible=len(eligible), selected=len(selected),
        avoided_previous_set=avoided, local_search_limited=local_search_limited,
    )
