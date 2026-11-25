from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from hpg_core import verified_playlist as verified
from hpg_core.models import Track


def test_verified_search_replaces_dead_end_and_rejected_audio(monkeypatch, tmp_path):
    tracks = [Track(str(tmp_path / name), name, bpm=126) for name in "abcde"]
    allowed = {"ab", "ac", "cd", "de", "ad", "bc"}
    def rank(pair, *args):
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
    def render(edge, dest):
        if edge == "ad":
            raise verified.BeatSyncError("drift")
        verified.sf.write(dest, [0.25, -0.25], 44100)
    monkeypatch.setattr(verified, "_rank_fixed_boundaries", rank)
    monkeypatch.setattr(verified, "_build_generation_result", build)
    monkeypatch.setattr(verified, "_candidate_link_consistent", lambda *args: True)
    monkeypatch.setattr(verified, "calculate_compatibility", lambda *a, **k: 1)
    monkeypatch.setattr(verified.TransitionClipSpec, "from_plan", lambda plan,a,b: a.fileName+b.fileName)
    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext(render))
    result=verified.generate_verified_set(tracks,4,2,{}, {},None)
    assert [t.fileName for t in result.tracks] == list("acde")
    with pytest.raises(ValueError, match="Keine vollständig geprüfte Kette"):
        verified.generate_verified_set(tracks,5,2,{}, {},None)


def test_impossible_dense_search_has_finite_work_and_keeps_audio_gate(monkeypatch, tmp_path):
    tracks = [Track(str(tmp_path / name), name, bpm=126) for name in 'abcdefgh']
    renders = []
    def rank(pair, *args):
        a, b = (item.track.fileName for item in pair)
        candidates = () if 'h' in (a, b) else (SimpleNamespace(key=a+b),)
        return (candidates,), ({},), 0
    def build(**kw):
        seq = kw['occurrences']
        return SimpleNamespace(tracks=[item.track for item in seq],
            recommendations=[SimpleNamespace(plan=True, compatibility_score=80)
                             for _ in seq[1:]],
            path_stats=SimpleNamespace(planned=len(seq)-1))
    def render(edge, dest):
        renders.append(edge)
        verified.sf.write(dest, [.25, -.25], 44100)
    monkeypatch.setattr(verified, '_rank_fixed_boundaries', rank)
    monkeypatch.setattr(verified, '_build_generation_result', build)
    monkeypatch.setattr(verified, '_candidate_link_consistent', lambda *args: True)
    monkeypatch.setattr(verified, 'calculate_compatibility', lambda *a, **k: 1)
    monkeypatch.setattr(verified.TransitionClipSpec, 'from_plan', lambda plan,a,b: a.fileName+b.fileName)
    monkeypatch.setattr(verified, '_render_session', lambda *_: nullcontext(render))
    monkeypatch.setattr(verified, 'MAX_SEARCH_STATES', 20)
    with pytest.raises(ValueError, match='20 Suchzustaenden begrenzt'):
        verified.generate_verified_set(tracks, 8, 2, {}, {}, None)
    assert renders and len(renders) == len(set(renders))



def test_slow_dead_end_yields_to_sibling_before_stall_timeout(monkeypatch):
    tracks = [Track(f"{i}.wav", str(i), bpm=126.) for i in range(120)]
    clock = [0.]
    probes = []

    def rank(pair, *args):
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
