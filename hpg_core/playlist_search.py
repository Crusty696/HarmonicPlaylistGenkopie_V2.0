"""Regeln und Vergleich ganzer Playlists. Keine Renderer- oder GUI-Abhängigkeit."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from hashlib import blake2b
from heapq import nsmallest
from statistics import fmean

from .genres import resolve_track_genre
from .models import CAMELOT_MAP, camelot_relation_score, effective_bpm_diff, get_camelot_components
from .playlist_selection import direction_fits, track_artists
from .playlist_strategies import context_bonus, peak_time_target
from .dj_brain import get_genre_compatibility


def strategy_settings(pool, mode, settings):
    """Die Bezugsgrößen während eines Suchlaufs nicht mit der Titelauswahl ändern."""
    if mode == "Peak-Time":
        from .playlist import _prepare_track_metrics
        return dict(settings, peak_metrics=_prepare_track_metrics(pool))
    if mode == "Context Flow" and pool:
        return dict(settings, pool_average=fmean(t.energy for t in pool))
    return settings


def seed_order(tracks, mode, settings, history):
    """Startpriorität ohne Paarbewertung. Alle Titel bleiben in der Suche."""
    exported = history["last_exported"]
    average = fmean(t.energy for t in tracks)
    average_bpm = fmean(t.bpm for t in tracks)
    metrics = strategy_settings(tracks, mode, settings).get("peak_metrics")
    target = settings.get("target_energy")
    direction = settings.get("energy_direction")

    def priority(track):
        value = 0.
        if mode in ("Warm-Up", "Cool-Down"):
            value = track.bpm if mode == "Warm-Up" else -track.bpm
        elif mode == "Consistent":
            value = effective_bpm_diff(track.bpm, average_bpm)[0] + abs(track.energy - average) / 5.
        elif mode == "Energy Wave":
            value = abs(track.energy - average)
        elif mode == "Context Flow" and target is not None:
            value = abs(track.energy - target)
        elif mode == "Context Flow" and direction in ("Maintain", "maintain"):
            value = abs(track.energy - average)
        elif mode == "Peak-Time":
            value = metrics[id(track)]
        elif mode == "Context Flow":
            value = -track.energy if direction in ("Cool Down", "down") else track.energy
        return value, exported.get(track.track_id, 0)

    return sorted(tracks, key=priority)


def _genre_weight(settings):
    return settings.get("genre_weight", .3) if settings.get("genre_mixing", True) else 0.


def _context_target(elapsed, total, settings, average):
    from .playlist import _context_target_energy
    direction = settings.get("energy_direction", "Auto")
    return _context_target_energy(
        elapsed, total, by_time=True,
        energy_direction={"up": "Build Up", "down": "Cool Down", "maintain": "Maintain"}.get(direction, direction),
        peak_position=settings.get("peak_position", 70) / 100,
        pool_average=average, configured_target=settings.get("target_energy"))


def _context_cost(recent, target, weight):
    last = recent[-1]
    trend = last.energy - recent[-3].energy if len(recent) >= 3 else last.energy - recent[0].energy
    streak = 4 if len(recent) >= 4 and len({resolve_track_genre(t) for t in recent[-4:]}) == 1 else 0
    return lambda t: 29. - context_bonus(last, t, target, trend, streak, weight,
                                         resolve_track_genre, get_genre_compatibility)


def target_cost(path, pool, mode, settings, length, elapsed, typical_duration):
    """Billiger Positionswunsch. Die Endwertung benutzt die aktiven Übergangspläne."""
    first, last = pool[path[0]], pool[path[-1]]
    if mode == "Energy Wave":
        sign = 1 if len(path) % 2 else -1
        target = first.energy + sign * min(first.energy, 100 - first.energy) * len(path) / length
        return lambda t: abs(t.energy - target) + 50 * (sign * (t.energy - first.energy) <= 0)
    if mode == "Genre Flow" and settings.get("genre_mixing", True):
        genre = resolve_track_genre(last)
        return lambda t: 100 * _genre_weight(settings) * (1 - get_genre_compatibility(genre, resolve_track_genre(t)))
    if mode == "Consistent":
        return lambda t: abs(t.energy - last.energy) + 5 * effective_bpm_diff(t.bpm, last.bpm)[0]
    total = elapsed + (length - len(path)) * typical_duration
    if mode == "Peak-Time":
        metrics = settings.get("peak_metrics") or strategy_settings(pool, mode, settings)["peak_metrics"]
        target = peak_time_target(elapsed, total, settings.get("peak_position", 70) / 100)
        return lambda t: 100 * abs(metrics[id(t)] - target)
    if mode == "Context Flow":
        average = settings.get("pool_average")
        target = _context_target(elapsed, total, settings,
                                 fmean(t.energy for t in pool) if average is None else average)
        return _context_cost([pool[i] for i in path[-4:]], target, _genre_weight(settings))
    return lambda t: 0.


def key_code(track):
    code = getattr(track, "camelotCode", "")
    if isinstance(code, str) and get_camelot_components(code)[0]:
        return code
    return CAMELOT_MAP.get((getattr(track, "keyNote", ""), getattr(track, "keyMode", "")), "")


@lru_cache(maxsize=8192)
def _unsuitable(a, b, strictness, experimental):
    if not a or not b:
        return False
    score = camelot_relation_score(a, b, harmonic_strictness=strictness,
                                   allow_experimental=experimental)
    return score <= max(5, 15 - strictness)


def key_fault(before, a, b, context):
    return bool(b and before == a == b) or _unsuitable(
        a, b, context.get("harmonic_strictness", 7), context.get("allow_experimental", True))


def key_issue(before, a, b, context):
    """Nur dieselben zwei bzw. drei unveränderten Titel dürfen einen Altfehler behalten."""
    left, right = key_code(a), key_code(b)
    if not key_fault(key_code(before), left, right, context):
        return None
    if left == right:
        return id(before), id(a), id(b)
    return id(a), id(b)


def key_issues(tracks, context, before=None):
    issues = set()
    for a, b in zip(tracks, tracks[1:]):
        if issue := key_issue(before, a, b, context):
            issues.add(issue)
        before = a
    return issues


def key_stats(tracks, context):
    codes = [key_code(t) for t in tracks]
    faults = sum(key_fault(prev, a, b, context)
                 for prev, a, b in zip(["", *codes], codes, codes[1:]))
    return faults, codes.count("")


def artist_limit(artists, predecessor=frozenset()):
    """Jeder andere Titel schafft höchstens eine weitere Lücke für denselben Künstler."""
    counts = Counter(name for names in artists for name in names)
    limit, count = len(artists), 0
    for name, occurrences in counts.items():
        possible = 2 * (len(artists) - occurrences) + (name not in predecessor)
        if possible < limit:
            limit, count = possible, occurrences
    return limit, count


def minimum_run_faults(codes, length):
    """Selbst mit zwei gleichen Titeln je Lücke unvermeidliche Verstöße."""
    largest = max(Counter(c for c in codes if c).values(), default=0)
    others = len(codes) - largest
    return max(0, length - others - 2 * (others + 1))


@dataclass(frozen=True)
class StrategyFit:
    value: float  # 0..1
    met: bool
    reason: str


@dataclass(frozen=True)
class SearchWinner:
    merit: tuple
    path: tuple[int, ...]
    result: object
    observations: list
    scores: tuple[int, ...]
    fit: StrategyFit


def _wave_hit(center, energy, position):
    return energy > center if position % 2 else energy < center


def strategy_fit(tracks, mode, settings, plans=None, scores=None):
    """Bewertet die tatsächliche Reihenfolge einschließlich der aktiven Blenden."""
    if len(tracks) < 2:
        if mode == "Peak-Time" or (mode == "Context Flow" and settings.get("target_energy") is None
                                   and settings.get("energy_direction", "Auto") in ("Auto", "auto")):
            return StrategyFit(0., False, "Für einen Höhepunkt fehlen Vergleichstitel.")
        return StrategyFit(1., True, "Ein einzelner Titel hat keinen Übergang.")
    if mode in ("Warm-Up", "Cool-Down"):
        bad = sum(not direction_fits(a, b, mode) for a, b in zip(tracks, tracks[1:]))
        return StrategyFit(1 - bad / (len(tracks) - 1), not bad,
                           f"{bad} Tempowechsel gegen die Richtung.")
    if mode == "Genre Flow" and _genre_weight(settings):
        genres = [resolve_track_genre(t) for t in tracks]
        blocks = 1 + sum(a != b for a, b in zip(genres, genres[1:]))
        extra = blocks - len(set(genres))
        weight = _genre_weight(settings)
        blended = fmean((1 - weight) * (scores[i] / 100 if scores else .5)
                        + weight * get_genre_compatibility(a, b)
                        for i, (a, b) in enumerate(zip(genres, genres[1:])))
        return StrategyFit(blended, not extra,
                           f"{blocks} Blöcke für {len(set(genres))} Genres.")
    energy = [t.energy for t in tracks]
    if mode == "Energy Wave":
        # Start in der Mitte, abwechselnd höher/tiefer, Ausschläge wachsen im Mittel.
        swings = [abs(e - energy[0]) for e in energy[1:]]
        split = len(swings) // 2
        growing = not split or fmean(swings[split:]) > fmean(swings[:split])
        hits = sum(_wave_hit(energy[0], e, i) for i, e in enumerate(energy[1:], 1))
        return StrategyFit(.8 * hits / len(swings) + .2 * growing,
                           hits == len(swings) and growing,
                           f"{hits} von {len(swings)} Ausschlägen auf der richtigen Seite. "
                           + ("Die Welle wächst." if growing else "Die Welle wächst nicht."))
    direction = settings.get("energy_direction", "Auto")
    target = settings.get("target_energy")
    if mode in ("Peak-Time", "Context Flow"):
        from .set_timeline import compute_set_timeline, peak_distance
        peak = settings.get("peak_position", 70) / 100
        try:
            timeline = compute_set_timeline(tracks, peak_position_pct=peak, transition_plans=plans)
        except ValueError as error:
            return StrategyFit(0., False, f"Spielzeit nicht bestimmbar. {error}")
        total = timeline.total_duration_minutes * 60
        starts = [entry.start_time for entry in timeline.entries]
        if mode == "Peak-Time":
            from .playlist import _prepare_track_metrics
            metrics = settings.get("peak_metrics") or _prepare_track_metrics(tracks)
            curve = 1 - fmean(abs(metrics[id(t)] - peak_time_target(start, total, peak))
                              for t, start in zip(tracks, starts))
        else:
            average = settings.get("pool_average", fmean(energy))
            targets = [_context_target(start, total, settings, average) for start in starts]
            # Kontextboni aus dem Sortierer auf 0..1 normieren. Größte Spanne
            # von -31 (Sprung plus Genre) bis +29 (Trend plus Genrewechsel).
            curve = 1 - fmean(_context_cost(tracks[max(0, i-4):i], targets[i],
                                             _genre_weight(settings))(tracks[i])
                              for i in range(1, len(tracks))) / 60.
    if mode == "Context Flow" and (target is not None or direction in ("Maintain", "maintain")):
        target = average if target is None else target
        deviation = fmean(abs(e - target) for e in energy)
        return StrategyFit(curve, deviation <= 5,
                           f"Mittlere Abweichung vom Energieziel {target:g} beträgt {deviation:.1f} Punkte.")
    if mode == "Context Flow" and direction in ("Build Up", "Cool Down", "up", "down"):
        up = direction in ("Build Up", "up")
        steps = [(b - a) * (1 if up else -1) for a, b in zip(energy, energy[1:])]
        hits = sum(step >= 0 for step in steps)
        name = "Aufbau" if up else "Abbau"
        return StrategyFit(curve,
                           hits == len(steps) and sum(steps) > 0,
                           f"{name} von {energy[0]:g} auf {energy[-1]:g} mit {len(steps)-hits} Gegenbewegungen.")
    if mode in ("Peak-Time", "Context Flow"):
        target = peak
        actual = timeline.peak_position_minutes / timeline.total_duration_minutes
        distance = peak_distance(timeline.peak_position_minutes, timeline.total_duration_minutes, target)
        met = distance <= .05 + 1e-12 and max(energy) > min(energy)
        reason = (f"Höhepunkt bei {actual:.1%} der Spielzeit, Ziel {target:.0%} ±5 Prozentpunkte."
                  if max(energy) > min(energy) else "Alle Titel haben dieselbe Energie.")
        return StrategyFit(curve if max(energy) > min(energy) else 0.,
                           met, reason)
    if mode == "Consistent":
        jumps = [effective_bpm_diff(a.bpm, b.bpm)[0] + abs(a.energy-b.energy) / 5
                 for a, b in zip(tracks, tracks[1:])]
        return StrategyFit(1 / (1 + fmean(jumps)), max(jumps) <= 3,
                           f"Größter Sprung aus BPM und Energie beträgt {max(jumps):.1f} Punkte.")
    return StrategyFit(1., True, "Kein fester Energieverlauf vorgegeben.")


def list_quality(scores, fit):
    """65 % Mittelwert, 25 % schwächste Note, 10 % Verlauf (je 0..100)."""
    if not scores:
        return 100.
    return .65 * fmean(scores) + .25 * min(scores) + 10 * fit.value


@dataclass(frozen=True, slots=True)
class NetworkOption:
    """Nur der für die lokale Verkettung nötige Teil eines Mixpunkts."""
    t_out: float
    t_in: float
    overlap_sec: float
    bpm_relation: str
    score: float
    saved: bool


def network_options(candidates, first, second):
    """Vergiss nur lokal schwächere Punkte ohne Vorteil beim Ein- oder Ausstieg.

    Die Tonprüfung holt weiterhin die vollständige Rangliste einschließlich Reserven.
    """
    from .candidate_path import _incoming_end

    frontier = []
    for c in sorted(candidates, key=lambda c: (not dict(c.flags).get("gespeicherte_wahl"), -c.score)):
        end = _incoming_end(c, second, first.bpm)
        if any(other.t_out >= c.t_out and other.t_in <= c.t_in and earlier <= end
               for other, earlier in frontier):
            continue
        option = NetworkOption(c.t_out, c.t_in, c.overlap_sec, c.bpm_relation, c.score,
                               bool(dict(c.flags).get("gespeicherte_wahl")))
        frontier.append((option, end))
    return tuple(option for option, _ in frontier)


NETWORK_TRACKS_PER_POSITION = 10


def network_focus(pool, sources, worlds, length):
    """Dichte Tempogruppen zuerst verbinden. Weitere Titel kommen in jeder Runde dran."""
    size = NETWORK_TRACKS_PER_POSITION * length
    if len(sources) <= size:
        return set(sources)
    # Ein BPM breites Fenster um jeden Titel statt fester Rundungsgrenzen.
    # Die exakte Tempoprüfung des einzelnen Paares bleibt davon unabhängig.
    tempos = {}
    for i in sources:
        tempos.setdefault(worlds[i], []).append(pool[i].bpm)
    for values in tempos.values():
        values.sort()

    def priority(i):
        values, bpm = tempos[worlds[i]], pool[i].bpm
        neighbours = bisect_right(values, bpm + .5) - bisect_left(values, bpm - .5)
        # Gleichstände reproduzierbar streuen, unabhängig von der Reihenfolge
        # im Bestand und von gemeinsamen Ordner- oder Dateinamenpräfixen.
        identity = pool[i].track_id
        spread = blake2b(identity.encode("utf-8", "surrogatepass"), digest_size=8).digest()
        return -neighbours, spread, identity

    return set(nsmallest(size, sources, key=priority))


def beam_orders(graph, pool, seeds, length, codes, known, max_known, mode, settings,
                typical_duration, blocked, uses, cancel, width=None, diverse=True):
    """Strahlsuche auf lokal bewerteten Paaren, ohne Rendern oder erneutes Ranking."""
    from .candidate_path import _candidate_link_consistent

    if width is None:
        width = 192 if length <= 30 else 96
    settings = strategy_settings(pool, mode, settings)

    artists = [track_artists(t) for t in pool]

    def expand(states, depth):
        # Alle noch erreichbaren Einstiege bleiben für den nächsten Ausstieg verfügbar.
        for path, old, repeats, total, minimum, elapsed, penalty, misses, incoming in states:
            cancel()
            a = path[-1]
            repeat = depth > 1 and uses(path[-2], a) > 0
            wish = target_cost(path, pool, mode, settings, length, elapsed, typical_duration)
            for b, options in graph[a].items():
                if (b in path or (a, b) in blocked or old + known[b] > max_known
                        or not artists[a].isdisjoint(artists[b])
                        or (depth > 1 and codes[b] and codes[path[-2]] == codes[a] == codes[b])):
                    continue
                possible = options if not incoming else tuple(
                    edge for edge in options if any(_candidate_link_consistent(
                        previous, edge, pool[a], pool[path[-2]].bpm) for previous in incoming))
                if not possible:
                    continue
                count = uses(a, b)
                cost = (repeats[0] + bool(count), repeats[1] + bool(count and repeat), repeats[2] + count)
                score = round(possible[0].score * 100)
                low, points = min(minimum, score), total + score
                deviation = penalty + min(100., wish(pool[b]))
                # Eine falsche Wellenseite lässt sich im späteren Verlauf nicht mehr heilen.
                faults = misses + (mode == "Energy Wave" and not _wave_hit(
                    pool[path[0]].energy, pool[b].energy, depth))
                priority = cost, faults, -.65 * points / depth - .25 * low + .10 * deviation / depth
                yield priority, ((*path, b), old + known[b], cost, points, low,
                                 elapsed + pool[b].duration, deviation, faults, possible)

    def keep_starts(expanded, starts):
        for priority, state in expanded:
            first = state[0][0]
            if first not in starts or priority < starts[first][0]:
                starts[first] = priority, state
            yield priority, state

    # Die erste Ebene kann das ganze Netz umfassen. Nur die besten Pfade
    # behalten und vollständige Listen bis zur Tonreserve sofort weiterreichen.
    states = [((i,), int(known[i]), (0, 0, 0), 0, 100, pool[i].duration, 0., 0, ()) for i in seeds]
    for depth in range(1, length):
        expanded = expand(states, depth)
        if depth == length - 1:
            for _, state in expanded:
                yield state[0]
            return
        # Mehrere unterschiedliche Endtitel erhalten, damit ein einzelnes
        # abgelehntes Paar nicht alle vielversprechenden Pfade entwertet.
        states = []
        endings = Counter()
        starts = {}
        if diverse and width > 1:
            expanded = keep_starts(expanded, starts)
        for _, state in nsmallest(width * 8, expanded, key=lambda item: item[0]):
            end = state[0][-1]
            if endings[end] < 4:
                states.append(state)
                endings[end] += 1
                if len(states) == width:
                    break
        if starts:
            # Zusätzlich zum Qualitätsstrahl je Start die beste Fortsetzung.
            # Jede Tempogruppe erhält ihren ersten Platz vor dem zweiten.
            for state in states:
                starts.pop(state[0][0], None)
            counts = Counter()
            alternatives = []
            for priority, state in sorted(starts.values(), key=lambda item: item[0]):
                bpm = round(pool[state[0][0]].bpm)
                alternatives.append((counts[bpm], state))
                counts[bpm] += 1
            states.extend(state for _, state in nsmallest(width, alternatives, key=lambda item: item[0]))
        if not states:
            return


def replacements(path, scores, pool, codes, context, mode, tolerance, known, max_known, cancel,
                 *, artists=None, predecessor=frozenset()):
    """Ändert zuerst die schwächsten Übergänge. Alle Positionen und Titel bleiben erreichbar."""
    if artists is None:
        artists = [track_artists(t) for t in pool]
    used = set(path)
    old = sum(known[i] for i in path)
    positions = sorted(range(len(path)), key=lambda i: min(scores[max(0, i-1):i+1], default=100))
    # Die erste passende Alternative jeder Position vor der zweiten derselben Position.
    def alternatives(pos):
        for i in range(len(pool)):
            cancel()
            if i in used or old - known[path[pos]] + known[i] > max_known:
                continue
            left = artists[path[pos-1]] if pos else predecessor
            if not artists[i].isdisjoint(left) or (
                    pos+1 < len(path) and not artists[i].isdisjoint(artists[path[pos+1]])):
                continue
            trial = (*path[:pos], i, *path[pos+1:])
            neighbors = trial[max(0, pos-1):pos+2]
            if any(not direction_fits(pool[a], pool[b], mode)
                   or effective_bpm_diff(pool[a].bpm, pool[b].bpm)[0] > tolerance
                   for a, b in zip(neighbors, neighbors[1:])):
                continue
            if any(key_fault(codes[trial[j-2]] if j >= 2 else "", codes[trial[j-1]],
                             codes[trial[j]], context)
                   for j in range(max(1, pos), min(len(path), pos+3))):
                continue
            yield trial
    streams = [alternatives(i) for i in positions]
    while streams:
        active = []
        for stream in streams:
            trial = next(stream, None)
            if trial is not None:
                active.append(stream)
                yield trial
        streams = active
