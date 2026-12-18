"""Bewertete Einzelübergänge aus dem Pilotversuch neu messen, ohne Wiedergabe."""
import argparse
from functools import lru_cache
import json
from pathlib import Path

import soundfile as sf

from hpg_core.groove_calibration import VERSION, evaluate, feature_grades
from hpg_core.groove_evaluation import evaluate_mix
from hpg_core.hearing_ratings import load_session
from hpg_core.rating_scale import grade_from_unit
from tools.groove_pilot import fingerprint, joint_score, load_feedback, write_new
from tools.rate_transitions import lies_csv, validiere_kandidaten_csvs


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=256)
def track_hash(path, size, modified):
    return fingerprint(path)


def track_id(name):
    path = Path(name)
    stat = path.stat()
    return track_hash(path, stat.st_size, stat.st_mtime_ns)


def measure(wav, digest, variants, plan, tracks, clip, notes):
    if fingerprint(wav) != digest:
        raise ValueError("Originalrendering verändert")
    matches = [v for v in variants if v["plan"] == plan and "metrics" in v]
    if len(matches) != 1:
        raise ValueError("Plan nicht eindeutig")
    variant = matches[0]
    bpm = variant["bars"] * 240 / plan["overlap"]
    audio, sr = sf.read(wav, dtype="float32", always_2d=True)
    metrics = evaluate_mix(audio, sr, bpm, 8., plan["overlap"], plan["bass_swap_fraction"])
    local = variant["local"]
    return dict(clip=clip, digest=digest, notes=notes,
                archived_grade=grade_from_unit(variant["score"]) if "score" in variant
                else variant["heuristic_grade"],
                tracks=[track_id(t) for t in tracks],
                features=feature_grades(local, metrics),
                heuristic=grade_from_unit(joint_score(local, metrics["quality"])))


def session_rows(folder, key, run, label):
    pairs = read(key)["pairs"]
    legacy = any("source_hashes" not in p for p in pairs.values())
    feedback = load_feedback(folder, key, run if legacy else None)
    cohort = {}
    if any("edge" in p for p in pairs.values()):
        cohort = {g["id"]: g for g in read(run.parent / "cohort.json")["groups"]}
    for group in load_session(folder)["groups"]:
        pair = pairs[group["id"]]
        gid = pair["id"]
        for clip in group["clips"]:
            if not all(clip["ratings"].values()):
                continue
            cid = clip["clip_id"]
            changed_times = []
            if pair.get("single"):
                root = run / f"pair-{gid}"
                report = read(root / "report.json")
                wav = root / "chosen.wav"
                variants, plan, tracks = report["variants"], report["plan"], report["paths"]
                digest = report["digest"]
            else:
                i = pair["edge"]
                control = cohort[gid]
                report = read(run / gid / "report.json")
                variants = report["variants"][i]
                tracks = control["tracks"][i:i+2]
                for index, (path, expected) in enumerate(zip(tracks, control["sources"][i:i+2], strict=True)):
                    stat = Path(path).stat()
                    if stat.st_size != expected[0]:
                        raise ValueError("Trackgröße seit Erstellung des Satzes verändert")
                    if stat.st_mtime_ns != expected[1]:
                        # Gemessen wird ausschließlich die unten per SHA-256
                        # geprüfte, archivierte Renderdatei. Kein Neurendering.
                        changed_times.append(index)
                if cid == pair["proposal"]:
                    wav = run / gid / f"proposal-{i}.wav"
                    plan, digest = report["selected"][i], report["hashes"][i]
                else:
                    wav = run.parent / control["baseline"][i]
                    plan, digest = control["plans"][i], control["hashes"][i]
            if pair.get("source_hashes", {}).get(cid, digest) != digest or digest not in feedback:
                raise ValueError("Keine eindeutige verifizierte Zuordnung")
            if feedback[digest] != {k: int(v) for k, v in clip["ratings"].items()}:
                raise ValueError("Abweichende Bewertung")
            row = measure(wav, digest, variants, plan, tracks, f"{label}/{cid}", feedback[digest])
            yield dict(row, session=label, mode="single" if pair.get("single") else "comparison",
                       changed_source_times=changed_times)


def candidate_rows(folder):
    """Zusätzliche Kontrolle auf einem getrennten Dreinotensatz mit Manifest."""
    manifest = read(folder / "kandidaten_manifest.json")
    features = lies_csv(folder / "merkmale.csv")
    ratings = lies_csv(folder / "bewertung.csv")
    validiere_kandidaten_csvs(features, ratings)
    lookup = {(r["pair_id"], r["clip_id"]): r for r in features}
    plans = {(p["pair_id"], v["clip_id"]): (p, v)
             for p in manifest["pairs"] for v in p["clips"]}
    if lookup.keys() != plans.keys() or len(plans) != sum(len(p["clips"]) for p in manifest["pairs"]):
        raise ValueError("Manifest und Kandidaten widersprechen sich")
    for rating in ratings:
        key = rating["pair_id"], rating["clip_id"]
        row, (pair, clip) = lookup[key], plans[key]
        paths = [row[k] for k in ("track_a", "track_b")]
        if (paths != [pair["track_a"], pair["track_b"]]
                or any(float(row[k]) != clip[k] for k in ("t_out", "t_in", "blend_bars"))
                or row["rendered_transition_type"] != "pro_eq_swap"
                or clip["rendered_transition_type"] != "pro_eq_swap"):
            raise ValueError("Abweichender Schnitt im Kontrollsatz")
        wav = (folder / row["clip"]).resolve(strict=True)
        if not wav.is_relative_to((folder / "clips").resolve()) or wav.name != key[1] + ".wav":
            raise ValueError("Ungültiger Clippfad")
        audio, sr = sf.read(wav, dtype="float32", always_2d=True)
        duration = clip["overlap_sec"]
        if abs(len(audio)/sr - duration - 16) > .001:
            raise ValueError("Unbekannter Vor- oder Nachlauf")
        metrics = evaluate_mix(audio, sr, clip["blend_bars"] * 240 / duration, 8., duration, None)
        local = float(row["score"])
        yield dict(clip="control/" + key[1], digest=fingerprint(wav), tracks=list(map(track_id, paths)),
                   notes={k: int(rating[k]) for k in ("track_note", "technik_note", "gesamt_note")},
                   features=feature_grades(local, metrics), mode="control",
                   heuristic=grade_from_unit(joint_score(local, metrics["quality"])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", nargs=3, action="append", required=True, type=Path,
                        metavar=("SATZ", "SCHLUESSEL", "LAUF"))
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--control", type=Path, help="Separater Kontrollsatz, niemals Trainingsdaten")
    args = parser.parse_args()
    rows = [row for n, paths in enumerate(args.session, 1) for row in session_rows(*paths, n)]
    result = evaluate(rows)
    if args.control:
        result["control"] = evaluate(list(candidate_rows(args.control)), training=rows)
    if len(args.session) > 1:
        last = len(args.session)
        result["latest"] = evaluate([r for r in rows if r["session"] == last],
                                    training=[r for r in rows if r["session"] < last])
    write_new(args.output, dict(version=VERSION, rows=rows, evaluation=result))
    print(len(rows), result["mae"], result["dimension_mae"])


if __name__ == "__main__":
    main()
