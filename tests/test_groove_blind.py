"""Blindvergleich mit synthetischen Übergängen, ohne Wiedergabe."""
import csv
import hashlib
import json
import math

import numpy as np
import pyloudnorm as pyln
import pytest
import soundfile as sf

from hpg_core.hearing_ratings import load_session, save_rating
from hpg_core.rating_scale import hearing_grade
from tools.groove_blind import _finish_session, publish, summarize


@pytest.fixture
def sample(tmp_path):
    paths = []
    for i, (frequency, gain) in enumerate([(220, .7), (440, .2), (880, .4)]):
        p = tmp_path / f"render{i}.wav"
        samples = gain * np.sin(2 * np.pi * frequency * np.arange(8000) / 8000)
        sf.write(p, np.stack([samples, samples], axis=1), 8000)
        paths.append(p)
    return ({"id": "x", "baseline": paths[:2], "proposal": paths[1:]},
            tmp_path / "public", tmp_path / "private" / "key.json")


def _rate_pair(out, key, pair, baseline, proposal):
    private = json.loads(key.read_text(encoding="utf-8"))["pairs"][pair["id"]]
    for clip in pair["clips"]:
        note = proposal if clip["clip_id"] == private["proposal"] else baseline
        for dimension in clip["ratings"]:
            save_rating(out, "/note", dict(pair_id=pair["id"], clip_id=clip["clip_id"],
                                           dimension=dimension, note=note))


def test_blind_roundtrip_and_levels(sample):
    group, out, key = sample
    result = publish([group, {"id": "bad", "rejected": "Kick", "lost": True}], out, key)
    assert result["incomplete"] == result["lost"] == result["rejected"] == 1
    session = load_session(out)
    assert session["mode"] == "dreinoten"
    assert result["total"] == 2
    assert [pair["id"] for pair in session["groups"]] == ["001", "002"]
    pairs = json.loads(key.read_text(encoding="utf-8"))["pairs"]
    levels, tones = [], []
    for edge, pair in enumerate(session["groups"]):
        info = pairs[pair["id"]]
        assert info["edge"] == edge and info["id"] == "x"
        assert len(pair["clips"]) == 2
        frequencies = []
        for clip in pair["clips"]:
            cid = clip["clip_id"]
            side = "proposal" if cid == info["proposal"] else "baseline"
            assert info["source_hashes"][cid] == hashlib.sha256(group[side][edge].read_bytes()).hexdigest()
            audio, rate = sf.read(clip["path"])
            assert rate == 8000 and np.max(np.abs(audio)) <= .951
            assert len(audio) == rate
            frequency = np.argmax(abs(np.fft.rfft(audio[:, 0])))
            frequencies.append(frequency)
            assert frequency == (440 if clip["clip_id"] == info["proposal"] else 220) * (edge + 1)
            levels.append(pyln.Meter(rate).integrated_loudness(audio))
        tones.append(frequencies)
    assert sorted(zip(*tones)) == [(220, 440), (440, 880)]
    assert max(levels) - min(levels) < .1
    _rate_pair(out, key, session["groups"][0], baseline=1, proposal=5)
    partial = summarize(out, key)
    assert partial["incomplete"] == 1 and not any(partial[k] for k in ("wins", "losses", "ties"))
    # Die zweite Kante verliert knapp, die Summe beider Gesamtnoten gewinnt.
    _rate_pair(out, key, session["groups"][1], baseline=4, proposal=3)
    result = summarize(out, key)
    assert result["wins"] == 1 and not result["accepted"]
    assert not result["incomplete"]
    with pytest.raises(FileExistsError):
        publish([group], out, key)
    session["groups"][1]["clips"][0]["path"].write_bytes(b"corrupt")
    with pytest.raises(ValueError):
        summarize(out, key)


def test_session_loudness_and_slow_changes(sample):
    group, out, key = sample
    source = out.parent / "dynamic.wav"
    rate = 8000
    tone = np.sin(2 * np.pi * 440 * np.arange(16 * rate) / rate)
    tone *= np.repeat([.05, .1], 8 * rate)
    tone[12 * rate] = .98
    sf.write(source, np.column_stack((tone, tone)), rate)
    dynamic = dict(id="dynamic", proposal=[source]*2, baseline=[source]*2)
    publish([group, dynamic], out, key)
    levels = []
    meter = pyln.Meter(rate)
    for path in (out / "clips").glob("*.wav"):
        audio, _ = sf.read(path)
        assert np.max(abs(audio)) <= .951
        assert len(audio) in (rate, 16 * rate)
        levels.append(meter.integrated_loudness(audio))
        if len(audio) == 16 * rate:
            assert abs(meter.integrated_loudness(audio[rate:5*rate])
                       - meter.integrated_loudness(audio[-5*rate:-rate])) < 1
    assert len(levels) == 8 and np.ptp(levels) < .1


def test_identical_controls_and_key_integrity(sample):
    group, out, key = sample
    group["proposal"] = group["baseline"]
    publish([group], out, key)
    for pair in load_session(out)["groups"]:
        _rate_pair(out, key, pair, baseline=2, proposal=5)
    result = summarize(out, key)
    assert result["ties"] == result["controls"] == 1 and result["wins"] == 0
    assert result["pair_stats"]["weighted"] == {"wins": 0, "losses": 0, "ties": 2}
    assert all(metric["ties"] == 2 for metric in result["pair_stats"]["dimensions"].values())
    data = json.loads(key.read_text(encoding="utf-8"))
    data["salt"] = "changed"
    key.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        summarize(out, key)


def test_hearing_grade_exact_weights():
    notes = {"track_note": 1, "technik_note": "1", "gesamt_note": 1}
    assert hearing_grade(notes) == 1
    assert hearing_grade(dict.fromkeys(notes, "5")) == 5
    for key, weight in (("track_note", 25), ("technik_note", 35), ("gesamt_note", 40)):
        assert hearing_grade(notes | {key: "2"}) == (100 + weight) / 100
        for invalid in ("", None, "0", 6, True, 2.5):
            with pytest.raises(ValueError):
                hearing_grade(notes | {key: invalid})
    with pytest.raises(ValueError):
        hearing_grade({})


def test_saved_loudness_limit_only_allows_attenuation(tmp_path):
    clips = tmp_path / "clips"
    clips.mkdir()
    audio = np.full((8000, 2), .25, dtype="float32")
    sf.write(tmp_path / "test.wav", audio, 8000, subtype="FLOAT")
    pairs = {"001": {"target_lufs": -15., "hashes": {"test": None}}}
    for invalid in (-14., math.inf, -math.inf, math.nan, True, "-16"):
        with pytest.raises(ValueError, match="LUFS"):
            _finish_session(pairs, tmp_path, clips, target_lufs=invalid)
    assert not list(clips.iterdir())
    _finish_session(pairs, tmp_path, clips, target_lufs=-21.)
    assert pairs["001"]["target_lufs"] == -21.
    actual, _ = sf.read(clips / "test.wav")
    np.testing.assert_allclose(actual, audio * 10 ** (-6 / 20), atol=1/32768)


def test_individual_complete_clips_and_joint_pair_decisions(sample):
    group, out, key = sample
    empty = publish([group], out, key)
    assert empty["pair_stats"]["complete"] == 0
    assert empty["clip_stats"]["track_note"] == {"count": 0, "mean": None}
    assert empty["weighted_grade"] is None
    pairs = json.loads(key.read_text(encoding="utf-8"))["pairs"]

    def write(pid, proposal, notes):
        pair = pairs[pid]
        cid = next(cid for cid in pair["hashes"] if (cid == pair["proposal"]) == proposal)
        for dimension, note in zip(("track_note", "technik_note", "gesamt_note"), notes):
            save_rating(out, "/note", dict(pair_id=pid, clip_id=cid, dimension=dimension, note=note))
        return cid

    baseline = write("001", False, [1, 1, 2])
    write("001", True, [5, 4, 1])
    save_rating(out, "/bester", dict(pair_id="001", clip_id=baseline))
    write("002", False, [3, 3, 3])
    write("002", True, [2, 1])
    result = summarize(out, key)
    assert result["weighted_grade"] == pytest.approx((1.4 + 3.05 + 3) / 3)
    assert result["clip_stats"] == {
        "track_note": {"count": 3, "mean": 3},
        "technik_note": {"count": 3, "mean": 8 / 3},
        "gesamt_note": {"count": 3, "mean": 2},
    }
    stats = result["pair_stats"]
    assert stats["complete"] == stats["both_weak"] == 1
    assert stats["recommendations"] == {"001": "neither"}
    assert stats["dimensions"]["track_note"]["wins"] == 1
    assert stats["dimensions"]["technik_note"]["wins"] == 1
    assert stats["dimensions"]["gesamt_note"]["losses"] == 1
    assert stats["weighted"] == {"wins": 1, "losses": 0, "ties": 0}
    assert stats["decisions"] == {"001": "wins"}
    assert result["incomplete"] == 1
    # Der Gesamtvergleich verliert, die zusätzliche gemeinsame Bewertung gewinnt.
    write("002", True, [3, 3, 3])
    result = summarize(out, key)
    assert result["pair_stats"]["decisions"] == {"001": "wins", "002": "ties"}
    assert result["pair_stats"]["complete"] == 2
    assert result["losses"] == 1 and result["wins"] == 0


@pytest.mark.parametrize("identical_edge", [0, 1])
def test_identical_edge_cannot_outvote_the_changed_edge(sample, identical_edge):
    group, out, key = sample
    group["proposal"][identical_edge] = group["baseline"][identical_edge]
    publish([group], out, key)
    pairs = load_session(out)["groups"]
    _rate_pair(out, key, pairs[identical_edge], baseline=1, proposal=5)
    _rate_pair(out, key, pairs[1-identical_edge], baseline=4, proposal=3)
    result = summarize(out, key)
    assert result["losses"] == result["total"] == 1
    assert result["wins"] == result["ties"] == result["controls"] == 0


def test_no_partial_publication_or_key_overwrite(sample):
    group, out, key = sample
    with pytest.raises(ValueError):
        publish([group], out, out / "key.json")
    with pytest.raises(ValueError):
        publish([group, group], out, key)
    assert not out.exists() and not key.exists()
    key.parent.mkdir(exist_ok=True)
    key.write_text("existing")
    with pytest.raises(FileExistsError):
        publish([group], out, key)
    assert key.read_text() == "existing" and not out.exists()


def test_rejections_remain_in_denominator(sample):
    _, out, key = sample
    result = publish([{"id": str(i), "rejected": "not playable"} for i in range(20)], out, key)
    assert result["total"] == result["rejected"] == 20
    assert not result["accepted"]


def test_replaced_audio_invalidates_blind_result(sample):
    group, out, key = sample
    publish([group], out, key)
    clip = load_session(out)["groups"][0]["clips"][0]
    with open(clip["path"], "ab") as stream:
        stream.write(b"changed")
    with pytest.raises(ValueError, match="Clip"):
        summarize(out, key)


@pytest.mark.parametrize("personalized", [False, True])
def test_acceptance_requires_fifteen_complete_wins_and_no_lost_chain(sample, personalized):
    group, out, key = sample
    groups = [dict(group, id=str(i)) for i in range(20)]
    publish(groups, out, key, personalized=personalized)
    pairs = json.loads(key.read_text(encoding="utf-8"))["pairs"]
    assert len(pairs) == 40 and sum(p["proposal"].endswith("_k1") for p in pairs.values()) == 20
    for i in range(1, 41, 2):
        first, second = pairs[f"{i:03d}"], pairs[f"{i+1:03d}"]
        assert first["id"] == second["id"] and (first["edge"], second["edge"]) == (0, 1)
        assert first["proposal"].split("_")[-1] == second["proposal"].split("_")[-1]
    path = out / "bewertung.csv"
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    for row in rows:
        pid = row["pair_id"]
        proposal = row["clip_id"] == pairs[pid]["proposal"]
        row.update(track_note="4", technik_note="4",
                   gesamt_note="5" if proposal == (int(pid) <= 30) else "3")

    def score():
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        return summarize(out, key)

    result = score()
    assert result["accepted"] == (not personalized) and result["wins"] == 15 and result["losses"] == 5
    rows[-1]["technik_note"] = ""
    partial = score()
    assert partial["incomplete"] == 1 and partial["wins"] == 15 and not partial["accepted"]
    rows[-1]["technik_note"] = "4"
    # Gleiche Gesamtsumme bei gegenläufigen Entscheidungen in der ersten Gruppe.
    rows[0]["gesamt_note"], rows[1]["gesamt_note"] = rows[1]["gesamt_note"], rows[0]["gesamt_note"]
    result = score()
    assert result["ties"] == 1 and result["wins"] == 14 and not result["accepted"]

    # Ein vorher spielbares, jetzt verlorenes Dreier-Set sperrt selbst bei 19 Siegen.
    out2, key2 = out.with_name("other"), key.with_name("other.json")
    publish(groups[:-1] + [{"id": "lost", "rejected": "Kein Pfad", "lost": True}], out2, key2)
    pairs = json.loads(key2.read_text(encoding="utf-8"))["pairs"]
    path, out, key = out2 / "bewertung.csv", out2, key2
    rows = rows[:-4]
    for row in rows:
        row["gesamt_note"] = "5" if row["clip_id"] == pairs[row["pair_id"]]["proposal"] else "3"
    result = score()
    assert result["lost"] == 1 and result["wins"] == 19 and not result["accepted"]


def _single_wav(path, rate=8000, gains=(.6, .6), frequency=330):
    half = rate * 3
    t = np.arange(half * len(gains)) / rate
    env = np.repeat(np.asarray(gains, dtype=float), half)
    samples = env * np.sin(2 * np.pi * frequency * t)
    sf.write(path, np.stack([samples, samples], axis=1), rate)
    return path


def test_single_samples_one_transition_three_notes_shared_loudness(tmp_path):
    from tools.groove_blind import publish_singles
    sources = [_single_wav(tmp_path / f"s{i}.wav", gains=g, frequency=f)
               for i, (g, f) in enumerate([((.8, .8), 220), ((.2, .2), 440), ((.6, .06), 880)])]
    groups = [{"id": f"probe{i}", "clip": p} for i, p in enumerate(sources)]
    out, key = tmp_path / "public", tmp_path / "private" / "key.json"
    result = publish_singles([*groups, {"id": "weg", "rejected": "Kick", "lost": True}], out, key)
    assert result["singles"] == 3 and result["singles_complete"] == 0
    assert result["total"] == 4 and result["incomplete"] == 3
    assert result["rejected"] == result["lost"] == 1 and not result["accepted"]
    session = load_session(out)
    assert session["mode"] == "dreinoten"
    assert all(len(g["clips"]) == 1 for g in session["groups"])
    info = json.loads(key.read_text(encoding="utf-8"))["pairs"]
    by_source = {hashlib.sha256(p.read_bytes()).hexdigest(): p for p in sources}
    levels = []
    for group in session["groups"]:
        clip = group["clips"][0]
        pair = info[group["id"]]
        assert pair["single"] and "edge" not in pair and "proposal" not in pair
        assert set(pair["source_hashes"]) == {clip["clip_id"]} == set(pair["hashes"])
        assert pair["source_hashes"][clip["clip_id"]] in by_source
        assert hashlib.sha256(clip["path"].read_bytes()).hexdigest() == pair["hashes"][clip["clip_id"]]
        audio, rate = sf.read(clip["path"])
        assert np.max(np.abs(audio)) <= .951
        levels.append(pyln.Meter(rate).integrated_loudness(audio))
        if pair["source_hashes"][clip["clip_id"]] == hashlib.sha256(sources[2].read_bytes()).hexdigest():
            # Kein Pegelreiten: der 20-dB-Einbruch bleibt hörbar.
            half = len(audio) // 2
            drop = 20 * np.log10(np.sqrt(np.mean(audio[:half] ** 2)) / np.sqrt(np.mean(audio[half:] ** 2)))
            assert 19 < drop < 21
    assert max(levels) - min(levels) < .1
    # Drei Noten ohne Favoritenwahl genügen.
    for group in session["groups"]:
        clip = group["clips"][0]
        for dimension in clip["ratings"]:
            save_rating(out, "/note", dict(pair_id=group["id"], clip_id=clip["clip_id"],
                                           dimension=dimension, note=4))
    done = summarize(out, key)
    assert done["singles_complete"] == 3 and done["clip_stats"]["gesamt_note"]["mean"] == 4
    from tools.groove_pilot import load_feedback
    assert set(load_feedback(out, key)) == set(by_source)
    assert not any(done[k] for k in ("wins", "losses", "ties", "incomplete"))


def test_single_samples_reject_mixed_rates(tmp_path):
    from tools.groove_blind import publish_singles
    a = _single_wav(tmp_path / "a.wav", rate=8000)
    b = _single_wav(tmp_path / "b.wav", rate=16000)
    with pytest.raises(ValueError, match="Sampleraten"):
        publish_singles([{"id": "a", "clip": a}, {"id": "b", "clip": b}],
                        tmp_path / "public", tmp_path / "private" / "key.json")
    assert not (tmp_path / "public").exists() and not (tmp_path / "private" / "key.json").exists()
