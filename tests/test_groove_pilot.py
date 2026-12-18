from types import SimpleNamespace as NS
from dataclasses import asdict, replace

import pytest

from tools.groove_pilot import choose_chain, finalist_points, joint_score, plan_for
from tools import groove_pilot as pilot
from tests.test_playlist_generation_result import _candidate
from hpg_core.models import Track


def point(key, start, end, score, bars=16):
    return NS(key=(key,), t_in=start, t_out=end, score=score, flags=(),
              overlap_sec=bars * 2., blend_bars=bars, bpm_relation="direct")


def test_chain_keeps_weaker_compatible_entry():
    tracks = tuple(NS(track=NS(bpm=120., phrase_unit=8)) for _ in range(3))
    late = point(1, 120., 80., .99)
    early = point(2, 20., 80., .75)
    last = point(3, 0., 100., .9)
    assert choose_chain(((late, early), (last,)), tracks) == (early, last)
    assert choose_chain(((late,), (last,)), tracks) is None


def test_shortlist_keeps_baseline_length_and_other_points():
    a = point(1, 50., 200., .9)
    b = point(2, 50., 200., .9, 32)
    c = point(3, 75., 160., .8)
    assert finalist_points((a, b, c), a)[:3] == [a, b, c]


def test_chain_cancelled_before_selection():
    with pytest.raises(InterruptedError):
        choose_chain(((point(1, 0, 100, .8),),), (NS(), NS()), lambda: True)


def test_shortlist_covers_independent_changes_and_joint_move():
    base = point(1, 10., 200., .9)
    choices = [point(i, 10.+i, 200., .85) for i in range(2, 18)]
    exit_only = point(18, 10., 180., .8)
    both = point(19, 40., 160., .79)
    result = finalist_points([base, *choices, exit_only, both], base)
    assert choices[0] in result and exit_only in result and both in result
    assert len(result) <= 6


def metrics(value):
    return dict(quality=value, pulse=value, rhythm=value, continuity=value,
                timbre=value, energy=value, post_drop_db=0.)


def test_isolated_gain_or_tiny_advantage_cannot_displace_reference():
    ref = metrics(.6)
    assert pilot.robust_score(.8, dict(ref, pulse=1.), ref) <= pilot.robust_score(.8, ref, ref)
    assert pilot.robust_score(.8, metrics(.85), ref) > pilot.robust_score(.8, ref, ref)
    assert pilot.robust_score(.8, dict(ref, energy=1., continuity=.1), ref) < pilot.robust_score(.8, ref, ref)


def test_close_alternatives_prefer_fewer_changes_but_allow_joint_gain():
    track = NS(bpm=120.)
    base = plan_for(track, track, point(1, 10., 200., .9))
    swap = replace(base, bass_swap_fraction=.25)
    moved = replace(swap, mix_in_b=30.)
    assert pilot.selection_score(.70, base, base) == .70
    assert pilot.selection_score(.72, swap, base) > pilot.selection_score(.724, moved, base)
    assert pilot.selection_score(.72, swap, base) < pilot.selection_score(.75, moved, base)


def test_swap_belongs_to_plan_and_does_not_move_cues():
    a, b = NS(bpm=137), NS(bpm=138)
    p = point(1, 0., 200., .9)
    default = plan_for(a, b, p)
    alternate = plan_for(a, b, p, .75)
    assert default.bass_swap_fraction is None
    assert alternate.bass_swap_fraction == .75
    assert alternate.mix_in_b == 0
    assert alternate.mix_out_a == default.mix_out_a == 200
    assert alternate.transition_type == "pro_eq_swap"
    assert alternate.tempo_ratio == 138/137


def test_pair_score_and_real_audio_both_matter():
    assert joint_score(.78, .86) > joint_score(.9, .4)
    assert joint_score(.78, .86) > joint_score(.4, .98)
    for invalid in (float("nan"), float("inf"), -.2, 1.1):
        with pytest.raises(ValueError):
            joint_score(.85, invalid)


def test_sync_failure_skips_only_same_cut(tmp_path, monkeypatch):
    a = b = NS(bpm=120.)
    base = replace(_candidate(90., 10.), overlap_sec=32.)
    invalid = replace(_candidate(130., 18.), overlap_sec=32.)
    snaps = tuple(pilot.CandidateSnapshot.from_pair_candidate(p, original_ordinal=i)
                  for i, p in enumerate((base, invalid)))
    sources = {snaps[0].key: base, snaps[1].key: invalid}
    calls = []

    def render(a, b, plan, path):
        calls.append(plan.mix_out_a)
        if plan.mix_out_a == 130.:
            raise pilot.BeatSyncError("Kick")
        return path

    monkeypatch.setattr(pilot, "render", render)
    monkeypatch.setattr(pilot.sf, "read", lambda *args, **kwargs: (None, 44100))
    monkeypatch.setattr(pilot, "evaluate_mix", lambda *args: metrics(.801 if args[-1] else .8))
    candidates, _, _, records = pilot.evaluate_edge(
        a, b, snaps, sources, snaps[0], tmp_path / "control.wav", tmp_path)
    assert len(candidates) == 1 and candidates[0].rang == 1
    assert records[1]["decision"] == "uncertain"
    assert calls == [90., 130.]
    assert records[-1]["rejection"] == "Kick"


def test_unmeasurable_alternative_does_not_discard_reference(tmp_path, monkeypatch):
    track = NS(bpm=120.)
    raw = replace(_candidate(90., 10.), overlap_sec=32.)
    snap = pilot.CandidateSnapshot.from_pair_candidate(raw, original_ordinal=0)
    monkeypatch.setattr(pilot, "render", lambda *args: args[-1])
    monkeypatch.setattr(pilot.sf, "read", lambda *args, **kwargs: (None, 44100))

    def measure(*args):
        if args[-1] is not None:
            raise ValueError("Messfenster zu leise")
        return metrics(.8)

    monkeypatch.setattr(pilot, "evaluate_mix", measure)
    accepted, _, _, records = pilot.evaluate_edge(
        track, track, [snap], {snap.key: raw}, snap, tmp_path / "control.wav", tmp_path)
    assert len(accepted) == 1 and records[0]["decision"] == "reference"
    assert "zu leise" in records[1]["rejection"]


def test_ratings_apply_only_to_exact_renders_and_can_reject_both(tmp_path, monkeypatch):
    track = NS(bpm=120.)
    raw = replace(_candidate(90., 10.), overlap_sec=32.)
    snap = pilot.CandidateSnapshot.from_pair_candidate(raw, original_ordinal=0)
    control, other = tmp_path / "base.wav", tmp_path / "alt.wav"
    control.write_bytes(b"first")
    other.write_bytes(b"second")
    monkeypatch.setattr(pilot, "render", lambda *args: other)
    monkeypatch.setattr(pilot.sf, "read", lambda *args, **kwargs: (None, 44100))
    monkeypatch.setattr(pilot, "evaluate_mix", lambda *args: metrics(.8))
    def run():
        return pilot.evaluate_edge(track, track, [snap], {snap.key: raw}, snap, control,
                                   tmp_path, feedback=ratings)
    ratings = {pilot.fingerprint(control): dict(track_note=3, technik_note=3, gesamt_note=3),
               pilot.fingerprint(other): dict(track_note=3, technik_note=4, gesamt_note=3)}
    candidates, _, _, rows = run()
    assert candidates[1].score > candidates[0].score
    assert rows[1]["hearing_grade"] == rows[1]["selection_grade"] == 3.35
    for record in rows:
        assert 1 <= record["mix_grade"] <= 5
        assert all(1 <= v <= 5 for v in record["feature_grades"].values())
        assert all(v is None or 1 <= v <= 5 for v in record["pair_grades"].values())
    assert pilot.grade_from_unit(candidates[1].score) == 3.35
    ratings.pop(pilot.fingerprint(other))
    candidates, _, _, rows = run()
    assert rows[1]["decision"] == "uncertain"
    ratings[pilot.fingerprint(other)] = dict(track_note=3, technik_note=4, gesamt_note=3)
    for notes in ratings.values():
        notes["gesamt_note"] = 2
    assert not run()[0]
    other.write_bytes(b"never heard")
    candidates, _, _, rows = run()
    assert "hearing_grade" not in rows[1]
    assert rows[0]["decision"] == "rated_weak"


def test_feedback_does_not_transfer_to_other_audio(tmp_path):
    import numpy as np
    from tools import groove_blind as blind
    from hpg_core.hearing_ratings import save_rating
    paths = []
    for n in range(4):
        path = tmp_path / f"{n}.wav"
        wave = .3 * np.sin(2 * np.pi * (220+n*90) * np.arange(8000) / 8000)
        pilot.sf.write(path, np.column_stack((wave, wave)), 8000)
        paths.append(path)
    out, key = tmp_path / "session", tmp_path / "key.json"
    blind.publish([dict(id="001", baseline=paths[:2], proposal=paths[2:])], out, key)
    clip = blind.load_session(out)["groups"][0]["clips"][0]
    for name in clip["ratings"]:
        save_rating(out, "/note", dict(pair_id="001", clip_id=clip["clip_id"],
                                      dimension=name, note=3))
    result = pilot.load_feedback(out, key)
    assert len(result) == 1 and set(result) <= {pilot.fingerprint(p) for p in paths}
    clip["path"].write_bytes(b"unrelated")
    with pytest.raises(ValueError, match="Clip"):
        pilot.load_feedback(out, key)


def test_pilot_keeps_two_swaps_and_publishes_only_chain_winner(tmp_path, monkeypatch):
    trio = tuple(Track(fileName=f"{i}.wav", filePath=f"C:/{i}.wav", bpm=120.,
                       duration=400., genre="Psytrance", analysis_mode="librosa_full_or_tail")
                 for i in range(3))
    raw = replace(_candidate(200., 16.), overlap_sec=32.)
    snap = pilot.CandidateSnapshot.from_pair_candidate(raw, original_ordinal=0)
    controls = [tmp_path / f"control{i}.wav" for i in range(2)]
    for path in controls:
        path.write_bytes(b"control")

    def fake_render(a, b, plan, path):
        path.write_bytes(b"alternative")
        return path

    monkeypatch.setattr(pilot, "render", fake_render)
    monkeypatch.setattr(pilot.sf, "read", lambda *args, **kwargs: (None, 44100))
    monkeypatch.setattr(pilot, "evaluate_mix", lambda *args: metrics(.95 if args[-1] else .4))
    monkeypatch.setattr(pilot, "_rank_fixed_boundaries", lambda *args, **kwargs: (
        ((snap,), (snap,)), ({snap.key: raw}, {snap.key: raw}), 0))
    plans = [asdict(plan_for(a, b, snap)) for a, b in zip(trio, trio[1:])]
    info = pilot.compare_group(trio, {}, controls, plans, tmp_path)
    assert [len(edge) for edge in info["variants"]] == [2, 2]
    restored = pilot.load_result(tmp_path / "pilot.hpgset")
    for i, boundary in enumerate(restored.boundaries):
        rec = restored.recommendations[i]
        assert rec.plan == boundary.recommendation.plan
        assert rec.plan.bass_swap_fraction == .25
        assert rec.candidates == boundary.snapshots == (boundary.selected,)
        assert rec.active_candidate_key == boundary.selected.key
        assert boundary.selected.rang == 1
        assert (tmp_path / info["proposal"][i]).read_bytes() == b"alternative"
        assert controls[i].read_bytes() == b"control"
