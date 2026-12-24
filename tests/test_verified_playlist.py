from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from hpg_core import transition_renderer as renderer, verified_playlist as verified
from hpg_core.models import Track
from hpg_core.playlist import resolve_run_scoring_context


@pytest.fixture(autouse=True)
def _plain_test_results(monkeypatch):
    # Die nachgebauten Ergebnisse dieser Datei haben keine Auswahlliste.
    real = verified.offer_candidates
    monkeypatch.setattr(verified, "offer_candidates", lambda result, ranked: (
        real(result, ranked) if hasattr(result, "boundaries") else result))


@pytest.mark.parametrize("edges,known,expected", [
    ({"ab", "bc", "cd", "da"}, {"ab", "bc", "cd"}, "cdab"),
    ({"ab", "bc", "cd", "da"}, {"ab", "bc"}, "bcda"),
    ({"ab", "bc", "cd", "de", "ef", "bd", "dc", "cf", "fe"},
     {"ab", "bc", "dc", "fe"}, "abcdef"),
])
def test_transition_rotation_prefers_new_pairs_then_separates_repeats(
        monkeypatch, edges, known, expected):
    tracks = [Track(f"{name}.wav", name, bpm=126.0) for name in sorted(set("".join(edges)))]
    from hpg_core.playlist_selection import transition_history_key
    history = {transition_history_key(a, b): 1 for a in tracks for b in tracks
               if a.fileName + b.fileName in known}

    def rank(items, *args, **kwargs):
        edge = "".join(item.track.fileName for item in items)
        candidates = (SimpleNamespace(key=edge),) if edge in edges else ()
        return (candidates,), ({},), 0

    def build(**kwargs):
        ordered = [item.track for item in kwargs["occurrences"]]
        return SimpleNamespace(
            tracks=ordered, recommendations=[
                SimpleNamespace(plan=True, compatibility_score=80) for _ in ordered[1:]
            ], path_stats=SimpleNamespace(planned=len(ordered) - 1),
        )

    monkeypatch.setattr(verified, "_rank_fixed_boundaries", rank)
    monkeypatch.setattr(verified, "_build_generation_result", build)
    monkeypatch.setattr(verified, "_candidate_link_consistent", lambda *args: True)
    result = verified.generate_verified_set(
        tracks, len(tracks), 2., {}, {}, None, render_audio=False,
        preferred=tracks, transition_history=history,
    )

    assert "".join(track.fileName for track in result.tracks) == expected
    if expected == "cdab":
        old_order = tuple(transition_history_key(t, t)[0] for t in tracks)
        fully_used = {transition_history_key(a, b): 1 if a.fileName + b.fileName != "da" else 4
                      for a in tracks for b in tracks if a.fileName + b.fileName in edges}
        alternate = verified.generate_verified_set(
            tracks, len(tracks), 2., {}, {}, None, render_audio=False, preferred=tracks,
            transition_history=fully_used, last_order=old_order,
        )
        assert "".join(track.fileName for track in alternate.tracks) != "abcd"

        monkeypatch.setattr(verified, "MAX_SEARCH_STATES", 3)
        # Endet die Suche vorher, gilt die gefundene Kette statt eines Fehlers.
        found = verified.generate_verified_set(
            tracks, len(tracks), 2., {}, {}, None, render_audio=False,
            preferred=tracks, transition_history=history,
        )
        assert "".join(track.fileName for track in found.tracks) == "abcd"


def test_two_playlists_of_100_tracks_use_distinct_pairs(monkeypatch, tmp_path):
    from hpg_core.playlist_selection import (
        load_transition_history, record_generated_transitions, transition_history_key,
    )

    tracks = [Track(f"C:/tracks/{i}.wav", str(i), bpm=126.0, detected_genre="Psytrance")
              for i in range(100)]
    def rank(items, *args, **kwargs):
        return ((SimpleNamespace(key=tuple(item.track.track_id for item in items)),),), ({},), 0

    def build(**kwargs):
        ordered = [item.track for item in kwargs["occurrences"]]
        return SimpleNamespace(
            tracks=ordered, recommendations=[
                SimpleNamespace(plan=True, compatibility_score=80) for _ in ordered[1:]
            ], path_stats=SimpleNamespace(planned=len(ordered) - 1),
        )

    monkeypatch.setattr(verified, "_rank_fixed_boundaries", rank)
    monkeypatch.setattr(verified, "_build_generation_result", build)
    monkeypatch.setattr(verified, "_candidate_link_consistent", lambda *args: True)
    monkeypatch.setattr(verified, "calculate_compatibility", lambda *_args, **_kwargs: 80)
    path = tmp_path / "transition-history.json"

    def generate():
        return verified.generate_verified_set(
            tracks, 100, 2., {}, {}, None, render_audio=False, preferred=tracks,
            transition_history=load_transition_history(path),
        )

    first = generate()
    record_generated_transitions(path, first)
    first_pairs = load_transition_history(path)
    assert len(first_pairs) == 99

    second = generate()
    assert {t.track_id for t in second.tracks} == {t.track_id for t in first.tracks}
    assert all(transition_history_key(a, b) not in first_pairs
               for a, b in zip(second.tracks, second.tracks[1:]))
    record_generated_transitions(path, second)
    assert len(load_transition_history(path)) == 198


def test_disconnected_search_reports_one_track_instead_of_zero(tmp_path):
    tracks = [Track(str(tmp_path / name), name, bpm=126) for name in ("a", "b")]
    context = resolve_run_scoring_context("Harmonic Flow", {})

    with pytest.raises(ValueError, match=r"Längste Kette: 1\."):
        verified.generate_verified_set(tracks, 2, 2, context, {}, None, render_audio=False)


def test_verified_search_replaces_dead_end_and_rejected_audio(monkeypatch, tmp_path):
    tracks = [Track(str(tmp_path / name), name, bpm=126) for name in "abcde"]
    allowed = {"ab", "ac", "cd", "de", "ad", "bc"}
    def rank(pair, *args, **kwargs):
        edge = "".join(item.track.fileName for item in pair)
        candidates = (SimpleNamespace(key=edge),) if edge in allowed else ()
        return (candidates,), ({},), 0
    def build(**kw):
        seq = kw["occurrences"]
        return SimpleNamespace(tracks=[item.track for item in seq],
            recommendations=[SimpleNamespace(plan=True, compatibility_score=(
                54 if a.track.fileName + b.track.fileName == "bc" else 55
            )) for a, b in zip(seq, seq[1:])],
            path_stats=SimpleNamespace(planned=len(seq)-1))
    def render(spec, dest):
        if spec.edge == "ad":
            raise renderer.BeatSyncError("drift")
        verified.sf.write(dest, [0.25, -0.25], 44100)
    monkeypatch.setattr(verified, "_rank_fixed_boundaries", rank)
    monkeypatch.setattr(verified, "_build_generation_result", build)
    monkeypatch.setattr(verified, "_candidate_link_consistent", lambda *args: True)
    monkeypatch.setattr(verified, "calculate_compatibility", lambda *a, **k: 1)
    monkeypatch.setattr(verified.TransitionClipSpec, "from_plan", lambda plan, a, b: SimpleNamespace(
        edge=a.fileName + b.fileName, track_a_path=a.filePath, track_b_path=b.filePath))
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext(render))
    result=verified.generate_verified_set(tracks,4,2,{}, {},None)
    assert [t.fileName for t in result.tracks] == list("acde")
    with pytest.raises(ValueError, match="Keine vollständig geprüfte Kette"):
        verified.generate_verified_set(tracks,5,2,{}, {},None)


def test_impossible_dense_search_has_finite_work_and_keeps_audio_gate(monkeypatch, tmp_path):
    tracks = [Track(str(tmp_path / name), name, bpm=126) for name in 'abcdefgh']
    renders = []
    def rank(pair, *args, **kwargs):
        a, b = (item.track.fileName for item in pair)
        candidates = () if 'h' in (a, b) else (SimpleNamespace(key=a+b),)
        return (candidates,), ({},), 0
    def build(**kw):
        seq = kw['occurrences']
        return SimpleNamespace(tracks=[item.track for item in seq],
            recommendations=[SimpleNamespace(plan=True, compatibility_score=80)
                             for _ in seq[1:]],
            path_stats=SimpleNamespace(planned=len(seq)-1))
    def render(spec, dest):
        renders.append(spec.edge)
        verified.sf.write(dest, [.25, -.25], 44100)
    monkeypatch.setattr(verified, '_rank_fixed_boundaries', rank)
    monkeypatch.setattr(verified, '_build_generation_result', build)
    monkeypatch.setattr(verified, '_candidate_link_consistent', lambda *args: True)
    monkeypatch.setattr(verified, 'calculate_compatibility', lambda *a, **k: 1)
    monkeypatch.setattr(verified.TransitionClipSpec, 'from_plan', lambda plan, a, b: SimpleNamespace(
        edge=a.fileName + b.fileName, track_a_path=a.filePath, track_b_path=b.filePath))
    monkeypatch.setattr(verified, '_render_session', lambda *_: nullcontext(render))
    monkeypatch.setattr(verified, 'MAX_SEARCH_STATES', 20)
    with pytest.raises(ValueError, match='20 Suchzustaenden begrenzt'):
        verified.generate_verified_set(tracks, 8, 2, {}, {}, None)
    assert renders and len(renders) == len(set(renders))



def test_slow_dead_end_yields_to_sibling_before_stall_timeout(monkeypatch):
    tracks = [Track(f"{i}.wav", str(i), bpm=126.) for i in range(120)]
    clock = [0.]
    probes = []

    def rank(pair, *args, **kwargs):
        a, b = (int(item.track.fileName) for item in pair)
        if a == 1:
            clock[0] += 1.
            probes.append(b)
        candidates = ((SimpleNamespace(key=(a, b)),)
                      if (a, b) in {(0, 1), (0, 2), (2, 3)} else ())
        return (candidates,), ({},), 0

    def build(**kw):
        seq = kw['occurrences']
        return SimpleNamespace(tracks=[x.track for x in seq],
            recommendations=[SimpleNamespace(plan=True, compatibility_score=80) for _ in seq[1:]],
            path_stats=SimpleNamespace(planned=len(seq)-1))

    monkeypatch.setattr(verified, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, '_rank_fixed_boundaries', rank)
    monkeypatch.setattr(verified, '_build_generation_result', build)
    monkeypatch.setattr(verified, '_candidate_link_consistent', lambda *args: True)
    monkeypatch.setattr(verified, 'calculate_compatibility', lambda *a, **kw: 80)
    result = verified.generate_verified_set(tracks, 3, 2., {}, {}, None,
                                            render_audio=False, preferred=tracks)
    assert [t.fileName for t in result.tracks] == ['0', '2', '3']
    assert 45 <= len(probes) < 90


def test_slow_start_yields_to_another_start_before_stall_timeout(monkeypatch):
    tracks = [Track(f"{i}.wav", str(i), bpm=126.) for i in range(50)]
    clock = [0.]
    audible_edges = {(1, 2), (2, 3)}

    def rank(pair, *args, **kwargs):
        edge = tuple(int(item.track.fileName) for item in pair)
        candidates = (SimpleNamespace(key=edge),) if edge[0] == 0 or edge in audible_edges else ()
        return (candidates,), ({},), 0

    def build(**kwargs):
        sequence = [item.track for item in kwargs['occurrences']]
        candidates = [candidate for (candidate,) in kwargs['ranked_boundaries'][0]]
        return SimpleNamespace(
            tracks=sequence,
            recommendations=[SimpleNamespace(plan=candidate.key, compatibility_score=80)
                             for candidate in candidates],
            path_stats=SimpleNamespace(planned=len(candidates)),
        )

    def verify_audio(render, clip, plan, first, second):
        clock[0] += 4.
        return plan in audible_edges

    monkeypatch.setattr(verified, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(verified, '_rank_fixed_boundaries', rank)
    monkeypatch.setattr(verified, '_build_generation_result', build)
    monkeypatch.setattr(verified, '_candidate_link_consistent', lambda *args: True)
    monkeypatch.setattr(verified, '_render_session', lambda *_: nullcontext())
    monkeypatch.setattr(verified, '_renders_audibly', verify_audio)
    monkeypatch.setattr(verified, 'calculate_compatibility', lambda *args, **kwargs: 80)

    result = verified.generate_verified_set(tracks, 3, 2., {}, {}, None, preferred=tracks)

    assert result.tracks == tracks[1:4]
    assert clock[0] < verified.MAX_SEARCH_SECONDS


@pytest.mark.parametrize('alternate_passes, expected', [(True, 'acb'), (False, 'abc')])
def test_rejected_audio_yields_to_another_target_and_keeps_later_mixpoints(
        monkeypatch, alternate_passes, expected):
    tracks = [Track(f"{name}.wav", name, bpm=126.) for name in 'abc']
    edges = {'ab': ('ab-first', 'ab-second', 'ab-later'), 'ac': ('ac',), 'bc': ('bc',), 'cb': ('cb',)}
    probed = []

    def rank(pair, *args, **kwargs):
        edge = ''.join(item.track.fileName for item in pair)
        candidates = tuple(SimpleNamespace(key=key) for key in edges.get(edge, ()))
        return (candidates,), ({},), 0

    def build(**kwargs):
        sequence = [item.track for item in kwargs['occurrences']]
        candidates = [candidate for (candidate,) in kwargs['ranked_boundaries'][0]]
        return SimpleNamespace(
            tracks=sequence,
            recommendations=[SimpleNamespace(plan=candidate.key, compatibility_score=80)
                             for candidate in candidates],
            path_stats=SimpleNamespace(planned=len(candidates)),
        )

    def verify_audio(render, clip, plan, first, second):
        probed.append(plan)
        return plan not in ('ab-first', 'ab-second') and (plan != 'ac' or alternate_passes)

    monkeypatch.setattr(verified, '_rank_fixed_boundaries', rank)
    monkeypatch.setattr(verified, '_build_generation_result', build)
    monkeypatch.setattr(verified, '_candidate_link_consistent', lambda *args: True)
    monkeypatch.setattr(verified, '_render_session', lambda *_: nullcontext())
    monkeypatch.setattr(verified, '_renders_audibly', verify_audio)
    monkeypatch.setattr(verified, 'calculate_compatibility', lambda *args, **kwargs: 80)

    result = verified.generate_verified_set(tracks, 3, 2., {}, {}, None, preferred=tracks)

    assert ''.join(track.fileName for track in result.tracks) == expected
    assert probed == (['ab-first', 'ab-second', 'ac', 'cb'] if alternate_passes else
                      ['ab-first', 'ab-second', 'ac', 'ab-later', 'bc'])


def _chain_search(monkeypatch, edges, rejected=()):
    """Echte Suche, nur Paare und Audioergebnis sind vorgegeben."""
    tested = []

    def rank(items, *args, **kwargs):
        edge = tuple(item.track.fileName for item in items)
        return ((SimpleNamespace(key=edge),) if edge in edges else (),), ({},), 0

    def build(**kwargs):
        sequence = [item.track for item in kwargs["occurrences"]]
        return SimpleNamespace(
            tracks=sequence, path_stats=SimpleNamespace(planned=len(sequence) - 1),
            recommendations=[SimpleNamespace(plan=True, compatibility_score=80) for _ in sequence[1:]])

    def audio(_render, _clip, _plan, first, second):
        tested.append((first.fileName, second.fileName))
        return tested[-1] not in rejected

    monkeypatch.setattr(verified, "_rank_fixed_boundaries", rank)
    monkeypatch.setattr(verified, "_build_generation_result", build)
    monkeypatch.setattr(verified, "_candidate_link_consistent", lambda *a: True)
    monkeypatch.setattr(verified, "calculate_compatibility", lambda *a, **kw: 80)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext(None))
    monkeypatch.setattr(verified, "_renders_audibly", audio)
    monkeypatch.setattr("hpg_core.pair_candidates._phrase_points_usable", lambda track: True)
    return tested


@pytest.mark.parametrize("blocked", [False, True])
def test_audio_rejection_never_lowers_the_share_of_new_songs(monkeypatch, blocked):
    from hpg_core.playlist_selection import song_key, transition_history_key
    old = [f"A{i:02}" for i in range(1, 16)]
    new = [f"B{i:02}" for i in range(1, 9)]
    preferred = old[:7] + new
    tracks = {name: Track(f"{name}.wav", name, bpm=126.) for name in old + new}
    # Die alte Liste ginge komplett; mit B07 → A15 wären nur sieben Titel neu.
    edges = set(zip(old, old[1:])) | set(zip(preferred, preferred[1:])) | {("B07", "A15")}
    tested = _chain_search(monkeypatch, edges, {("B07", "B08")} if blocked else ())

    def run():
        return verified.generate_verified_set(
            list(tracks.values()), 15, 2., {}, {}, None, render_audio=True,
            preferred=[tracks[name] for name in preferred],
            previous_songs={song_key(tracks[name]) for name in old},
            transition_history={transition_history_key(tracks[a], tracks[b]): 1
                                for a, b in zip(old, old[1:])},
            last_order=tuple(transition_history_key(tracks[n], tracks[n])[0] for n in old))
    if blocked:
        with pytest.raises(ValueError, match="Keine vollständig geprüfte Kette"):
            run()
    else:
        assert len({track.fileName for track in run().tracks} - set(old)) == 8
    assert ("B07", "B08") in tested


@pytest.mark.parametrize("length, new", [(2, 1), (3, 2), (5, 3), (6, 3)])
def test_search_keeps_half_of_every_length_new(monkeypatch, length, new):
    from hpg_core.playlist_selection import song_key
    tracks = [Track(f"{name}.wav", name, bpm=126.) for name in "abcdefghijkl"]
    old = {song_key(track) for track in tracks[:6]}
    names = [track.fileName for track in tracks]
    _chain_search(monkeypatch, {(a, b) for a in names for b in names if a != b})
    # Die Vorauswahl bestünde ganz aus alten Titeln.
    result = verified.generate_verified_set(
        tracks, length, 2., {}, {}, None, render_audio=True,
        preferred=tracks[:length], previous_songs=old)
    assert len(result.tracks) == length
    assert sum(song_key(track) not in old for track in result.tracks) >= new
