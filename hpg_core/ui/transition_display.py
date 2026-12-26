"""Zeitangaben, Mixpunktquellen und Übergangspläne für die Anzeige ohne Qt."""

import math

from ..config import MIX_POINT_UNSET
from ..transition_index import recommendations_by_index


def _mix_time(value):
    """Null Sekunden ist ein echter Zeitpunkt, fehlende Messwerte bleiben offen."""
    if isinstance(value, bool):
        return MIX_POINT_UNSET
    try:
        seconds = float(value)
    except (TypeError, ValueError, OverflowError):
        return MIX_POINT_UNSET
    return seconds if math.isfinite(seconds) and seconds >= 0 else MIX_POINT_UNSET


def _legacy_mix_time(adjusted, measured):
    point = _mix_time(adjusted)
    return point if point != MIX_POINT_UNSET else _mix_time(measured)


def resolve_transition_mix_points(transition) -> tuple[float, float, float]:
    """Loest die effektiven Mix-Punkte einer Transition auf.

    Paar-spezifische DJ-Brain-Werte (adjusted_*, Sentinel -1.0) haben Vorrang
    vor den per-Track-Werten. Audit 2026-07-17: vorher war dieses Muster
    dreifach kopiert (Render-Worker, Preview-Widget, Anzeige).

    Returns:
        (mix_out_a, mix_in_b, crossfade_seconds)
    """
    plan = getattr(transition, "plan", None)
    if plan is not None:
        return plan.mix_out_a, plan.mix_in_b, plan.overlap
    dj = getattr(transition, "dj_rec", None)
    mix_out = _legacy_mix_time(
        getattr(dj, "adjusted_mix_out_a", None),
        getattr(transition.from_track, "mix_out_point", None),
    )
    mix_in = _legacy_mix_time(
        getattr(dj, "adjusted_mix_in_b", None),
        getattr(transition.to_track, "mix_in_point", None),
    )
    crossfade = _mix_time(getattr(dj, "overlap_seconds", None))
    if crossfade <= 0:
        crossfade = float(getattr(transition, "overlap", None) or 16.0)
    return mix_out, mix_in, crossfade


def format_seconds_centiseconds(seconds: float) -> str:
    """Formatiert Sekunden erst an der Anzeigegrenze als MM:SS.ss."""
    value = float(seconds)
    if not math.isfinite(value):
        raise ValueError("Zeitwert muss endlich sein")
    sign = "-" if value < 0.0 else ""
    total_centiseconds = int(round(abs(value) * 100.0))
    minutes, remainder = divmod(total_centiseconds, 6000)
    whole_seconds, centiseconds = divmod(remainder, 100)
    return f"{sign}{minutes:02d}:{whole_seconds:02d}.{centiseconds:02d}"


def format_mix_point_display(seconds: float, bars: int) -> str:
    """Formatiert Mixpunkte; der Schema-Sentinel wird als nicht gesetzt gezeigt."""
    if seconds < 0:
        return "--:-- (- bars)"
    return f"{format_seconds_centiseconds(seconds)} ({bars} bars)"


# Kuerzel der zehn Teilwerte eines PairCandidate (Reihenfolge wie
# hpg_core.pair_candidates.FAKTOREN) fuer die Kandidatentabelle.
_TEILWERT_KUERZEL = (
    ("harmonic", "H"), ("bpm", "T"), ("energy", "E"), ("genre", "G"), ("groove", "Gr"),
    ("bass", "B"), ("timbre", "K"), ("mood", "S"), ("loudness", "L"), ("structure", "St"),
)


def kandidat_teilwerte_kurz(teilwerte: dict) -> str:
    """Teilwerte als Kurzform "H .75 T 1.0 ... L - St .07" (None -> "-")."""
    teile = []
    for name, kuerzel in _TEILWERT_KUERZEL:
        wert = teilwerte.get(name) if teilwerte else None
        if wert is None:
            text = "-"
        elif round(float(wert), 2) >= 1.0:
            text = "1.0"
        else:
            text = f"{float(wert):.2f}"[1:]   # ".75"
        teile.append(f"{kuerzel} {text}")
    return " ".join(teile)


def _table_point(pairs, index, field, measured):
    if index not in pairs:
        return _mix_time(measured), "Analyse"
    rec = pairs[index]
    plan = getattr(rec, "plan", None)
    if plan is None:
        return _mix_time(measured), "Ungeplant (Analysewert)"
    rank = int(getattr(rec, "kandidat_aktiv", 0) or 0)
    source = f"Übergangsplan · Kandidatenrang {rank}" if rank > 0 else "Übergangsplan"
    return float(getattr(plan, field)), source


def mixpunkte_fuer_tabelle(index: int, track, recs) -> tuple:
    """Mix-In/Mix-Out fuer die Tabellenzeile `index`: aus der Empfehlung des
    Paars (TransitionPlan) wenn vorhanden, sonst Track-Wert (Analyse).
    Rueckgabe (mix_in, quelle_in, mix_out, quelle_out)."""
    pairs = recommendations_by_index(recs)
    mix_in, quelle_in = _table_point(pairs, index - 1, "mix_in_b", getattr(track, "mix_in_point", None))
    mix_out, quelle_out = _table_point(pairs, index, "mix_out_a", getattr(track, "mix_out_point", None))
    return mix_in, quelle_in, mix_out, quelle_out


def ungeplant_begruendung(recommendations, index):
    """Liest die Diagnose des vorhandenen Ergebnisses ohne neue Paarbewertung."""
    rec = recommendations_by_index(recommendations).get(index)
    if rec is not None and getattr(rec, "plan", None) is None:
        notes = str(getattr(rec, "notes", "") or "").strip()
        if notes and not notes.startswith("UNGEPLANT"):
            return notes
    return "Keine Übergangsfreigabe\nEin genauer Ablehnungsgrund liegt für dieses Ergebnis nicht vor."


def transition_plans_fuer_timeline(playlist, recommendations) -> list:
    """Positionsliste fuer die Timeline; fehlende Paare bleiben None-Luecken."""
    pairs = recommendations_by_index(recommendations)
    return [getattr(pairs.get(i), "plan", None) for i in range(len(playlist) - 1)]


def empfehlung_fuer_paar(recommendations, index: int):
    """Liefert nur eine Empfehlung mit ausfuehrbarem TransitionPlan."""
    rec = recommendations_by_index(recommendations).get(index)
    return rec if getattr(rec, "plan", None) is not None else None
