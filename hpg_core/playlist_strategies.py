"""Strategien mit explizitem Bewertungskontext, unabhängig von der Fassade."""
from __future__ import annotations

import bisect
import math
import heapq
from dataclasses import dataclass
from functools import lru_cache, wraps
from typing import Callable, List, Optional, Tuple
from . import models as _models
from .models import Track, effective_bpm_diff


def peak_time_target(start, total, peak):
    """Die ursprüngliche Peak-Time-Kurve auf der Uhr des Sets."""
    progress = start / total if total > 0 else 0.
    if progress < peak:
        return (progress / peak) ** 1.5
    return 1. - ((progress - peak) / (1. - peak)) ** .7


def context_bonus(current, candidate, target, trend, streak, genre_weight, genre, compatibility):
    """Gemeinsame Kontextwertung für vorläufige Sortierung und fertige Kette."""
    delta = candidate.energy - current.energy
    score = 10. - min(30., abs(candidate.energy - target)) / 3.
    if abs(trend) >= 5. and trend * delta > 0 and abs(delta) <= 25:
        score += 5.
    if genre_weight > 0:
        left, right = genre(current), genre(candidate)
        score += genre_weight * (compatibility(left, right) - .5) * 20.
        if streak >= 4:
            score += genre_weight * (4. if right != left else -6.)
    if abs(candidate.bpm - current.bpm) < .5 and candidate.camelotCode == current.camelotCode and abs(delta) < 5:
        score -= 12.
    if abs(delta) > 35:
        score -= 15.
    return score


def _build_bpm_index(tracks: list[Track]) -> tuple[list[float], list[int]]:
    """Sortierter BPM-Index fuer schnelle Bereichsabfragen ohne Ordnungsverlust."""
    pairs = sorted((float(track.bpm), idx) for idx, track in enumerate(tracks))
    return [p[0] for p in pairs], [p[1] for p in pairs]


def _compatible_active_indices(
    bpm: float,
    bpm_tolerance: float,
    sorted_bpms: list[float],
    sorted_orig: list[int],
    active: list[bool],
    excluded_idx: int = -1,
) -> list[int]:
    """Liefert aktive Indizes im BPM-Toleranzfenster in exakter Eingabereihenfolge."""
    eps = 1e-9
    lo1 = bpm - bpm_tolerance - eps
    hi1 = bpm + bpm_tolerance + eps
    i0 = bisect.bisect_left(sorted_bpms, lo1)
    i1 = bisect.bisect_right(sorted_bpms, hi1)
    if not _models.BPM_HALF_DOUBLE_ENABLED:
        matched = [
            sorted_orig[k] for k in range(i0, i1)
            if active[sorted_orig[k]] and sorted_orig[k] != excluded_idx
        ]
        matched.sort()
        return matched

    lo2 = (bpm - bpm_tolerance) * 0.5 - eps
    hi2 = (bpm + bpm_tolerance) * 0.5 + eps
    lo3 = (bpm - bpm_tolerance) * 2.0 - eps
    hi3 = (bpm + bpm_tolerance) * 2.0 + eps
    seen: set[int] = set()
    for lo, hi in ((lo1, hi1), (lo2, hi2), (lo3, hi3)):
        a = bisect.bisect_left(sorted_bpms, lo)
        b = bisect.bisect_right(sorted_bpms, hi)
        for k in range(a, b):
            orig = sorted_orig[k]
            if active[orig] and orig != excluded_idx:
                seen.add(orig)
    return sorted(seen)


def _effective_energy_context(options: dict) -> dict:
    """Nur Context Flow hat ein festes Ziel. Die Bedienwerte bleiben unveraendert."""
    if options.get("target_energy") is not None and options.get("energy_direction") != "Auto":
        return dict(options, energy_direction="Auto")
    return options


def _report_order(order, options):
    progress = options.get("order_progress")
    if progress is not None:
        progress(tuple(order))


def _reports_final_order(sorter):
    @wraps(sorter)
    def report(self, tracks, bpm_tolerance, *args, **kwargs):
        result = sorter(self, tracks, bpm_tolerance, *args, **kwargs)
        _report_order(result, kwargs)
        return result
    return report


@dataclass(frozen=True)
class StrategyServices:
    ENERGY_WAVE_FENSTER: float
    LOOKAHEAD_FUTURE_WEIGHT: float
    LOOKAHEAD_TOP_K: float
    _apply_harmonic_smoothing: Callable
    _check_cancel: Callable
    _context_target_energy: Callable
    _find_best_starting_track: Callable
    _peak_time_curve: Callable
    _prepare_track_metrics: Callable
    _remove_track: Callable
    _resolve_track_genre: Callable
    _small_pool_order: Callable
    _track_cache_key: Callable
    _transition_path_score: Callable
    calculate_transition_objective: Callable
    calculate_compatibility: Callable
    get_genre_compatibility: Callable
    _sort_harmonic_flow: Callable


class PlaylistStrategies:
    def __init__(self, services: StrategyServices):
        self.services = services

    def _harmonic_set_order(self, tracks, bpm_tolerance, options):
        """Exact directed path for a DJ set of up to twelve tracks."""
        pool = sorted(tracks, key=lambda track: (track.filePath, track.fileName, track.title))
        count = len(pool)
        edges = {}
        for i, source in enumerate(pool):
            for j, target in enumerate(pool):
                if i == j:
                    continue
                score = self.services.calculate_transition_objective(
                    source, target, bpm_tolerance, **options)
                harmonic = self.services.calculate_compatibility(
                    source, target, bpm_tolerance, **options)
                difference, _ = effective_bpm_diff(source.bpm, target.bpm)
                edges[i, j] = (int(score > 0), score, harmonic, -difference)

        @lru_cache(None)
        def best(previous, remaining):
            self.services._check_cancel(options.get("cancel_check"))
            if not remaining:
                return (0, 0, 0, 0), ()
            best_score = best_path = None
            for index in range(count):
                bit = 1 << index
                if not remaining & bit:
                    continue
                tail, path = best(index, remaining ^ bit)
                edge = edges[previous, index] if previous >= 0 else (0, 0, 0, 0)
                score = tuple(a + b for a, b in zip(edge, tail))
                if best_score is None or score > best_score:
                    best_score, best_path = score, (index,) + path
            return best_score, best_path

        try:
            _, order = best(-1, (1 << count) - 1)
            return [pool[index] for index in order]
        finally:
            best.cache_clear()

    @_reports_final_order
    def _sort_harmonic_flow(self,
        tracks: list[Track], bpm_tolerance: float, **kwargs
    ) -> list[Track]:
        """Enhanced harmonic flow using look-ahead and backtracking to avoid local optima."""
        cancel_check = kwargs.get("cancel_check")
        self.services._check_cancel(cancel_check)
        if len(tracks) <= 6:
            # Kleine Pools vollständig lösen: ein lokal guter Start kann eine
            # Sackgasse erzeugen, obwohl eine lückenlose gerichtete Kette existiert.
            # Jedes Paar nur einmal bewerten, auch bei bis zu 720 Reihenfolgen.
            edge_scores = {}
            def complete_path_score(order):
                scores = []
                for a, b in zip(order, order[1:]):
                    key = (id(a), id(b))
                    if key not in edge_scores:
                        edge_scores[key] = self.services.calculate_transition_objective(a, b, bpm_tolerance, **kwargs)
                    scores.append(edge_scores[key])
                return sum(score > 0 for score in scores), sum(scores)
            return self.services._small_pool_order(
                tracks,
                complete_path_score,
                cancel_check,
            )

        if len(tracks) <= 12:
            return self._harmonic_set_order(tracks, bpm_tolerance, kwargs)

        # Create a local cache specifically to avoid repeated function calls during lookahead
        # and pass it to _find_best_starting_track as well.
        compat_cache = {}

        # Capture kwargs in closure for nested function
        compat_kwargs = kwargs.copy()
        compat_kwargs["compat_cache"] = compat_cache

        use_bpm_index = (
            math.isfinite(float(bpm_tolerance))
            and float(bpm_tolerance) >= 0.0
            and all(math.isfinite(float(t.bpm)) for t in tracks)
        )
        sorted_bpms, sorted_orig = _build_bpm_index(tracks) if use_bpm_index else ([], [])
        active = [True] * len(tracks)
        track_to_indices: dict[int, list[int]] = {}
        for idx, track in enumerate(tracks):
            track_to_indices.setdefault(id(track), []).append(idx)

        def _obj_cached(src: Track, dst: Track) -> float:
            cache_key = (self.services._track_cache_key(src), self.services._track_cache_key(dst))
            cached = compat_cache.get(cache_key)
            if cached is not None:
                return cached
            val = self.services.calculate_transition_objective(
                src, dst, bpm_tolerance, **kwargs
            )
            compat_cache[cache_key] = val
            return val

        def _best_future_score(candidate: Track, cand_idx: int) -> float:
            """Leaf of depth-2 lookahead without allocating next_remaining."""
            best_future = -1.0
            if use_bpm_index:
                cand_indices = _compatible_active_indices(
                    float(candidate.bpm), float(bpm_tolerance),
                    sorted_bpms, sorted_orig, active, excluded_idx=cand_idx,
                )
                for other_idx in cand_indices:
                    self.services._check_cancel(cancel_check)
                    other = tracks[other_idx]
                    if other is candidate:
                        continue
                    sc = _obj_cached(candidate, other)
                    if sc == 0:
                        continue
                    if sc > best_future:
                        best_future = sc
            else:
                for other_idx, other in enumerate(tracks):
                    if not active[other_idx] or other is candidate:
                        continue
                    self.services._check_cancel(cancel_check)
                    sc = _obj_cached(candidate, other)
                    if sc == 0:
                        continue
                    if sc > best_future:
                        best_future = sc
            return best_future

        def _lookahead_best(current: Track, remaining_count: int) -> Tuple[Optional[int], float]:
            """Depth-2 lookahead with BPM index and zero list allocations."""
            if remaining_count <= 0:
                return None, 0.0

            scored = []
            if use_bpm_index:
                cand_indices = _compatible_active_indices(
                    float(current.bpm), float(bpm_tolerance),
                    sorted_bpms, sorted_orig, active,
                )
            else:
                cand_indices = [idx for idx in range(len(tracks)) if active[idx]]

            for cand_idx in cand_indices:
                self.services._check_cancel(cancel_check)
                candidate = tracks[cand_idx]
                immediate_score = _obj_cached(current, candidate)
                if immediate_score == 0:
                    continue
                scored.append((immediate_score, cand_idx))

            if not scored:
                return None, -1

            top_scored = heapq.nlargest(
                self.services.LOOKAHEAD_TOP_K,
                scored,
                key=lambda item: item[0],
            )

            best_idx = None
            best_total_score = -1
            for immediate_score, cand_idx in top_scored[:self.services.LOOKAHEAD_TOP_K]:
                self.services._check_cancel(cancel_check)
                candidate = tracks[cand_idx]
                future_score = 0.0
                if remaining_count > 1:
                    future_score = _best_future_score(candidate, cand_idx)
                total_score = immediate_score + self.services.LOOKAHEAD_FUTURE_WEIGHT * future_score
                if total_score > best_total_score:
                    best_total_score = total_score
                    best_idx = cand_idx

            return best_idx, best_total_score

        # Start with a track that has good overall connectivity
        start_track = self.services._find_best_starting_track(tracks, bpm_tolerance, **compat_kwargs)
        start_idx = track_to_indices[id(start_track)].pop(0)
        active[start_idx] = False
        remaining_count = len(tracks) - 1
        final_playlist = [start_track]
        _report_order(final_playlist, kwargs)

        current_track = start_track
        while remaining_count > 0:
            self.services._check_cancel(cancel_check)
            best_idx, score = _lookahead_best(current_track, remaining_count)

            if best_idx is not None and score > 0:
                chosen_idx = best_idx
            else:
                chosen_idx = min(
                    (idx for idx in range(len(tracks)) if active[idx]),
                    key=lambda idx: effective_bpm_diff(current_track.bpm, tracks[idx].bpm)[0],
                )

            active[chosen_idx] = False
            remaining_count -= 1
            chosen = tracks[chosen_idx]
            final_playlist.append(chosen)
            current_track = chosen
            _report_order(final_playlist, kwargs)

        return final_playlist


    @_reports_final_order
    def _sort_directional_bpm(self,
        tracks: list[Track],
        bpm_tolerance: float,
        reverse: bool,
        **kwargs,
    ) -> list[Track]:
        """Sortiert nach BPM und nutzt bei Gleichstand das volle Uebergangsziel."""
        cancel_check = kwargs.get("cancel_check")
        self.services._check_cancel(cancel_check)
        if len(tracks) <= 1:
            return list(tracks)

        bpm_ordered = sorted(tracks, key=lambda track: track.bpm, reverse=reverse)
        result: list[Track] = []
        position = 0

        while position < len(bpm_ordered):
            self.services._check_cancel(cancel_check)
            reference_bpm = bpm_ordered[position].bpm
            group = []
            while position < len(bpm_ordered) and math.isclose(
                bpm_ordered[position].bpm, reference_bpm, abs_tol=1e-9
            ):
                group.append(bpm_ordered[position])
                position += 1

            if len(group) == 1:
                result.extend(group)
                _report_order(result, kwargs)
                continue

            # Gerichtete Paarwerte genau einmal je eindeutigem Track in der
            # BPM-Gruppe berechnen und beste verbleibende Nachfolger per
            # monotonem Zeiger fortschreiben (O(m^2) statt O(m^3)).
            unique_tracks: list[Track] = []
            id_to_idx: dict[int, int] = {}
            rem_count: list[int] = []
            for track in group:
                tid = id(track)
                idx = id_to_idx.get(tid)
                if idx is None:
                    idx = len(unique_tracks)
                    id_to_idx[tid] = idx
                    unique_tracks.append(track)
                    rem_count.append(1)
                else:
                    rem_count[idx] += 1

            u = len(unique_tracks)
            obj_matrix: list[list[float]] = [[0.0] * u for _ in range(u)]
            ranked_out: list[list[tuple[float, int]]] = [[] for _ in range(u)]
            for i in range(u):
                self.services._check_cancel(cancel_check)
                src = unique_tracks[i]
                row = obj_matrix[i]
                out_list: list[tuple[float, int]] = []
                for j in range(u):
                    if i == j:
                        continue
                    self.services._check_cancel(cancel_check)
                    score = self.services.calculate_transition_objective(
                        src, unique_tracks[j], bpm_tolerance, **kwargs
                    )
                    row[j] = score
                    out_list.append((score, j))
                out_list.sort(key=lambda item: item[0], reverse=True)
                ranked_out[i] = out_list

            best_ptr = [0] * u

            remaining = list(group)
            if result:
                current = result[-1]
                cur_idx: Optional[int] = id_to_idx.get(id(current))
            else:
                current = max(
                    remaining,
                    key=lambda candidate: sum(
                        obj_matrix[id_to_idx[id(candidate)]][j] * rem_count[j]
                        for j in range(u)
                        if j != id_to_idx[id(candidate)]
                    ),
                )
                result.append(current)
                _report_order(result, kwargs)
                self.services._remove_track(remaining, current)
                cur_idx = id_to_idx[id(current)]
                rem_count[cur_idx] -= 1

            self_obj_cache: dict[int, float] = {}

            while remaining:
                self.services._check_cancel(cancel_check)
                if cur_idx is None:
                    imm_by_idx = {}
                    for idx in range(u):
                        if rem_count[idx] > 0:
                            imm_by_idx[idx] = self.services.calculate_transition_objective(
                                current, unique_tracks[idx], bpm_tolerance, **kwargs
                            )
                else:
                    imm_row = obj_matrix[cur_idx]

                future_by_idx: dict[int, float] = {}
                for idx in range(u):
                    if rem_count[idx] <= 0:
                        continue
                    ptr = best_ptr[idx]
                    out_list = ranked_out[idx]
                    n_out = len(out_list)
                    while ptr < n_out and rem_count[out_list[ptr][1]] == 0:
                        ptr += 1
                    best_ptr[idx] = ptr
                    future_by_idx[idx] = out_list[ptr][0] if ptr < n_out else 0.0

                def _tie_break_score(candidate: Track) -> float:
                    c_idx = id_to_idx[id(candidate)]
                    if cur_idx is None:
                        immediate = imm_by_idx[c_idx]
                    elif c_idx == cur_idx:
                        if c_idx not in self_obj_cache:
                            self_obj_cache[c_idx] = self.services.calculate_transition_objective(
                                current, candidate, bpm_tolerance, **kwargs
                            )
                        immediate = self_obj_cache[c_idx]
                    else:
                        immediate = imm_row[c_idx]
                    return immediate + self.services.LOOKAHEAD_FUTURE_WEIGHT * future_by_idx[c_idx]

                next_track = max(remaining, key=_tie_break_score)
                result.append(next_track)
                _report_order(result, kwargs)
                self.services._remove_track(remaining, next_track)
                cur_idx = id_to_idx[id(next_track)]
                rem_count[cur_idx] -= 1
                current = next_track

        return result


    def _sort_warm_up(self, tracks: list[Track], bpm_tolerance: float, **kwargs) -> list[Track]:
        """BPM aufsteigend, Harmonik als Tiebreaker innerhalb gleicher BPM."""
        return self._sort_directional_bpm(tracks, bpm_tolerance, reverse=False, **kwargs)


    def _sort_cool_down(self, tracks: list[Track], bpm_tolerance: float, **kwargs) -> list[Track]:
        """BPM absteigend, Harmonik als Tiebreaker innerhalb gleicher BPM."""
        return self._sort_directional_bpm(tracks, bpm_tolerance, reverse=True, **kwargs)


    @_reports_final_order
    def _sort_energy_wave(self,
        tracks: list[Track], bpm_tolerance: float, **kwargs
    ) -> list[Track]:
        """Wellenfoermige Reise: abwechselnd hoehere und niedrigere Energie,
        vom Zentrum aus mit wachsendem Ausschlag.

        Die Reihenfolge der Seiten und der wachsende Ausschlag sind unveraendert.
        Neu ist nur die AUSWAHL innerhalb einer Seite: statt immer den
        zentrumsnaechsten Track zu nehmen, wird unter den naechsten
        ENERGY_WAVE_FENSTER Kandidaten der mit der kleinsten effektiven
        BPM-Differenz zum zuletzt gesetzten Track gewaehlt.

        Anlass: die Strategie nahm `bpm_tolerance` entgegen und benutzte sie nie.
        Gemessen an 80 Tracks mit 93-146 BPM waren dadurch 63 % der Nachbarpaare
        unmixbar (Median-BPM-Differenz 10,0) — zum Vergleich liegen Harmonic
        Flow, Warm-Up, Cool-Down und Consistent bei 2-5 %. Bei einem engen Pool
        (137-141 BPM) trat das Problem nicht auf; es trifft, wer die Strategie
        auf einen gemischten Bestand anwendet.

        Innerhalb des Seitenfensters entscheidet zuerst die lokale Uebergangsguete,
        danach BPM-Naehe und Energiesprung. Auch ohne planbare Kante bleiben alle
        Tracks erhalten; die spaetere Kettenplanung kennzeichnet diese UNGEPLANT.
        """
        cancel_check = kwargs.get("cancel_check")
        self.services._check_cancel(cancel_check)
        if not tracks:
            return []

        ordered_by_energy = sorted(tracks, key=lambda track: track.energy)
        count = len(ordered_by_energy)
        if count <= 2:
            return ordered_by_energy

        center_index = (count - 1) // 2
        result: list[Track] = [ordered_by_energy[center_index]]
        _report_order(result, kwargs)

        # Zentrumsnaechster Kandidat steht in beiden Listen vorne
        nach_unten = list(reversed(ordered_by_energy[:center_index]))
        nach_oben = ordered_by_energy[center_index + 1:]
        take_high = True

        while nach_unten or nach_oben:
            self.services._check_cancel(cancel_check)
            seite = nach_oben if take_high and nach_oben else (nach_unten or nach_oben)
            aktuell = result[-1]
            grenze = min(len(seite), max(1, self.services.ENERGY_WAVE_FENSTER))
            # Ueber den INDEX waehlen, nicht ueber den Wert: Track vergleicht
            # sich ueber `track_id`, also den normalisierten Dateipfad
            # (models.py, `__eq__`). Zwei Objekte mit demselben Pfad sind gleich,
            # unabhaengig von BPM und Energie. `list.remove(track)` entfernte
            # deshalb den erstbesten Treffer statt des gewaehlten — im Test mit
            # der Fixture `make_track`, die allen Tracks denselben Default-Pfad
            # gibt, verschwanden dadurch Tracks aus der Playlist.
            #
            # Tie-Break bewusst gegen den ZULETZT GESETZTEN Track, nicht gegen das
            # Zentrum: bei gleicher BPM-Naehe gewinnt der sanftere Energiesprung.
            index = min(
                range(grenze),
                key=lambda i: (
                    -self.services.calculate_transition_objective(aktuell, seite[i], bpm_tolerance, **kwargs),
                    effective_bpm_diff(aktuell.bpm, seite[i].bpm)[0],
                    abs(seite[i].energy - aktuell.energy),
                ),
            )
            result.append(seite.pop(index))
            _report_order(result, kwargs)
            take_high = not take_high

        return result


    @_reports_final_order
    def _sort_peak_time(self,
        tracks: list[Track], bpm_tolerance: float, **kwargs
    ) -> list[Track]:
        """Höhepunkt nach Energie und Spielzeit, mit anschließender harmonischer Glättung."""
        cancel_check = kwargs.get("cancel_check")
        self.services._check_cancel(cancel_check)
        if not tracks:
            return []

        peak_position = kwargs.get("peak_position", 70) / 100.0
        if len(tracks) <= 3:
            energy_by_track = self.services._prepare_track_metrics(tracks)
            from .playlist_search import strategy_fit

            def small_score(order) -> tuple:
                valid, transition_score = self.services._transition_path_score(
                    order, bpm_tolerance, kwargs
                )
                peak_curve = self.services._peak_time_curve(order, peak_position)
                curve_fit = -sum(
                    abs(energy_by_track[id(track)] - peak_curve[index])
                    for index, track in enumerate(order)
                )
                fit = strategy_fit(order, "Peak-Time", kwargs)
                return valid, fit.value, curve_fit, transition_score

            return self.services._small_pool_order(tracks, small_score, cancel_check)

        # Ohne Pläne liefert die Zeitlinie die vollen Laufzeiten. Die Suche bewertet
        # anschließend jede fertige Reihenfolge nochmals mit den echten Blenden.
        from .set_timeline import peak_distance
        metrics = self.services._prepare_track_metrics(tracks)
        by_energy = sorted(tracks, key=lambda t: metrics[id(t)])
        peak = by_energy.pop(max(range(len(by_energy)), key=lambda i: by_energy[i].energy))
        total = sum(t.duration for t in tracks)
        intro, outro = [], []
        left, right = 0., total

        def target(start):
            return peak_time_target(start, total, peak_position)

        def distance(start):
            return peak_distance(start, total, peak_position)

        # Die leiseren Titel auf beide Ränder verteilen. Jede Seite darf nur
        # so weit wachsen, wie der Beginn des Höhepunkts dem Ziel näher kommt.
        for track in by_energy:
            self.services._check_cancel(cancel_check)
            latest = right - peak.duration
            can_rise = distance(left + track.duration) <= distance(left)
            can_fall = distance(latest - track.duration) <= distance(latest)
            if not can_fall or (can_rise and target(left) <= target(right - track.duration)):
                intro.append(track)
                left += track.duration
            else:
                outro.append(track)
                right -= track.duration
        result = [*intro, peak, *reversed(outro)]
        _report_order(result, kwargs)
        # Die Glättung innerhalb der beiden Flanken verschiebt den Höhepunkt nicht.
        rise = self.services._apply_harmonic_smoothing(intro, bpm_tolerance, **kwargs)
        fall = self.services._apply_harmonic_smoothing(list(reversed(outro)), bpm_tolerance, **kwargs)
        return [*rise, peak, *fall]


    @_reports_final_order
    def _sort_genre_flow(self,
        tracks: list[Track], bpm_tolerance: float, **kwargs
    ) -> list[Track]:
        """Arrange tracks to create smooth genre transitions while maintaining energy."""
        cancel_check = kwargs.get("cancel_check")
        self.services._check_cancel(cancel_check)
        # Get genre parameters
        genre_mixing_enabled = kwargs.get("genre_mixing", True)
        genre_weight = kwargs.get("genre_weight", 0.3)  # 0.0-1.0

        if len(tracks) <= 2:
            # For 2 oder weniger Tracks wird die Richtung per Vergleich der
            # paarweisen Verträglichkeit eindeutig aufgelöst. ``_sort_harmonic_flow``
            # ist für kleine Pools zu passiv und würde bei [B, A] die Reihenfolge
            # nicht stabil in Richtung des erwarteten Contracts ändern.
            def small_score(order) -> tuple:
                harmonic_scores = [
                    self.services.calculate_transition_objective(a, b, bpm_tolerance, **kwargs)
                    for a, b in zip(order, order[1:])
                ]
                if not genre_mixing_enabled:
                    blended_scores = [
                        harmonic / 100.0 for harmonic in harmonic_scores
                    ]
                else:
                    blended_scores = [
                        (1.0 - genre_weight) * harmonic / 100.0
                        + genre_weight * self.services.get_genre_compatibility(
                            self.services._resolve_track_genre(a), self.services._resolve_track_genre(b)
                        )
                        for (a, b), harmonic in zip(
                            zip(order, order[1:]), harmonic_scores
                        )
                    ]
                return (
                    sum(score > 0 for score in harmonic_scores),
                    sum(blended_scores),
                    sum(harmonic_scores),
                )

            return self.services._small_pool_order(tracks, small_score, cancel_check)

        if not genre_mixing_enabled or genre_weight <= 0.0:
            return self.services._sort_harmonic_flow(tracks, bpm_tolerance, **kwargs)

        # Group tracks by genre (bevorzuge eine echte Klassifikation, sonst ID3)
        genre_groups = {}
        for track in tracks:
            self.services._check_cancel(cancel_check)
            genre = self.services._resolve_track_genre(track)
            if genre == "Unknown":
                genre = "Mixed"
            if genre not in genre_groups:
                genre_groups[genre] = []
            genre_groups[genre].append(track)

        # Audit-Fix 2026-07-17 (Runde 2): die frühere lokale Fallback-Tabelle
        # (base_genre_compatibility) war ein zweites, teils widersprüchliches
        # Duplikat der DJ-Brain-Matrix — entfernt. Einzige Quelle ist jetzt
        # get_genre_compatibility (dj_brain), skaliert mit genre_weight.

        # Create transitions between genres
        result = []
        processed_genres = set()

        # Start with the genre that has the most tracks
        current_genre = max(genre_groups.keys(), key=lambda g: len(genre_groups[g]))
        entry_track = None

        while len(processed_genres) < len(genre_groups):
            self.services._check_cancel(cancel_check)
            if current_genre in genre_groups and current_genre not in processed_genres:
                # Arrange tracks within current genre (pass kwargs for harmonic params)
                genre_tracks = self._sort_consistent(
                    genre_groups[current_genre], bpm_tolerance, start_track=entry_track,
                    **dict(kwargs, order_progress=None)
                )
                for track in genre_tracks:
                    result.append(track)
                    _report_order(result, kwargs)
                processed_genres.add(current_genre)

            # Find best next genre
            best_next_genre = None
            best_entry = None
            best_compatibility = 0

            for genre in genre_groups:
                self.services._check_cancel(cancel_check)
                if genre not in processed_genres:
                    # genre_weight blendet zwischen dem besten realen Uebergang
                    # in die Gruppe (0 = Genre ignorieren) und der DJ-Brain-Matrix
                    # (1 = Genre ist ausschlaggebend). Die fruehere affine Formel
                    # war fuer alle Gewichte < 1 streng monoton und konnte deshalb
                    # die Rangfolge niemals veraendern.
                    dj_compat = self.services.get_genre_compatibility(current_genre, genre)
                    current_track = result[-1]
                    transition_compat = 0
                    group_entry = None
                    for candidate in genre_groups[genre]:
                        self.services._check_cancel(cancel_check)
                        edge_score = self.services.calculate_transition_objective(
                            current_track, candidate, bpm_tolerance, **kwargs
                        )
                        if edge_score > transition_compat:
                            transition_compat = edge_score
                            group_entry = candidate
                    transition_compat /= 100.0
                    compatibility = (
                        (1.0 - genre_weight) * transition_compat
                        + genre_weight * dj_compat
                    )
                    if compatibility > best_compatibility:
                        best_compatibility = compatibility
                        best_next_genre = genre
                        best_entry = group_entry

            entry_track = best_entry
            if best_next_genre:
                current_genre = best_next_genre
            else:
                # Alphabetisch erster Restwert, unabhängig vom Hash-Seed.
                remaining_genres = set(genre_groups) - processed_genres
                if not remaining_genres:
                    break
                current_genre = min(remaining_genres)

        return result


    @_reports_final_order
    def _sort_consistent(self,
        tracks: list[Track], bpm_tolerance: float, *, start_track: Track | None = None, **kwargs
    ) -> list[Track]:
        """Keep transitions smooth by minimising BPM/Energy jumps while preferring harmonic compatibility."""
        cancel_check = kwargs.get("cancel_check")
        self.services._check_cancel(cancel_check)
        if not tracks:
            return []

        # Capture kwargs for nested function
        compat_kwargs = kwargs

        remaining = list(tracks)
        average_bpm = sum(getattr(track, "bpm", 0.0) for track in remaining) / len(
            remaining
        )
        average_energy = sum(getattr(track, "energy", 0) for track in remaining) / len(
            remaining
        )

        def _center_distance(track: Track) -> float:
            bpm_deviation = effective_bpm_diff(
                getattr(track, "bpm", average_bpm), average_bpm
            )[0]
            energy_deviation = (
                abs(getattr(track, "energy", average_energy) - average_energy) / 5.0
            )
            return bpm_deviation + energy_deviation

        current = start_track if start_track is not None else min(remaining, key=_center_distance)
        playlist = [current]
        _report_order(playlist, kwargs)
        self.services._remove_track(remaining, current)

        while remaining:
            self.services._check_cancel(cancel_check)

            def _transition_cost(candidate: Track) -> float:
                bpm_delta, _ = effective_bpm_diff(
                    getattr(current, "bpm", 0.0), getattr(candidate, "bpm", current.bpm)
                )
                energy_delta = (
                    abs(
                        getattr(candidate, "energy", current.energy)
                        - getattr(current, "energy", 0)
                    )
                    / 5.0
                )
                compatibility = self.services.calculate_transition_objective(
                    current, candidate, bpm_tolerance, **compat_kwargs
                )
                compatibility_penalty = (100 - compatibility) / 8.0
                if compatibility == 0:
                    compatibility_penalty += 10.0
                return bpm_delta + energy_delta + compatibility_penalty

            next_track = min(remaining, key=_transition_cost)
            playlist.append(next_track)
            _report_order(playlist, kwargs)
            self.services._remove_track(remaining, next_track)
            current = next_track

        return playlist


    @_reports_final_order
    def _sort_context_flow(self,
        tracks: list[Track], bpm_tolerance: float, **kwargs
    ) -> list[Track]:
        """
        Kontext-bewusster Greedy-Sort. Basis ist calculate_transition_objective
        (lokale Kandidatenwerte mit unveraenderten Gates); darauf DJ-Kontext-Modifikatoren,
        portiert aus der frueheren Intelligent-Scoring-Schicht:
          - Set-Phase mit Ziel-Energie (Warm-up 30 / Build 60 / Peak 85 / Cool-down 40)
          - Energie-Trend-Fortfuehrung (steigende Kurve nicht abwuergen)
          - Genre-Fatigue (nach 4 gleichen Genres Wechsel belohnen)
          - Repetition-Penalty (Beinahe-Klone nicht back-to-back)
          - Energie-Cliff-Penalty (Spruenge > 35 Punkte vermeiden)

        Strategien-Merge 2026-07-17: uebernimmt die energy_direction-Presets der
        frueheren "Emotional Journey"-Strategie — "Build Up"/"Cool Down"/"Maintain"
        formen die Zielenergie-Kurve, "Auto" = klassische Set-Dramaturgie.
        """
        cancel_check = kwargs.get("cancel_check")
        self.services._check_cancel(cancel_check)
        if not tracks:
            return []

        kwargs = _effective_energy_context(kwargs)
        raw_energy_dir = str(kwargs.get("energy_direction", "Auto"))
        energy_dir = {
            "auto": "Auto",
            "up": "Build Up",
            "down": "Cool Down",
            "maintain": "Maintain",
        }.get(raw_energy_dir, raw_energy_dir)
        peak_position = max(0.4, min(0.8, float(kwargs.get("peak_position", 70)) / 100.0))
        genre_mixing = bool(kwargs.get("genre_mixing", True))
        genre_weight = max(0.0, min(1.0, float(kwargs.get("genre_weight", 0.3))))
        pool_avg_energy = sum(t.energy for t in tracks) / len(tracks)
        configured_target = kwargs.get("target_energy")
        if configured_target is not None:
            configured_target = max(0.0, min(100.0, float(configured_target)))

        full_seconds = sum(t.duration for t in tracks)
        def _target_energy(position, total, *, elapsed=0.) -> float:
            by_time = energy_dir == "Auto" and configured_target is None and full_seconds > 0
            return self.services._context_target_energy(
                elapsed if by_time else position,
                full_seconds if by_time else total,
                by_time=by_time,
                energy_direction=energy_dir,
                peak_position=peak_position,
                pool_average=pool_avg_energy,
                configured_target=configured_target,
            )

        if len(tracks) <= 2:
            def small_score(order) -> tuple:
                total_score = 0.0
                valid_edges = 0
                for position, track in enumerate(order):
                    self.services._check_cancel(cancel_check)
                    target = _target_energy(position, len(order), elapsed=sum(t.duration for t in order[:position]))
                    total_score += 10.0 - min(30.0, abs(track.energy - target)) / 3.0
                    if position == 0:
                        continue
                    previous = order[position - 1]
                    base = self.services.calculate_transition_objective(
                        previous, track, bpm_tolerance, **kwargs
                    )
                    if base == 0:
                        continue
                    valid_edges += 1
                    total_score += float(base)
                    if genre_mixing and genre_weight > 0.0:
                        genre_compat = self.services.get_genre_compatibility(
                            self.services._resolve_track_genre(previous), self.services._resolve_track_genre(track)
                        )
                        total_score += genre_weight * (genre_compat - 0.5) * 20.0
                    if (
                        abs(track.bpm - previous.bpm) < 0.5
                        and track.camelotCode == previous.camelotCode
                        and abs(track.energy - previous.energy) < 5
                    ):
                        total_score -= 12.0
                    if abs(track.energy - previous.energy) > 35:
                        total_score -= 15.0
                return valid_edges, total_score

            return self.services._small_pool_order(tracks, small_score, cancel_check)

        use_bpm_index = (
            math.isfinite(float(bpm_tolerance))
            and float(bpm_tolerance) >= 0.0
            and all(math.isfinite(float(t.bpm)) for t in tracks)
        )
        sorted_bpms, sorted_orig = _build_bpm_index(tracks) if use_bpm_index else ([], [])
        active = [True] * len(tracks)
        total = len(tracks)
        # Start-Track passend zur Richtung: Build Up/Auto = ruhigster Track,
        # Cool Down = energiereichster, Maintain = naechster am Durchschnitt
        if configured_target is not None:
            start_idx = min(range(total), key=lambda idx: abs(tracks[idx].energy - configured_target))
        elif energy_dir == "Cool Down":
            start_idx = max(range(total), key=lambda idx: tracks[idx].energy)
        elif energy_dir == "Maintain":
            start_idx = min(range(total), key=lambda idx: abs(tracks[idx].energy - pool_avg_energy))
        else:
            start_idx = min(range(total), key=lambda idx: tracks[idx].energy)
        active[start_idx] = False
        remaining_count = total - 1
        final_playlist = [tracks[start_idx]]
        _report_order(final_playlist, kwargs)

        while remaining_count > 0:
            self.services._check_cancel(cancel_check)
            current = final_playlist[-1]
            target_energy = _target_energy(len(final_playlist), total, elapsed=sum(t.duration for t in final_playlist))

            # Energie-Trend aus den letzten 3 Tracks
            recent = [t.energy for t in final_playlist[-3:]]
            trend = recent[-1] - recent[0] if len(recent) >= 2 else 0.0

            # Genre-Streak am Playlist-Ende
            streak_genre = self.services._resolve_track_genre(current)
            streak = 0
            for t in reversed(final_playlist):
                self.services._check_cancel(cancel_check)
                if self.services._resolve_track_genre(t) == streak_genre:
                    streak += 1
                else:
                    break

            best_idx = None
            highest_score = -999999.0
            if use_bpm_index:
                cand_indices = _compatible_active_indices(
                    float(current.bpm), float(bpm_tolerance),
                    sorted_bpms, sorted_orig, active,
                )
            else:
                cand_indices = [idx for idx in range(total) if active[idx]]

            for cand_idx in cand_indices:
                self.services._check_cancel(cancel_check)
                candidate = tracks[cand_idx]
                # Lokale Uebergangsguete als Basis. genre_weight=0 deaktiviert nur
                # die zusaetzlichen Context-Boni, nicht den lokalen Genre-Teilwert.
                base = self.services.calculate_transition_objective(
                    current, candidate, bpm_tolerance, **kwargs
                )
                if base == 0:
                    continue  # BPM-Hard-Gate beibehalten

                score = float(base) + context_bonus(
                    current, candidate, target_energy, trend, streak,
                    genre_weight if genre_mixing else 0., self.services._resolve_track_genre,
                    self.services.get_genre_compatibility)
                if score > highest_score:
                    highest_score = score
                    best_idx = cand_idx

            if best_idx is None:
                best_idx = min(
                    (idx for idx in range(total) if active[idx]),
                    key=lambda idx: effective_bpm_diff(current.bpm, tracks[idx].bpm)[0],
                )
            active[best_idx] = False
            remaining_count -= 1
            final_playlist.append(tracks[best_idx])
            _report_order(final_playlist, kwargs)

        return final_playlist
