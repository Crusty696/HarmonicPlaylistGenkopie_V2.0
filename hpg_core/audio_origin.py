"""Additional, independent audio evidence. Never changes the grid or a mix point."""
import hashlib
import json
import logging
import math

import numpy as np

from .config import PHRASE_CONFIDENCE_MIN
from .downbeat import (BEATGRID_MAX_INTERVAL_DEVIATION, DOWNBEAT_RELIABLE_MIN,
                       EXACT_BEAT_SYNC_TOLERANCE_SECONDS as SYNC,
                       _fold_votes_to_measured_period, _vote_margin_confidence)
from .grid_evidence import MAX_CONSTANT_OFFSET_MS, pick_kick_rich_starts, second_energy
from .measurement_contract import BEATGRID_WINDOW_SECONDS as WIDTH
from .models import SUPPORTED_PHRASE_UNITS

logger = logging.getLogger(__name__)
MODELS = ("model7", "model8")


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _disjoint(starts, excluded, duration):
    return (len(starts) == 3 and all(_number(x) and 0 <= x <= duration - WIDTH for x in starts)
            and all(abs(x - y) >= WIDTH for i, x in enumerate(starts)
                    for y in (*starts[:i], *excluded)))


def _agrees(windows, bpm, anchor):
    """Reject missing or conflicting model positions before measuring a new window."""
    period = 60 / bpm
    if len(windows) != 3:
        return False
    for window in windows:
        votes = window.get("results") or []
        if (window.get("status") != "evaluated" or window["duration_s"] != WIDTH
                or len(votes) != 2 or {v["model_id"] for v in votes} != set(MODELS)):
            return False
        for v in votes:
            decoder = v.get("decoder") or {}
            if (v.get("status") != "ok" or decoder.get("status") != "ok"
                    or decoder.get("ambiguous") is not False
                    or not _number(decoder.get("bpm"))
                    or abs(decoder["bpm"] / bpm - 1) > BEATGRID_MAX_INTERVAL_DEVIATION):
                return False
            ones = set()
            for beat in decoder["beats"]:
                if beat.get("observed") is not True:
                    continue
                t = beat["time_s"]
                if not _number(t) or not window["start_s"] <= t < window["start_s"] + WIDTH:
                    return False
                n = round((t - anchor) / period)
                # Model frame times only identify the beat number. The independent
                # PCM measurement below must still pass the full 6 ms gate.
                if (abs(t - anchor - n * period) * 1000 > MAX_CONSTANT_OFFSET_MS
                        or n % 4 + 1 != beat["position"]):
                    return False
                if beat["position"] == 1:
                    ones.add(n)
            if len(ones) < 3:
                return False
    return True


def _phrase_half(values, first, bar):
    from .structure_analyzer import _estimate_phrase_unit_diagnostics
    unit, _, score, margin = _estimate_phrase_unit_diagnostics(
        values, (np.arange(len(values)) + .5) * bar, 240 / bar, use_prior=False)
    if unit is None:
        return None
    indices = (first + np.arange(len(values))) % unit
    votes = np.bincount(indices, weights=values, minlength=unit)
    if _fold_votes_to_measured_period(votes).size != unit:
        return None
    confidence = _vote_margin_confidence(votes)
    if confidence < PHRASE_CONFIDENCE_MIN:
        return None
    return dict(unit=int(unit), phase=int(votes.argmax()), confidence=confidence,
                score=float(score), margin=float(margin))


def _phrase(song, sr, bpm, anchor):
    """Two separate halves must detect the same period AND residue class."""
    bar = 240 / bpm
    count = int((len(song) / sr - anchor) / bar)
    if count < 82:
        return None
    edges = np.rint((anchor + np.arange(count * 4 + 1) * bar / 4) * sr).astype(int)
    # Beat-resolved energy changes between adjacent bars. Drop the difference
    # across the split so the two votes have no shared PCM.
    energy = np.add.reduceat(np.square(song[:edges[-1]], dtype=np.float64), edges[:-1])
    levels = 10 * np.log10(1.e-8 + energy / np.diff(edges)).reshape(-1, 4)
    halves = []
    boundaries = []
    for start, end in ((0, count // 2), (count // 2, count)):
        change = np.linalg.norm(np.diff(levels[start:end], axis=0), axis=1)
        median = np.median(change)
        strong = np.maximum(0., change - median - np.median(np.abs(change - median)))
        result = _phrase_half(strong, start + 1, bar)
        if result is None:
            return None
        marks = [int(i) for i in np.flatnonzero(strong > 0) + start + 1
                 if i % result["unit"] == result["phase"]]
        if len(marks) < 3:
            return None
        halves.append(result)
        boundaries.extend(marks)
    if any(halves[0][k] != halves[1][k] for k in ("unit", "phase")):
        return None
    return dict(halves=halves, bars=boundaries, count=count)


def _valid_phrase(phrase, duration_bars):
    from .structure_analyzer import PHRASE_ESTIMATE_MIN_MARGIN, PHRASE_ESTIMATE_MIN_SCORE
    if type(phrase) is not dict or set(phrase) != {"halves", "bars", "count"}:
        return False
    halves, bars, count = phrase["halves"], phrase["bars"], phrase["count"]
    if (type(count) is not int or not 82 <= count <= duration_bars
            or not isinstance(halves, list) or len(halves) != 2 or type(bars) is not list
            or not all(type(i) is int and 0 < i < count for i in bars)
            or sorted(set(bars)) != bars):
        return False
    for vote, lo, hi in zip(halves, (0, count // 2), (count // 2, count)):
        if (type(vote) is not dict or type(vote["unit"]) is not int
                or vote["unit"] not in SUPPORTED_PHRASE_UNITS
                or type(vote["phase"]) is not int or not 0 <= vote["phase"] < vote["unit"]
                or hi - lo - 1 < 2 * vote["unit"] + 8
                or sum(lo < i < hi for i in bars) < 3 or count // 2 in bars
                or any(i % vote["unit"] != vote["phase"] for i in bars)
                or not all(_number(vote[k]) for k in ("confidence", "score", "margin"))
                or not PHRASE_CONFIDENCE_MIN <= vote["confidence"] <= 1
                or not PHRASE_ESTIMATE_MIN_SCORE <= vote["score"] <= 1
                or not PHRASE_ESTIMATE_MIN_MARGIN <= vote["margin"] <= 2):
            return False
    return halves[0]["unit"] == halves[1]["unit"]


def _inputs(track):
    pcm = getattr(track, "_pcm_identity", None)
    if (track.beatgrid_source != "audio" or track.bar_position_status != "audio_estimate"
            or track.beatgrid_status != "verified" or track.bar_position_usage_blocked
            or not 0 <= track.beatgrid_max_phase_error_ms <= SYNC * 1000
            or not DOWNBEAT_RELIABLE_MIN <= track.downbeat_confidence < 1
            or not isinstance(pcm, str) or len(pcm) != 64
            or any(c not in "0123456789abcdef" for c in pcm)):
        return None
    diag = track.measurement_diagnostics
    anchor = diag["anchor"]
    grid = diag["grid"]
    windows = track.neural_analysis["beat_windows"]
    starts = [w["start_s"] for w in windows]
    if (anchor["neural"]["transient"] is not False or anchor["reference"] is not None
            or anchor["method"] != "model_grid" or anchor["anchor_s"] != track.first_downbeat
            or grid["status"] != "verified" or grid.get("decode_failures")
            or not _disjoint(starts, (), track.duration)
            or not _agrees(windows, track.bpm, track.first_downbeat)):
        return None
    offsets = [w["offset_seconds"] for w in grid["window_diagnostics"]]
    if len(offsets) != track.beatgrid_windows_checked or len(offsets) < 3:
        return None
    return starts + offsets


def _digest(track, evidence):
    payload = [track.filePath, track._pcm_identity, track.duration, track.bpm,
               track.first_downbeat, track.neural_analysis["fingerprint"],
               track.neural_analysis["beat_windows"], track.measurement_diagnostics["grid"],
               evidence]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()


def verified_origin(track, witness):
    """Optional cache evidence can expire without discarding the core track."""
    if type(witness) is not dict:
        return None
    try:
        data = witness["data"]
        if "reason" in data:
            return None
        excluded = _inputs(track)
        if (excluded is None or data["version"] != 1 or witness["digest"] != _digest(track, data)
                or not data["source"] or not DOWNBEAT_RELIABLE_MIN <= data["section"] < 1
                or not _disjoint(data["starts"], excluded, track.duration)
                or any(not _number(data[k]) or not 0 <= data[k] <= SYNC * 1000
                       for k in ("bass_ms", "attack_ms"))):
            return None
        rows = data["windows"]
        expected = {(s, m) for s in data["starts"] for m in MODELS}
        if len(rows) != 6 or {(r["start_s"], r["model_id"]) for r in rows} != expected:
            return None
        bar = 240 / track.bpm
        for r in rows:
            delta = abs((r["anchor_s"] - track.first_downbeat + bar / 2) % bar - bar / 2)
            if (r["status"] != "confirmed" or r["reason"] != "measured"
                    or not DOWNBEAT_RELIABLE_MIN <= r["confidence"] < 1
                    or not r["start_s"] <= r["anchor_s"] < r["start_s"] + WIDTH
                    or not delta <= SYNC or round(delta * 1000, 3) != r["phase_error_ms"]):
                return None
        if data["phrase"] is not None and not _valid_phrase(
                data["phrase"], math.ceil((track.duration - track.first_downbeat) / bar)):
            return None
        return data
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, ArithmeticError):
        return None


def _measure(track, song, sr, phrase):
    from . import analysis
    from .model_grid import section_downbeat
    from .transition_renderer import _source_state

    excluded = _inputs(track)
    if excluded is None:
        return "model_positions"
    source = _source_state(track.filePath)
    bpm, anchor = track.bpm, track.first_downbeat
    section = section_downbeat(song, sr, 60 / bpm, anchor)
    if not source or section is None or section[0] != 0:
        return "section"
    starts = pick_kick_rich_starts(second_energy(song, sr), WIDTH, exclude=excluded)
    if not starts or not _disjoint(starts, excluded, track.duration):
        return "insufficient_windows"
    windows = analysis._collect_beat_windows(track.filePath, track.duration, song, sr,
                                            window_starts=starts, retain_audio=True)
    if [w["start_s"] for w in windows] != list(starts) or not _agrees(windows, bpm, anchor):
        return "control_positions"
    measured = analysis._measure_bar_windows(bpm, anchor, windows)
    if measured["status"] != "audio_confirmed":
        return measured["reason"]
    bass = measured["_final_validation"]
    attack = analysis.validate_beatgrid_windows(
        [(w["start_s"], w["_audio"]) for w in windows], 44100, bpm,
        anchor=anchor, phase_method="native_attack_v1")
    if any(v.status != "verified" or v.windows_checked != 3
           or not _number(v.max_phase_error_ms) or not 0 <= v.max_phase_error_ms <= SYNC * 1000
           for v in (bass, attack)):
        return "phase"
    if _source_state(track.filePath) != source:
        return "source_changed"
    data = dict(version=1, starts=list(starts), source=source, section=section[1],
                windows=measured["windows"], bass_ms=bass.max_phase_error_ms,
                attack_ms=attack.max_phase_error_ms, phrase=phrase)
    witness = dict(data=data, digest=_digest(track, data))
    if verified_origin(track, witness) is None:
        return "invalid_measurement"
    track._audio_origin = witness
    return "audio_span" if data["phrase"] else "audio_bar"


_REASONS = {
    "model_positions": "Die Modellfenster bestätigen die Eins nicht durchgängig.",
    "section": "Die Abschnittswechsel bestätigen die Eins nicht.",
    "insufficient_windows": "Drei unabhängige Kontrollfenster fehlen.",
    "control_positions": "Die Kontrollfenster bestätigen die Schlagpositionen nicht.",
    "weak_audio": "Der Taktanfang ist im Kontrollfenster zu schwach.",
    "audio_phase_conflict": "Der Taktanfang weicht im Kontrollfenster um mehr als 6 ms ab.",
    "final_grid_rejected": "Das Kontrollraster stimmt nicht überein.",
    "phase": "Bass und Anschlag bestätigen die Phase nicht gemeinsam.",
}


def cached_evidence(track, witness):
    """Partial observations are for display only. They cannot certify a cue."""
    if type(witness) is not dict:
        return None
    try:
        data = witness["data"]
        if "reason" not in data:
            return verified_origin(track, witness)
        if (data["version"] == 1 and data["reason"] in _REASONS
                and track.beatgrid_source == "audio" and track.beatgrid_status == "verified"
                and track.bar_position_status == "audio_estimate"
                and witness["digest"] == _digest(track, data)
                and (data["phrase"] is None or _valid_phrase(data["phrase"],
                     math.ceil((track.duration - track.first_downbeat) * track.bpm / 240)))):
            return data
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, ArithmeticError):
        return None
    return None


def summary(track):
    data = cached_evidence(track, getattr(track, "_audio_origin", None))
    if not data:
        return ""
    reason = data.get("reason")
    bar = _REASONS[reason] if reason else "Bei der Analyse bestätigten drei Kontrollfenster die Eins."
    phrase = data["phrase"]
    if not phrase:
        return bar + " Keine übereinstimmende Phrasenlänge in beiden Hälften."
    unit = phrase["halves"][0]["unit"]
    return f"{bar} Beide Hälften zeigen eine Wiederholung nach {unit} Takten."


def attach(track, song, sr):
    if hasattr(track, "_audio_origin"):
        del track._audio_origin
    try:
        if (track.beatgrid_source != "audio" or track.bar_position_status != "audio_estimate"
                or track.beatgrid_status != "verified" or not getattr(track, "_pcm_identity", None)
                or track.bar_position_usage_blocked
                or track.measurement_diagnostics["anchor"]["method"] != "model_grid"):
            return "not_applicable"
        phrase = _phrase(song, sr, track.bpm, track.first_downbeat)
        status = _measure(track, song, sr, phrase)
        if status in _REASONS:
            data = dict(version=1, reason=status, phrase=phrase)
            track._audio_origin = dict(data=data, digest=_digest(track, data))
        return status
    except Exception:
        logger.warning("Zusätzliche Taktprüfung nicht verfügbar", exc_info=True)
        return "unavailable"


def local_status(track, renderer, cue, end):
    """Only count observed boundaries in the current, unstretched render."""
    data = verified_origin(track, getattr(track, "_audio_origin", None))
    if not data or not isinstance(renderer, dict):
        return {}
    span = renderer.get("nominal_source_range_s")
    if (renderer.get("applied_stretch_rate") != 1 or renderer.get("nominal_cue_s") != cue
            or json.dumps(renderer.get("source_before")) != json.dumps(data["source"])
            or not isinstance(span, (tuple, list)) or len(span) != 2
            or not all(_number(x) for x in (cue, end, *span))
            or not 0 <= cue < end <= track.duration
            or abs(span[0] - cue) > SYNC or abs(span[1] - end) > SYNC):
        return {}
    bar = 240 / track.bpm
    index = round((cue - track.first_downbeat) / bar)
    stop = round((end - track.first_downbeat) / bar)
    if any(abs(t - track.first_downbeat - bar * index) > SYNC for t in (cue, span[0])):
        return {}
    status = dict(bar_origin_confirmed=True, bar_origin_status="audio_verified")
    phrase = data["phrase"]
    if (phrase and index in phrase["bars"]
            and (track.phrase_unit_source != "audio_novelty"
                 or track.phrase_unit == phrase["halves"][0]["unit"])):
        status.update(phrase_origin_confirmed=True, phrase_origin_status="audio_boundary_verified")
        if (stop > index and stop in phrase["bars"]
                and all(abs(t - track.first_downbeat - bar * stop) <= SYNC for t in (end, span[1]))):
            status.update(phrase_period_confirmed=True, phrase_period_status="audio_span_verified")
    return status
