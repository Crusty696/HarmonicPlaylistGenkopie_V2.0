"""Portable HPG playlist results, including the actual transition plans."""
import json
import os
from dataclasses import fields, replace
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import playlist_results as pr
from .models import Track
from .caching import track_to_dict, dict_to_track
from .pair_candidates import CandidateSnapshot
from .source_availability import source_is_available

_TYPES = {cls.__name__: cls for cls in (
    pr.PlaylistGenerationResult, pr.TrackOccurrence, pr.BoundaryResult,
    pr.ImmutableMetricsSnapshot, pr.ImmutableRecommendationSnapshot,
    pr.TransitionPlan, pr.GraphStats, pr.PathStats, CandidateSnapshot,
)}
_SEQUENCES = {cls.__name__: cls for cls in (tuple, pr._FrozenMapping, pr._FrozenSequence)}


def _decode_v1_track(row):
    # Vor Cache v184 schrieb das Setformat weder Messmethode noch Zeitversatz.
    if isinstance(row, dict) and "grid_phase_method" not in row and "grid_time_offset_ms" not in row:
        row = {**row, "grid_phase_method": "bass_fold", "grid_time_offset_ms": 0.0}
    return dict_to_track(row, check_feature_producer=False)


def save_result(path, result):
    tracks = {track.track_id: i for i, track in enumerate(result.tracks)}

    def internal_pair(key):
        # Die Profilwahl enthält auch Paare anderer Sets. Nur beide Endpunkte
        # vergleichen, damit interne Nichtnachbarn beim Umsortieren erhalten bleiben.
        pair = key.split("||") if isinstance(key, str) else key
        return (isinstance(pair, (tuple, list)) and len(pair) == 2
                and all(isinstance(path, str) and path in tracks for path in pair))

    result = replace(result, candidate_choice_snapshot=tuple(
        entry for entry in result.candidate_choice_snapshot
        if isinstance(entry, tuple) and len(entry) == 2 and internal_pair(entry[0])
    ))

    def encode(value):
        name = type(value).__name__
        if isinstance(value, Track):
            return {"track": tracks[value.track_id]}
        if name in _TYPES:
            return {"type": name, "fields": {f.name: encode(getattr(value, f.name)) for f in fields(value)}}
        if name in _SEQUENCES:
            return {"seq": name, "items": [encode(x) for x in value]}
        return value

    payload = {"version": 1, "tracks": [track_to_dict(t) for t in result.tracks], "result": encode(result)}
    with NamedTemporaryFile(dir=Path(path).parent, delete=False, mode="w", encoding="utf8") as f:
        try:
            json.dump(payload, f, ensure_ascii=False, allow_nan=False)
            f.close()
            os.replace(f.name, path)
        finally:
            f.close()
            Path(f.name).unlink(missing_ok=True)


def load_result(path):
    with open(path, encoding="utf8") as f:
        payload = json.load(f)
    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise ValueError("Unbekannte HPG-Setversion")
    raw_tracks = payload.get("tracks")
    if not isinstance(raw_tracks, list) or "result" not in payload:
        raise ValueError("Unvollständiges HPG-Set")
    tracks = [_decode_v1_track(row) for row in raw_tracks]

    def decode(value):
        if not isinstance(value, dict):
            return value
        if "track" in value:
            idx = value["track"]
            if isinstance(idx, bool) or not isinstance(idx, int) or not (0 <= idx < len(tracks)):
                raise ValueError("Ungültiger Track-Verweis im HPG-Set")
            return tracks[idx]
        if "seq" in value:
            seq_name = value["seq"]
            items = value.get("items")
            if not isinstance(seq_name, str) or seq_name not in _SEQUENCES or not isinstance(items, list):
                raise ValueError("Beschädigte Sequenz im HPG-Set")
            return _SEQUENCES[seq_name](decode(x) for x in items)
        type_name = value.get("type")
        type_fields = value.get("fields")
        if not isinstance(type_name, str) or type_name not in _TYPES or not isinstance(type_fields, dict):
            raise ValueError("Unbekannter oder beschädigter Objekttyp im HPG-Set")
        try:
            return _TYPES[type_name](**{k: decode(v) for k, v in type_fields.items()})
        except TypeError as exc:
            raise ValueError("Beschädigte Felder im HPG-Set") from exc

    result = decode(payload["result"])
    expected_recs = max(0, len(result.tracks) - 1) if isinstance(result, pr.PlaylistGenerationResult) else -1
    if not isinstance(result, pr.PlaylistGenerationResult) or len(result.recommendations) != expected_recs:
        raise ValueError("Unvollständiges HPG-Set")
    if (not isinstance(result.occurrences, tuple)
            or len(result.occurrences) != len(result.tracks)
            or any(not isinstance(item, pr.TrackOccurrence) or item.track is not track
                   for item, track in zip(result.occurrences, result.tracks))):
        raise ValueError("Widersprüchliche Track-Verweise im HPG-Set")
    ids = [item.occurrence_id for item in result.occurrences]
    if (len(set(ids)) != len(ids) or not isinstance(result.boundaries, tuple)
            or len(result.boundaries) != expected_recs):
        raise ValueError("Widersprüchliche Übergangsverweise im HPG-Set")
    # Die Vorschau nutzt die Empfehlung, die gespeicherte Wahl den Paarverweis.
    # Beide müssen zum selben benachbarten Titelpaar gehören.
    for i, (rec, edge) in enumerate(zip(result.recommendations, result.boundaries)):
        if (not isinstance(rec, pr.ImmutableRecommendationSnapshot)
                or not isinstance(edge, pr.BoundaryResult)
                or rec.index != i or edge.index != i
                or rec.from_occurrence_id != ids[i] or edge.from_occurrence_id != ids[i]
                or rec.to_occurrence_id != ids[i + 1] or edge.to_occurrence_id != ids[i + 1]):
            raise ValueError("Widersprüchliche Übergangsverweise im HPG-Set")
    return result


def missing_source_paths(result):
    """Report unavailable sources without preventing offline set inspection."""
    return tuple(dict.fromkeys(
        track.filePath or "" for track in result.tracks
        if not source_is_available(track.filePath)
    ))
