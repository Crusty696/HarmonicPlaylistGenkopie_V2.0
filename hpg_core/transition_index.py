"""Gemeinsame Zuordnung von Übergangsempfehlungen für Anzeige und Export."""

import hashlib
import json

from .rating_scale import NOTES


def preview_candidates(transition):
    """Liefert den Satz, die aktive Bewertungsvorlage und ihre Anzeigeposition."""
    active_rank = getattr(transition, "kandidat_aktiv", 0)
    candidates = getattr(transition, "kandidaten", ()) or ()
    candidate_set_snapshot = []
    for candidate in candidates:
        if type(candidate) is not dict:
            raise ValueError("Ungültiger Kandidat")
        candidate_flags = candidate.get("flags")
        out_candidate = candidate.get("out_a")
        in_candidate = candidate.get("in_b")
        candidate_set_snapshot.append({
            "rank": candidate.get("rang"),
            "t_out": candidate.get("t_out"),
            "t_in": candidate.get("t_in"),
            "blend_bars": candidate.get("blend_bars"),
            "score": candidate.get("score"),
            "components": candidate.get("teilwerte"),
            "out_schemas": (out_candidate.get("schema")
                            if type(out_candidate) is dict else []),
            "in_schemas": (in_candidate.get("schema")
                           if type(in_candidate) is dict else []),
            "deep_features": (candidate_flags.get("deep_features")
                              if type(candidate_flags) is dict else None),
        })
    ranks = [item["rank"] for item in candidate_set_snapshot]
    if (type(active_rank) is not int
            or any(type(rank) is not int or rank <= 0 for rank in ranks)
            or len(set(ranks)) != len(ranks)
            or active_rank not in (ranks or [0])):
        raise ValueError("Ungültige Kandidatenränge")
    candidate_snapshot = None
    position = ranks.index(active_rank) + 1 if ranks else 0
    if position:
        active = candidate_set_snapshot[position - 1]
        candidate_snapshot = {
            key: active[key] for key in (
                "rank", "t_out", "t_in", "blend_bars", "score", "components", "deep_features"
            )
        }
    return candidate_set_snapshot, candidate_snapshot, position


def transition_rating_id(source):
    """Stabile Bindung der Hörnote an Plan, Kandidaten und Vorschau."""
    payload = json.dumps(source, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return "transition:" + hashlib.sha256(payload).hexdigest()


def rating_source_matches(key, source):
    """Ältere freie Schlüssel enthalten keinen Quellhash."""
    if not isinstance(key, str) or not isinstance(source, dict):
        return False
    if not key.startswith("transition:"):
        return True
    try:
        return key == transition_rating_id(source)
    except (TypeError, ValueError):
        return False


def rated_candidate_count(records, candidate_set_id, candidate_set_snapshot) -> int:
    """Zähle pro Satz und Rang höchstens eine gültige Hörnote."""
    available_ranks = {
        item["rank"] for item in candidate_set_snapshot
        if type(item.get("rank")) is int and item["rank"] > 0
    }
    rated_ranks = set()
    for key, entry in records.items():
        if type(entry) is not dict or type(entry.get("source")) is not dict:
            continue
        saved_source = entry["source"]
        saved_candidate = saved_source.get("candidate_snapshot")
        rank = saved_candidate.get("rank") if type(saved_candidate) is dict else None
        note = entry.get("note")
        if (saved_source.get("candidate_set_id") == candidate_set_id
                and type(rank) is int and rank in available_ranks
                and type(note) is int and note in NOTES
                and rating_source_matches(key, saved_source)):
            rated_ranks.add(rank)
    return len(rated_ranks)


def recommendations_by_index(recommendations) -> dict:
    """Nur ohne Paarindex gilt die Listenposition. Explizite Paare haben Vorrang."""
    by_index = {}
    explicit = set()
    missing = object()
    for position, rec in enumerate(recommendations or ()):
        index = getattr(rec, "index", missing)
        if index is missing:
            by_index.setdefault(position, rec)
            continue
        # Ältere Daten können den Paarindex als Dezimaltext enthalten.
        if isinstance(index, str) and index.isdecimal():
            try:
                index = int(index)
            except ValueError:
                continue
        if type(index) is not int or index < 0:
            continue
        # Widersprüchliche explizite Angaben dürfen gesperrte Cues nicht
        # nachträglich für Vorschau oder Export freigeben.
        if index in explicit and getattr(by_index[index], "plan", None) is None:
            continue
        by_index[index] = rec
        explicit.add(index)
    return by_index
