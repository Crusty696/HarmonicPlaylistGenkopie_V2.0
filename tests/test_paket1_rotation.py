"""Rotation behält die gespeicherte Wahl und die bessere Kette (Befund S22)."""
import itertools
import random
from contextlib import nullcontext
from copy import deepcopy

import pytest

from hpg_core import candidate_choices, pair_candidates
from hpg_core import verified_playlist as verified
from hpg_core.playlist import resolve_run_scoring_context
from hpg_core.playlist_selection import transition_history_key
from tests.fixtures.track_factories import make_track
from tests.test_playlist_generation_result import _candidate, _track


def _pool(monkeypatch, table):
    """Echte Suche und echter Ergebnisbau, nur die Paarkandidaten sind vorgegeben."""
    tracks = {name: _track(name) for name in sorted(set("".join(table)))}

    def rank(first, second, *, wahl=None, **kwargs):
        rows = [_candidate(t_out, t_in, score=score, saved=bool(wahl) and (
            wahl["t_out"], wahl["t_in"]) == (t_out, t_in))
            for t_out, t_in, score in table.get(first.fileName + second.fileName, ())]
        return sorted(rows, key=lambda c: (not c.flags["gespeicherte_wahl"], -c.score))

    monkeypatch.setattr(pair_candidates, "rank_pair_candidates", rank)
    monkeypatch.setattr(verified, "calculate_compatibility", lambda *a, **k: 80)
    monkeypatch.setattr(verified, "_latest_usable_exit", lambda *a: 1000.)
    return tracks


def _choices(tracks, **wanted):
    return {candidate_choices.schluessel(tracks[edge[0]].filePath, tracks[edge[1]].filePath):
            {"t_out": t_out, "t_in": t_in, "blend_bars": 16}
            for edge, (t_out, t_in) in wanted.items()}


def _generate(tracks, order, choices=None, *, uses=None, last=False, **options):
    preferred = [tracks[name] for name in order]
    options.setdefault("render_audio", False)
    if uses:
        options["transition_history"] = {
            transition_history_key(tracks[edge[0]], tracks[edge[1]]): count
            for edge, count in uses.items()}
    if last:
        options["last_order"] = tuple(transition_history_key(t, t)[0] for t in preferred)
    return verified.generate_verified_set(
        list(tracks.values()), len(order), 2., resolve_run_scoring_context("Harmonic Flow", {}),
        choices or {}, None, preferred=preferred, **options)


def _points(result):
    return ("".join(t.fileName for t in result.tracks),
            [(r.plan.mix_out_a, r.plan.mix_in_b) for r in result.recommendations])


# Drei Wege zum Ergebnis: Kosten 0, beste Kette mit Wiederholung, gleiche letzte Reihenfolge.
WAYS = [
    pytest.param({}, id="ohne_historie"),
    pytest.param({"uses": {"ab": 1}}, id="wiederholung"),
    pytest.param({"uses": {"ab": 1}, "last": True}, id="gleiche_reihenfolge"),
]


@pytest.mark.parametrize("last", [False, True])
def test_every_saved_choice_survives_real_scoring(last):
    # Zwei verschiedene Songs, damit die Suche den gespeicherten Übergang prüft.
    first, second = (make_track(filePath=f"{n}.wav", fileName=n, title=n) for n in "ab")
    context = resolve_run_scoring_context("Harmonic Flow", {})
    history = {transition_history_key(first, second): 1}
    options = {"transition_history": history} if last else {}
    if last:
        options["last_order"] = tuple(transition_history_key(t, t)[0] for t in (first, second))
    # Die Gegenrichtung bleibt gesperrt, damit nur A→B möglich ist.
    first.mix_in_candidates = []
    entry = second.mix_in_candidates[0]
    for later in (30., 60.):
        second.mix_in_candidates.append(deepcopy(entry))
        second.mix_in_candidates[-1].t += later
    ranked = pair_candidates.rank_pair_candidates(first, second, bpm_tolerance=2., wahl={})
    wanted = [c for c in ranked if round(c.score * 100) >= verified.MIN_PASSEND_PERCENT]
    assert len({c.t_in for c in wanted}) > 1

    lost = []
    for c in wanted:
        choice = {candidate_choices.schluessel("a.wav", "b.wav"):
                  {"t_out": c.t_out, "t_in": c.t_in, "blend_bars": c.blend_bars}}
        result = verified.generate_verified_set(
            [first, second], 2, 2., context, choice, None, render_audio=False,
            preferred=[first, second], **options)
        if result.path_stats.saved_honored != 1:
            lost.append((c.t_out, c.t_in, c.blend_bars))
    assert not lost, f"{len(lost)} von {len(wanted)} gespeicherten Wahlen verdrängt: {lost[:3]}"


@pytest.mark.parametrize("way", WAYS)
def test_saved_later_entry_beats_better_early_entry(monkeypatch, way):
    tracks = _pool(monkeypatch, {"ab": [(200., 30., .97), (200., 60., .7), (200., 90., .84)]})
    result = _generate(tracks, "ab", _choices(tracks, ab=(200., 60.)), **way)
    assert _points(result) == ("ab", [(200., 60.)])
    assert result.path_stats.saved_honored == 1


@pytest.mark.parametrize("uses, last", [({"ab": 1}, True), ({"ab": 1}, False)])
@pytest.mark.parametrize("scores, entry", [
    ((.97, .9, .84), 30.), ((.84, .97, .9), 60.), ((.84, .9, .97), 90.)])
def test_better_chain_wins_at_equal_rotation_cost(monkeypatch, uses, last, scores, entry):
    tracks = _pool(monkeypatch, {"ab": [
        (200., t_in, score) for t_in, score in zip((30., 60., 90.), scores)]})
    result = _generate(tracks, "ab", uses=uses, last=last)
    assert _points(result) == ("ab", [(200., entry)])


@pytest.mark.parametrize("way", WAYS)
def test_saved_choice_may_move_its_neighbours(monkeypatch, way):
    # Die Wahl B→C steigt bei 100 aus. Die Einstiege 40 und 50 blenden dafür zu
    # lange, nur 45 passt. Nach dem Einstieg bei 150 kann C erst bei 250 aussteigen.
    earliest_exit = {40.: 110., 50.: 105.}
    tracks = _pool(monkeypatch, {
        "ab": [(200., 50., .9), (200., 40., .8), (200., 45., .6)],
        "bc": [(120., 30., .9), (100., 150., .7)],
        "cd": [(100., 30., .9), (250., 30., .8)],
    })
    monkeypatch.setattr(verified, "_candidate_link_consistent",
                        lambda p, c, *a: c.t_out >= earliest_exit.get(p.t_in, p.t_in + 55.))
    result = _generate(tracks, "abcd", _choices(tracks, bc=(100., 150.)), **way)
    assert _points(result) == ("abcd", [(200., 45.), (100., 150.), (250., 30.)])
    assert result.path_stats.saved_honored == 1


@pytest.mark.parametrize("way", WAYS)
def test_unusable_saved_choice_keeps_found_chain(monkeypatch, way):
    # Nach dem späten Einstieg in B gibt es keinen Ausstieg mehr nach C.
    tracks = _pool(monkeypatch, {
        "ab": [(200., 30., .9), (200., 180., .9)], "bc": [(150., 30., .9)]})
    result = _generate(tracks, "abc", _choices(tracks, ab=(200., 180.)), **way)
    assert _points(result) == ("abc", [(200., 30.), (150., 30.)])


def test_saved_choice_below_quality_limit_stays_out(monkeypatch):
    tracks = _pool(monkeypatch, {"ab": [(200., 30., .9), (200., 60., .4)]})
    result = _generate(tracks, "ab", _choices(tracks, ab=(200., 60.)))
    assert _points(result) == ("ab", [(200., 30.)])


def test_fewer_repeats_still_win_over_saved_choice(monkeypatch):
    tracks = _pool(monkeypatch, {"ab": [(200., 30., .9), (200., 60., .9)], "ba": [(200., 30., .6)]})
    result = _generate(tracks, "ab", _choices(tracks, ab=(200., 60.)), uses={"ab": 1})
    assert _points(result) == ("ba", [(200., 30.)])


def test_saved_choice_respects_fixed_incoming_transition(monkeypatch):
    tracks = _pool(monkeypatch, {"ab": [(200., 30., .9), (100., 60., .9)]})
    incoming = pair_candidates.CandidateSnapshot.from_pair_candidate(_candidate(200., 90.), original_ordinal=0)
    result = _generate(tracks, "ab", _choices(tracks, ab=(100., 60.)), start_track=tracks["a"],
                       incoming_candidate=incoming, incoming_bpm=140.)
    assert _points(result) == ("ab", [(200., 30.)])


@pytest.mark.parametrize("accepted, entry", [(True, 60.), (False, 30.)])
def test_saved_choice_needs_audio_check(monkeypatch, accepted, entry):
    tracks = _pool(monkeypatch, {"ab": [(200., 30., .9), (200., 60., .9), (200., 90., .9)]})
    probed = []

    def audible(render, clip, plan, first, second):
        probed.append(plan.mix_in_b)
        return accepted or plan.mix_in_b != 60.

    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_renders_audibly", audible)
    result = _generate(tracks, "ab", _choices(tracks, ab=(200., 60.)), render_audio=True)
    assert _points(result) == ("ab", [(200., entry)])
    assert probed == [30., 60.]


def _slow_render(monkeypatch, seconds):
    """Simulierte Uhr. Wie der echte Renderer: alle 0,1 s Abbruch prüfen, nach 60 s aufgeben."""
    clock, cancel = [0.], []
    monkeypatch.setattr(verified, "time", type("Clock", (), {"monotonic": staticmethod(lambda: clock[0])}))

    def session(enabled, cancel_check):
        cancel.append(cancel_check)
        return nullcontext()

    def audible(render, clip, plan, first, second):
        for step in range(1, round(seconds(first.fileName, plan.mix_in_b) * 10) + 1):
            clock[0] += .1
            verified._check_cancel(cancel[0])
            if step >= 600:
                raise TimeoutError("Zeitlimit beim Rendern des Übergangs erreicht")
        return True

    monkeypatch.setattr(verified, "_render_session", session)
    monkeypatch.setattr(verified, "_renders_audibly", audible)
    return clock


@pytest.mark.parametrize("problem", ["render", "gesamtzeit", "absturz"])
def test_checking_saved_choice_never_loses_found_chain(monkeypatch, problem):
    tracks = _pool(monkeypatch, {"ab": [(200., 30., .9), (200., 60., .9)]})

    def seconds(first, entry):
        if entry == 60. and problem == "absturz":
            raise RuntimeError("Renderprozess abgestürzt")
        return 1000. if entry == 60. else 50. if problem == "gesamtzeit" else 1.

    clock = _slow_render(monkeypatch, seconds)
    if problem == "gesamtzeit":
        monkeypatch.setattr(verified, "search_time_limit", lambda length: 60.)
    result = _generate(tracks, "ab", _choices(tracks, ab=(200., 60.)), render_audio=True)
    assert _points(result) == ("ab", [(200., 30.)])
    assert clock[0] <= 61.5


def test_search_deadline_keeps_chain_and_choices_already_checked(monkeypatch):
    # Elf Titel, zehn Übergänge je 5 s. Beim Einsetzen hängt die neunte Wahl.
    names = "abcdefghijk"
    table = {p + q: [(200., 30., .9), (200., 60., .9)] for p, q in zip(names, names[1:])}
    tracks = _pool(monkeypatch, table)
    clock = _slow_render(monkeypatch, lambda first, entry: 1000. if (first, entry) == ("i", 60.) else 5.)
    result = _generate(tracks, names, _choices(tracks, **{pair: (200., 60.) for pair in table}),
                       render_audio=True)
    assert _points(result)[0] == names
    assert result.path_stats.saved_honored == 8
    assert clock[0] <= verified.search_time_limit(len(names))


def test_cancel_while_checking_saved_choice(monkeypatch):
    tracks = _pool(monkeypatch, {"ab": [(200., 30., .9), (200., 60., .9)]})

    def audible(render, clip, plan, first, second):
        if plan.mix_in_b == 60.:
            raise InterruptedError("abgebrochen")
        return True

    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_renders_audibly", audible)
    with pytest.raises(InterruptedError):
        _generate(tracks, "ab", _choices(tracks, ab=(200., 60.)), render_audio=True)


@pytest.mark.parametrize("saved", [False, True])
def test_saved_late_entry_does_not_blow_up_search(monkeypatch, saved):
    # X ist nur aus B bei frühem Einstieg erreichbar. Würde die Suche mit dem
    # späten Einstieg beginnen, liefe sie in einen dichten, aussichtslosen Ast.
    names = "abxcdefghijklmn"
    table = {p + q: [(200., 30., .9)] for p in names for q in names if p != q and q not in "bx"}
    table["ab"] = [(200., 30., .9), (200., 180., .9)]
    table["bx"] = [(150., 30., .9)]
    for q in "cdefghijklmn":
        table["b" + q] = [(290., 30., .9)]
    tracks = _pool(monkeypatch, table)
    monkeypatch.setattr(verified, "MAX_SEARCH_STATES", len(names))
    result = _generate(tracks, names, _choices(tracks, ab=(200., 180.)) if saved else None)
    assert _points(result)[0] == names


@pytest.mark.parametrize("last", [False, True])
@pytest.mark.parametrize("saved", [False, True])
def test_better_last_transition_survives_saved_choice_before(monkeypatch, last, saved):
    tracks = _pool(monkeypatch, {"ab": [(200., 30., .9), (200., 60., .9)],
                                 "bc": [(150., 30., .6), (150., 60., .97)]})
    result = _generate(tracks, "abc", _choices(tracks, ab=(200., 60.)) if saved else None,
                       uses={"ab": 1, "bc": 1}, last=last)
    assert _points(result) == ("abc", [(200., 60. if saved else 30.), (150., 60.)])


@pytest.mark.parametrize("last", [False, True])
def test_better_first_transition_wins_at_equal_rotation_cost(monkeypatch, last):
    tracks = _pool(monkeypatch, {"ab": [(200., 30., .6), (200., 60., .97)], "bc": [(150., 30., .9)]})
    result = _generate(tracks, "abc", uses={"ab": 1, "bc": 1}, last=last)
    assert _points(result) == ("abc", [(200., 60.), (150., 30.)])


@pytest.mark.parametrize("way", WAYS)
def test_saved_choice_may_move_a_whole_run_of_transitions(monkeypatch, way):
    # Der späte Einstieg in B verlangt einen späteren Ausstieg, dieser denselben in C.
    tracks = _pool(monkeypatch, {
        "ab": [(200., 30., .9), (200., 120., .9)],
        "bc": [(100., 30., .9), (200., 120., .9)],
        "cd": [(100., 30., .9), (200., 30., .9)]})
    result = _generate(tracks, "abcd", _choices(tracks, ab=(200., 120.)), **way)
    assert _points(result) == ("abcd", [(200., 120.), (200., 120.), (200., 30.)])


def test_saved_choice_allows_better_unrelated_transitions(monkeypatch):
    # Auch ohne Wiederholung gewinnt neben der festen Wahl die bessere Note.
    tracks = _pool(monkeypatch, {"ab": [(200., 30., .9), (200., 60., .7)],
                                 "bc": [(150., 30., .8), (150., 60., .97)]})
    result = _generate(tracks, "abc", _choices(tracks, ab=(200., 60.)))
    assert _points(result) == ("abc", [(200., 60.), (150., 60.)])


@pytest.mark.parametrize("way", WAYS)
def test_fixed_order_matches_full_enumeration(monkeypatch, way):
    """Echte Fensterregel: Wahlen und Qualität gegen alle möglichen Ketten."""
    rnd = random.Random(7)
    names, pairs = "abcd", ("ab", "bc", "cd")
    compared = 0
    for _ in range(80):
        table = {pair: [(*point, rnd.choice((.6, .7, .8, .9))) for point in sorted(
            {(float(rnd.randrange(80, 280, 20)), float(rnd.randrange(0, 200, 20))) for _ in range(5)})]
            for pair in pairs}
        wanted = {pair: rnd.choice(table[pair])[:2] for pair in rnd.sample(pairs, 2)}
        with monkeypatch.context() as patch:
            tracks = _pool(patch, table)
            snapshots = [[pair_candidates.CandidateSnapshot.from_pair_candidate(
                _candidate(t_out, t_in, score=score, saved=(t_out, t_in) == wanted.get(pair)),
                original_ordinal=0) for t_out, t_in, score in table[pair]] for pair in pairs]
            merits = [(sum(map(verified._is_saved_choice, chain)), round(sum(c.score for c in chain), 6))
                      for chain in itertools.product(*snapshots)
                      if all(verified._candidate_link_consistent(before, after, tracks[names[i + 1]], 140.)
                             for i, (before, after) in enumerate(zip(chain, chain[1:])))]
            if not merits:
                continue
            compared += 1
            result = _generate(tracks, names, _choices(tracks, **wanted), **way)
            assert _points(result)[0] == names
            merit = result.path_stats.saved_honored, round(
                sum(boundary.selected.score for boundary in result.boundaries), 6)
            if way:
                assert merit == max(merits), (table, wanted)
            else:
                assert merit[0] == max(merits)[0], (table, wanted)
    assert compared > 40


def test_audio_rejections_do_not_lock_out_a_saved_choice(monkeypatch):
    """Zwei abgelehnte Nachbarübergänge sperrten den dritten, der die Wahl trägt."""
    tracks = _pool(monkeypatch, {
        "ab": [(200., 30., .9), (200., 120., .94)],
        "bc": [(110., 30., .9), (210., 40., .99), (215., 50., .98), (220., 60., .95)]})
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext())
    monkeypatch.setattr(verified, "_renders_audibly",
                        lambda render, clip, plan, *a: plan.mix_in_b not in (40., 50.))
    result = _generate(tracks, "abc", _choices(tracks, ab=(200., 120.)), render_audio=True)
    assert _points(result) == ("abc", [(200., 120.), (220., 60.)])
    assert result.path_stats.saved_honored == 1
