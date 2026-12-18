"""Verblindeter HPG-Dreiervergleich für bereits gerenderte Übergänge.

A→B und B→C werden als zwei getrennte Vergleiche bewertet.
Auswertung: python -m tools.groove_blind SATZ SCHLUESSEL
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import secrets
import tempfile

import numpy as np
import pyloudnorm as pyln
import soundfile as sf

from hpg_core.hearing_ratings import load_session
from hpg_core.rating_scale import WEIGHTS as _WEIGHTS, hearing_grade
from tools.hoertest_server import BEWERTUNG_DREINOTEN_CLUSTER_SPALTEN


def _hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _level_slow_changes(audio, rate):
    """Gemeinsame Stereokurve aus 3-s-Fenstern, ohne schnelle Kick-Regelung."""
    if len(audio) < 6 * rate:
        return
    meter = pyln.Meter(rate, block_size=3, overlap=5/6)
    reference = meter.integrated_loudness(audio)
    if not math.isfinite(reference):
        return
    levels = np.asarray(meter.blockwise_loudness)
    active = levels > reference - 10
    if not active.any():
        return
    gain = np.zeros_like(levels)
    gain[active] = np.clip(np.median(levels[active]) - levels[active], -3, 3)
    gain = np.convolve(np.pad(gain, 2, mode="edge"), [1, 2, 3, 2, 1], "valid") / 9
    centers = (1.5 + np.arange(len(gain)) * .5) * rate
    curve = np.interp(np.arange(len(audio)), centers, gain)
    audio *= np.power(10., curve / 20)[:, None]


def _load_clip(source):
    """Liest eine reguläre Stereo-WAV; der Hash gilt exakt den dekodierten Eingangsbytes."""
    path = Path(source)
    if path.suffix.lower() != ".wav" or path.is_symlink() or not path.is_file():
        raise ValueError("Reguläre WAV-Datei erforderlich")
    raw = path.read_bytes()
    source_hash = hashlib.sha256(raw).hexdigest()
    with sf.SoundFile(io.BytesIO(raw)) as wav:
        if wav.format != "WAV" or wav.channels != 2 or wav.frames < wav.samplerate / 2:
            raise ValueError("Ungültiger Stereo-Übergang")
        rate = wav.samplerate
        audio = wav.read(dtype="float32")
    del raw
    if not np.isfinite(audio).all():
        raise ValueError("Nicht endliche Audiodaten")
    return audio, rate, source_hash


def _ramp_and_measure(audio, rate, *, smooth):
    """Optional 3-s-Glättung, 5-ms-Rampen; liefert Lautheit und spitzenbegrenztes Ziel."""
    if smooth:
        _level_slow_changes(audio, rate)
    ramp = np.linspace(0, 1, round(rate * .005), dtype=np.float32)[:, None]
    audio[:len(ramp)] *= ramp
    audio[-len(ramp):] *= ramp[::-1]
    level = float(pyln.Meter(rate).integrated_loudness(audio))
    peak = float(np.max(np.abs(audio)))
    if not math.isfinite(level) or peak <= 0:
        raise ValueError("Lautheit nicht messbar")
    return level, level + 20 * math.log10(.95 / peak)


def _rendered_group(group, staging, first_pid, proposal_first):
    """Float-Zwischenstand bis die Spitzengrenze des gesamten Satzes feststeht."""
    rate = None
    target = -14.0
    parts = []
    names = ("proposal", "baseline") if proposal_first else ("baseline", "proposal")
    for name in names:
        if len(group[name]) != 2:
            raise ValueError("Zwei Übergänge pro Variante erforderlich")
        for source in group[name]:
            audio, clip_rate, source_hash = _load_clip(source)
            if rate is not None and rate != clip_rate:
                raise ValueError("Abweichende Sampleraten")
            rate = clip_rate
            level, limit = _ramp_and_measure(audio, rate, smooth=True)
            target = min(target, limit)
            parts.append((audio, level, source_hash))
    for edge in range(2):
        pid = f"{first_pid + edge:03d}"
        source_hashes = {}
        for i, (audio, level, source_hash) in enumerate(parts[edge::2], 1):
            cid = f"{pid}_k{i}"
            source_hashes[cid] = source_hash
            path = staging / f"{cid}.wav"
            with sf.SoundFile(path, "x", samplerate=rate, channels=2, subtype="FLOAT") as dest:
                dest.write(audio * 10 ** ((target - level) / 20))
        yield pid, {"id": group["id"], "edge": edge, "proposal": f"{pid}_k{1 if proposal_first else 2}",
                    "hashes": dict.fromkeys(source_hashes), "source_hashes": source_hashes,
                    "target_lufs": target}


def _rendered_single(group, staging, pid):
    """Einzelprobe: genau ein Übergang, unverändert bis auf Rampe und Pegel.

    Ohne 3-s-Glättung, damit Lautheitslöcher im Übergang hörbar bleiben.
    """
    audio, rate, source_hash = _load_clip(group["clip"])
    level, limit = _ramp_and_measure(audio, rate, smooth=False)
    target = min(-14.0, limit)
    cid = f"{pid}_k1"
    with sf.SoundFile(staging / f"{cid}.wav", "x", samplerate=rate, channels=2, subtype="FLOAT") as dest:
        dest.write(audio * 10 ** ((target - level) / 20))
    return pid, {"id": group["id"], "single": True, "rate": rate, "hashes": {cid: None},
                 "source_hashes": {cid: source_hash}, "target_lufs": target}


def _finish_session(pairs, staging, clips, *, target_lufs=None):
    target = min((pair["target_lufs"] for pair in pairs.values()), default=-14.)
    if target_lufs is not None:
        if (type(target_lufs) not in (int, float) or not math.isfinite(target_lufs)
                or target_lufs > target):
            raise ValueError("Ungültiges oder zu hohes LUFS-Ziel")
        target = target_lufs
    for pair in pairs.values():
        scale = 10 ** ((target - pair["target_lufs"]) / 20)
        for cid in pair["hashes"]:
            path = clips / f"{cid}.wav"
            with sf.SoundFile(staging / path.name) as src, sf.SoundFile(
                path, "x", samplerate=src.samplerate, channels=2, subtype="PCM_16"
            ) as dest:
                for block in src.blocks(blocksize=65536, dtype="float32"):
                    dest.write(block * scale)
            pair["hashes"][cid] = _hash(path)
        pair["target_lufs"] = target


def _write_metadata(folder, pairs):
    order = {}
    with (folder / "bewertung.csv").open("x", encoding="utf-8", newline="") as ratings, (
        folder / "merkmale.csv"
    ).open("x", encoding="utf-8", newline="") as features:
        scores = csv.DictWriter(ratings, fieldnames=BEWERTUNG_DREINOTEN_CLUSTER_SPALTEN)
        scores.writeheader()
        paths = csv.writer(features)
        paths.writerow(("pair_id", "clip_id", "clip"))
        for pid, pair in pairs.items():
            order[pid] = {"clips": list(pair["hashes"])}
            for cid in pair["hashes"]:
                scores.writerow({"pair_id": pid, "clip_id": cid})
                paths.writerow((pid, cid, f"clips/{cid}.wav"))
    (folder / "reihenfolge.json").write_text(json.dumps(order), encoding="utf-8")


def publish_singles(groups, output, key_path):
    """Einzelproben: je Gruppe ein Übergang ({"id", "clip"}), drei Noten, kein Vergleich.

    Gemeinsame Lautheit über alle Proben, zufällige Reihenfolge, Schlüssel getrennt.
    """
    return publish(groups, output, key_path, single=True)


def publish(groups, output, key_path, *, personalized=False, single=False):
    """Blinde, balancierte A/B-Reihenfolge. Ablehnungen bleiben im Nenner."""
    output, key_path = Path(output), Path(key_path)
    if os.path.lexists(output) or os.path.lexists(key_path):
        raise FileExistsError("Ziel oder Schlüssel existiert bereits")
    if key_path.resolve().is_relative_to(output.resolve()) or output.resolve().is_relative_to(key_path.resolve()):
        raise ValueError("Schlüssel und Testsatz getrennt speichern")
    groups = list(groups)
    if not groups or len({g["id"] for g in groups}) != len(groups):
        raise ValueError("Leere Liste oder doppelte Gruppen-ID")
    rejected, playable = [], []
    for g in groups:
        if "rejected" in g:
            rejected.append({"id": g["id"], "reason": str(g["rejected"]), "lost": bool(g.get("lost"))})
        else:
            playable.append(g)
    rng = secrets.SystemRandom()
    rng.shuffle(playable)
    output.parent.mkdir(parents=True, exist_ok=True)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp, tempfile.TemporaryDirectory(dir=key_path.parent) as private:
        folder = Path(temp) / "session"
        clips = folder / "clips"
        clips.mkdir(parents=True)
        pairs = {}
        if single:
            for g in playable:
                pid, pair = _rendered_single(g, Path(temp), f"{len(pairs) + 1:03d}")
                if pairs and pair["rate"] != next(iter(pairs.values()))["rate"]:
                    raise ValueError("Abweichende Sampleraten")
                pairs[pid] = pair
        else:
            positions = [bool(i % 2) for i in range(len(playable))]
            if len(positions) % 2:
                positions[-1] = bool(rng.getrandbits(1))
            rng.shuffle(positions)
            for g, flip in zip(playable, positions):
                pairs.update(_rendered_group(g, Path(temp), len(pairs) + 1, flip))
        _finish_session(pairs, Path(temp), clips)
        _write_metadata(folder, pairs)
        key = Path(private) / "key.json"
        key.write_text(json.dumps({
            "salt": secrets.token_hex(32), "pairs": pairs, "rejected": rejected,
            "personalized": personalized,
            "metadata": {name: _hash(folder / name) for name in ("merkmale.csv", "reihenfolge.json")},
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        (folder / "schluessel.sha256").write_text(_hash(key), encoding="ascii")
        report = summarize(folder, key)
        os.link(key, key_path)
        try:
            if os.path.lexists(output):
                raise FileExistsError(output)
            folder.rename(output)
        except BaseException:
            if key_path.exists() and key_path.samefile(key):
                key_path.unlink()
            raise
    return report


def _outcome(delta):
    return "wins" if delta > 0 else "losses" if delta < 0 else "ties"


def _record_pair(stats, pid, proposal, baseline, control):
    stats["complete"] += 1
    weak = [int(row["gesamt_note"]) <= 2 for row in (proposal, baseline)]
    stats["both_weak"] += all(weak)
    for name, counts in stats["dimensions"].items():
        counts[_outcome(0 if control else int(proposal[name]) - int(baseline[name]))] += 1
    decision = _outcome(0 if control else hearing_grade(proposal) - hearing_grade(baseline))
    stats["decisions"][pid] = decision
    stats["weighted"][decision] += 1
    if all(weak):
        recommendation = "neither"
    elif control:
        recommendation = "tie"
    elif any(weak):
        recommendation = "baseline" if weak[0] else "proposal"
    else:
        recommendation = {"wins": "proposal", "losses": "baseline", "ties": "tie"}[decision]
    stats["recommendations"][pid] = recommendation


def summarize(output, key_path):
    """Die Gesamtnote entscheidet. Gleiche Audiodaten zählen stets als Gleichstand."""
    folder, key = Path(output), Path(key_path)
    if key.resolve().is_relative_to(folder.resolve()) or _hash(key) != (
        folder / "schluessel.sha256"
    ).read_text(encoding="ascii"):
        raise ValueError("Falscher oder veränderter Schlüssel")
    info = json.loads(key.read_text(encoding="utf-8"))
    for name in ("merkmale.csv", "reihenfolge.json"):
        if _hash(folder / name) != info["metadata"][name]:
            raise ValueError("Veränderte Testmetadaten")
    pairs, rejected = info["pairs"], info["rejected"]
    chains = {}
    values = {name: [] for name in _WEIGHTS}
    weighted = []
    pair_stats = dict(complete=0, both_weak=0, weights_percent=_WEIGHTS.copy(), decisions={}, recommendations={},
                      dimensions={name: dict(wins=0, losses=0, ties=0) for name in _WEIGHTS},
                      weighted=dict(wins=0, losses=0, ties=0))
    result = dict(total=len(rejected), rejected=len(rejected),
                  lost=sum(g["lost"] for g in rejected), wins=0, losses=0,
                  ties=0, controls=0, incomplete=0, pair_stats=pair_stats,
                  singles=0, singles_complete=0)
    if pairs:
        session = load_session(folder)
        if session["mode"] != "dreinoten" or [g["id"] for g in session["groups"]] != list(pairs):
            raise ValueError("Bewertungsgruppen stimmen nicht überein")
        for group in session["groups"]:
            pair = pairs[group["id"]]
            notes = {}
            for clip in group["clips"]:
                cid = clip["clip_id"]
                if _hash(clip["path"]) != pair["hashes"][cid]:
                    raise ValueError("Veränderter Clip")
                notes[cid] = clip["ratings"]
                if all(notes[cid].values()):
                    weighted.append(hearing_grade(notes[cid]))
                    for name in _WEIGHTS:
                        values[name].append(int(notes[cid][name]))
            if pair.get("single"):
                # Einzelprobe: nur Noten zählen, kein Vergleich, keine Kette.
                if len(notes) != 1:
                    raise ValueError("Einzelprobe muss genau einen Clip enthalten")
                result["singles"] += 1
                result["total"] += 1
                if all(all(row.values()) for row in notes.values()):
                    result["singles_complete"] += 1
                else:
                    result["incomplete"] += 1
                continue
            control = len(set(pair["hashes"].values())) == 1
            delta = None
            if all(all(row.values()) for row in notes.values()):
                proposal = notes.pop(pair["proposal"])
                baseline = next(iter(notes.values()))
                _record_pair(pair_stats, group["id"], proposal, baseline, control)
                # Die vorab vereinbarte Gruppenabnahme bleibt bei der Gesamtnote.
                delta = 0 if control else int(proposal["gesamt_note"]) - int(baseline["gesamt_note"])
            # Alte Schlüssel enthalten eine gemeinsame Note für beide Übergänge.
            chains.setdefault(pair["id"], []).append((pair.get("edge"), control, delta))
    result["clip_stats"] = {
        name: {"count": len(notes), "mean": sum(notes) / len(notes) if notes else None}
        for name, notes in values.items()
    }
    result["weighted_grade"] = math.fsum(weighted) / len(weighted) if weighted else None
    result["total"] += len(chains)
    for entries in chains.values():
        if [edge for edge, _, _ in entries] not in ([None], [0, 1]):
            raise ValueError("Übergänge der Gruppe unvollständig")
        result["controls"] += all(control for _, control, _ in entries)
        scores = [delta for _, _, delta in entries]
        if None in scores:
            result["incomplete"] += 1
            continue
        score = sum(scores)
        result[_outcome(score)] += 1
    result["personalized"] = info.get("personalized", False)
    result["accepted"] = (not result["personalized"] and not result["singles"]
                          and result["total"] == 20 and result["wins"] >= 15
                          and not result["incomplete"] and not result["lost"])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("key_path", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(args.output, args.key_path), indent=2))
