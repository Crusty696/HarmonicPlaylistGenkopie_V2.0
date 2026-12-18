"""Separater Psytrance-Hörversuch. Aufruf mit python -m tools.groove_pilot --help."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, replace
import hashlib
import json
import math
from pathlib import Path
import random
import time
from tempfile import TemporaryDirectory

import soundfile as sf

from hpg_core.candidate_path import _select_snapshot_path
from hpg_core.groove_evaluation import choose_swap, evaluate_mix, mix_quality
from hpg_core.pair_candidates import CandidateSnapshot, _renderer_source_b_rate
from hpg_core.playlist import _build_generation_result, _rank_fixed_boundaries, resolve_run_scoring_context
from hpg_core.playlist_results import TrackOccurrence, TransitionPlan
from hpg_core.saved_set import save_result, load_result
from hpg_core.transition_renderer import (
    BeatSyncError, TransitionLoudnessError, TransitionSourceError, render_transition_clip,
)
from hpg_core.transition_spec import TransitionClipSpec
from hpg_core.hearing_ratings import load_session
from hpg_core import groove_calibration, rating_scale
from hpg_core.groove_calibration import Calibration, feature_grades
from hpg_core.rating_scale import grade_from_unit, hearing_grade, unit_from_grade, weighted_grade
from tools.groove_blind import _hash
from tools.rate_transitions import lade_tracks_aus_cache, tracks_fuer_genre


def choose_chain(edges, occurrences, cancel_check=None):
    selected, consistent, *_ = _select_snapshot_path(edges, occurrences, cancel_check)
    if not all(consistent) or any(s is None for s in selected):
        return None
    return selected


def finalist_points(options, base):
    """Maximal sechs Schnitte mit je zwei Bassvarianten für die zwölf DP-Plätze."""
    def same(p, q):
        return (p.t_out, p.t_in) == (q.t_out, q.t_in)

    result = [base]
    alternatives = {}
    for p in options:
        change = (p.t_out != base.t_out, p.t_in != base.t_in)
        if any(change):
            alternatives.setdefault(change, p)
    def add_length(p):
        alt = next((x for x in options if same(x, p) and x.blend_bars != p.blend_bars), None)
        if alt is not None:
            result.append(alt)
    add_length(base)
    result.extend(alternatives.values())
    for p in alternatives.values():
        if len(result) >= 6:
            break
        add_length(p)
    return result


def plan_for(a, b, pc, fraction=None):
    # Der Pilot ist auf Psytrance begrenzt. Hier gilt immer der 3-Band-Swap.
    return TransitionPlan(
        mix_out_a=pc.t_out, mix_in_b=pc.t_in, fade_out_start=pc.t_out,
        fade_out_end=pc.t_out + pc.overlap_sec, overlap=pc.overlap_sec,
        transition_type="pro_eq_swap", eq_mode="pro_eq_swap",
        tempo_ratio=b.bpm / a.bpm, bass_swap_fraction=fraction,
    )


def fingerprint(path):
    return _hash(path)


def write_new(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False, indent=2)


def render(a, b, plan, target):
    spec = replace(TransitionClipSpec.from_plan(plan, a, b),
                   pre_roll_sec=8., post_roll_sec=16.)
    if target.exists():
        raise FileExistsError(target)
    rate = _renderer_source_b_rate(a.bpm, b.bpm, "direct")
    if plan.mix_out_a < 8 or plan.mix_in_b + (plan.overlap + 16)*rate > b.duration:
        raise BeatSyncError("Vor- oder Nachlauf fehlt")
    render_transition_clip(spec, str(target))
    return target


def occurrences(tracks):
    return tuple(TrackOccurrence("groove-pilot", i, t) for i, t in enumerate(tracks))


def rank(tracks, context):
    return _rank_fixed_boundaries(occurrences(tracks), 2., context, {})[0]


def pool_for(cache):
    tracks = tracks_fuer_genre(lade_tracks_aus_cache(str(cache)), "Psytrance")
    return [t for t in tracks if t.bpm > 0 and t.mix_in_candidates and t.mix_out_candidates
            and Path(t.filePath).is_file()]


def prepare(cache, work, count, seed):
    """Kohorte nur aus der Kontrolle bilden. Keine Kenntnis neuer Bewertungen."""
    work.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    context = resolve_run_scoring_context("Harmonic Flow")
    tracks = pool_for(cache)
    random.Random(seed).shuffle(tracks)
    used, groups, stats = set(), [], Counter()
    print("Psytrance", len(tracks), flush=True)
    # Identische Titel als Mitte, jeweils ohne Wiederholung in der Kohorte.
    for mid in tracks:
        if mid.filePath in used:
            continue
        neighbours = [t for t in tracks if t.filePath not in used and t is not mid
                      and abs(t.bpm - mid.bpm) <= 2.]
        neighbours.sort(key=lambda t: abs(t.bpm - mid.bpm))
        incoming = None
        for other in neighbours[:60]:
            if incoming is not None and other is incoming[0]:
                continue
            a, b = (other, mid) if incoming is None else (mid, other)
            edge = rank((a, b), context)[0]
            stats["edges"] += 1
            if not edge:
                stats["empty"] += 1
                continue
            if incoming is None:
                chosen = choose_chain((edge,), occurrences((a, b)))
            else:
                chosen = choose_chain((incoming[1], edge), occurrences((incoming[0], mid, other)))
                if not chosen or chosen[0] != incoming[2]:
                    stats["chain"] += 1
                    continue
            pc = chosen[-1]
            path = work / f"baseline-{stats['edges']}.wav"
            try:
                render(a, b, plan_for(a, b, pc), path)
            except (BeatSyncError, TransitionLoudnessError, TransitionSourceError) as exc:
                stats[type(exc).__name__] += 1
                continue
            if incoming is None:
                incoming = a, edge, pc, path
                continue
            trio = (incoming[0], mid, other)
            clips = (incoming[3], path)
            entry = dict(id=f"{len(groups)+1:03}", tracks=[t.filePath for t in trio],
                         baseline=[f.name for f in clips], hashes=[fingerprint(f) for f in clips],
                         plans=[asdict(plan_for(x, y, p)) for x, y, p in zip(trio, trio[1:], chosen)],
                         sources=[(Path(t.filePath).stat().st_size, Path(t.filePath).stat().st_mtime_ns)
                                  for t in trio])
            groups.append(entry)
            used.update(entry["tracks"])
            print("Kontrolle", len(groups), round(time.monotonic()-start, 1), dict(stats), flush=True)
            break
        if len(groups) == count:
            break
    if len(groups) != count:
        raise RuntimeError(f"Nur {len(groups)} von {count} vollständigen Kontrollketten")
    write_new(work / "cohort.json", dict(groups=groups, stats=stats, context=context,
                                         cache=fingerprint(cache), seed=seed))


def joint_score(local, quality):
    """Pilotannahme: geometrisches Mittel von Paarpassung und gerendertem Verlauf."""
    if not all(math.isfinite(x) and 0 <= x <= 1 for x in (local, quality)):
        raise ValueError("Ungültiger Teilwert")
    return math.sqrt(local * quality)


def robust_score(local, metrics, reference):
    """Ungünstigster Wert, wenn ein einzelner Messvorteil entfällt."""
    values = [joint_score(local, mix_quality(metrics))]
    for name in ("rhythm", "pulse", "timbre", "energy", "post_drop_db", "continuity"):
        without = {**metrics, name: reference[name]}
        values.append(joint_score(local, mix_quality(without)))
    return min(values)


def selection_score(score, plan, reference):
    """Vorläufige Toleranz pro geändertem Parameter, keine Hörschwelle."""
    changes = sum(getattr(plan, name) != getattr(reference, name) for name in
                  ("mix_out_a", "mix_in_b", "overlap", "bass_swap_fraction"))
    return max(0., score - .01 * changes)


def _legacy_sources(run, pair, pid, cohort):
    """Alte Einzelproben nur nach bitgleicher Wiederherstellung zuordnen."""
    from tools.groove_blind import _rendered_group, _finish_session
    gid = pair["id"]
    if not gid.isdecimal() or not pid.isdecimal() or pair.get("edge") not in (0, 1):
        raise ValueError("Nur einzeln bewertete Übergänge sind verwendbar")
    item = cohort[gid]
    if any(Path(name).name != name for name in item["baseline"]):
        raise ValueError("Ungültiger Referenzpfad")
    group = dict(id=gid, baseline=[run.parent / name for name in item["baseline"]],
                 proposal=[run / gid / f"proposal-{i}.wav" for i in range(2)])
    with TemporaryDirectory() as tmp:
        staging = Path(tmp)
        clips = staging / "clips"
        clips.mkdir()
        rebuilt = dict(_rendered_group(group, staging, int(pid) - pair["edge"],
                                       pair["proposal"] == f"{pid}_k1"))
        _finish_session(rebuilt, staging, clips, target_lufs=pair["target_lufs"])
        if rebuilt[pid]["hashes"] != pair["hashes"]:
            raise ValueError("Hörprobe stimmt nicht mit dem früheren Rendering überein")
        return rebuilt[pid]["source_hashes"]


def load_feedback(folder, key, legacy_run=None):
    """Direkte Urteile nur für identische WAVs. Keine Prognose für neue Schnitte."""
    from tools.groove_blind import summarize
    summarize(folder, key)
    pairs = json.loads(key.read_text(encoding="utf-8"))["pairs"]
    feedback, conflicts = {}, set()
    if legacy_run:
        data = json.loads((legacy_run.parent / "cohort.json").read_text(encoding="utf-8"))
        cohort = {g["id"]: g for g in data["groups"]}
    for group in load_session(folder)["groups"]:
        pid = group["id"]
        pair = pairs[pid]
        rated = [clip for clip in group["clips"] if all(clip["ratings"].values())]
        if not rated:
            continue
        if "edge" not in pair and not pair.get("single"):
            raise ValueError("Gemeinsame Kettennoten sind keine Einzelnoten")
        hashes = pair.get("source_hashes")
        if not hashes:
            if not legacy_run:
                raise ValueError("Für diesen älteren Satz fehlt --legacy-run")
            hashes = _legacy_sources(legacy_run, pair, pid, cohort)
        for clip in rated:
            digest = hashes[clip["clip_id"]]
            notes = {name: int(value) for name, value in clip["ratings"].items()}
            if feedback.setdefault(digest, notes) != notes:
                conflicts.add(digest)
    return {k: v for k, v in feedback.items() if k not in conflicts}


class CalibratedFeedback(dict):
    """Exakte Urteile und separat trainierte Prognose mit gemeinsamer Skala."""

    def __init__(self, profile, feedback=None):
        if profile["version"] not in (groove_calibration.VERSION, groove_calibration.LEGACY_VERSION):
            raise ValueError("Unbekannte Notenskala")
        rows = profile["rows"]
        groove_calibration.validate_rows(rows)
        self.legacy = profile["version"] == groove_calibration.LEGACY_VERSION
        if not self.legacy and any(not set(groove_calibration.BOUNDARIES) <= r["features"].keys() for r in rows):
            raise ValueError("Fehlende Messwerte für Einsatz, Basswechsel oder Ausstieg")
        super().__init__((row["digest"], row["notes"]) for row in rows)
        for digest, notes in (feedback or {}).items():
            if self.setdefault(digest, notes) != notes:
                raise ValueError("Widersprüchliche Noten im Profil")
        self.rows = rows

    def model_for(self, a, b):
        tracks = [fingerprint(Path(t.filePath)) for t in (a, b)]
        train = groove_calibration.independent_rows(self.rows, tracks)
        return Calibration(train, legacy=self.legacy) if train else None


def evaluate_edge(a, b, options, mutable, base, control, folder, *, feedback=None):
    records, snapshots, by_key, audio = [], [], {}, {}
    eligible = []
    model = feedback.model_for(a, b) if isinstance(feedback, CalibratedFeedback) else None
    reference_plan = plan_for(a, b, base)
    for pc in finalist_points(options, base):
        alternate = choose_swap(a, b, pc)
        fractions = (None, alternate) if alternate != .5 else (None,)
        for fraction in fractions:
            plan = plan_for(a, b, pc, fraction)
            pair_grades = {k: None if v is None else grade_from_unit(v) for k, v in pc.teilwerte}
            record = dict(plan=asdict(plan), local=pc.score, bars=pc.blend_bars,
                          pair_grades=pair_grades)
            records.append(record)
            try:
                if pc == base and fraction is None:
                    wav = control
                else:
                    wav = render(a, b, plan, folder / f"{len(records)}.wav")
                data, sr = sf.read(wav, dtype="float32", always_2d=True)
            except (BeatSyncError, TransitionLoudnessError, TransitionSourceError) as exc:
                record["rejection"] = str(exc)
                # Die 6-ms-Prüfung liegt vor dem EQ. Derselbe Schnitt kann
                # durch einen anderen Basswechsel nicht synchron werden.
                if isinstance(exc, BeatSyncError):
                    break
                continue
            is_reference = pc == base and fraction is None
            try:
                measurements = evaluate_mix(data, sr, a.bpm, 8., plan.overlap, fraction)
            except ValueError as exc:
                if is_reference:
                    raise
                record["rejection"] = str(exc)
                continue
            if is_reference:
                reference = measurements
                reference_score = joint_score(pc.score, measurements["quality"])
            robust = min(robust_score(pc.score, measurements, reference),
                         joint_score(base.score, measurements["quality"]))
            score = selection_score(robust, plan, reference_plan)
            features = feature_grades(pc.score, measurements)
            grade = grade_from_unit(score)
            record.update(metrics=measurements, feature_grades=features,
                          mix_grade=grade_from_unit(measurements["quality"]),
                          heuristic_grade=grade, robust_grade=grade_from_unit(robust),
                          raw_grade=grade_from_unit(joint_score(pc.score, measurements["quality"])))
            notes = feedback.get(fingerprint(wav)) if feedback else None
            if notes:
                grade = hearing_grade(notes)
                record.update(ratings=notes, hearing_grade=grade)
                if int(notes["gesamt_note"]) <= 2:
                    record["decision"] = "rated_weak"
                    continue
                record["decision"] = "rated"
            elif not is_reference and score <= reference_score:
                record["decision"] = "uncertain"
                continue
            else:
                record["decision"] = "reference" if is_reference else "candidate"
                if model is not None:
                    prediction = model.predict(features)
                    record.update(prediction=prediction, predicted_grade=weighted_grade(prediction))
            eligible.append((record, mutable[pc.key], plan, wav))

    # Innerhalb einer Kante nur Gleiches vergleichen. Prognosen bleiben
    # diagnostisch, bis sie unabhängigen Vergleichen standhalten.
    basis = "hearing_grade" if all("hearing_grade" in r for r, *_ in eligible) else "heuristic_grade"
    for record, source, plan, wav in eligible:
        grade = record[basis]
        record.update(selection_grade=grade, selection_basis=basis)
        # Adapter zum unveränderten 0..1-Vertrag der Playlist-Kette.
        candidate = replace(source, score=unit_from_grade(grade), rang=len(snapshots)+1, flags={
            **source.flags, "pilot_bass_fraction": plan.bass_swap_fraction, "pilot_audio": record["metrics"],
        })
        snap = CandidateSnapshot.from_pair_candidate(candidate, original_ordinal=len(snapshots))
        snapshots.append(snap)
        by_key[snap.key] = candidate
        audio[snap.key] = (plan, wav)
    return tuple(snapshots), by_key, audio, records


def compare_group(trio, context, controls, plans, destination, *, feedback=None):
    occ = occurrences(trio)
    edges, maps, _ = _rank_fixed_boundaries(occ, 2., context, {})
    base = choose_chain(edges, occ)
    if not base or [asdict(plan_for(a, b, p)) for a, b, p in zip(trio, trio[1:], base)] != plans:
        raise ValueError("Kontrollplanung hat sich geändert")
    # Erst nach Fixierung der Kontrolle die vollständige, qualifizierte Auswahl laden.
    edges, maps, _ = _rank_fixed_boundaries(occ, 2., context, {}, exhaustive=True)
    with TemporaryDirectory(dir=destination) as temp:
        evaluated = []
        for i, (a, b) in enumerate(zip(trio, trio[1:])):
            folder = Path(temp) / str(i)
            folder.mkdir()
            original = next((p for p in edges[i] if asdict(plan_for(a, b, p)) == plans[i]), None)
            if original is None:
                raise ValueError("Kontrollschnitt fehlt in der vollständigen Auswahl")
            evaluated.append(evaluate_edge(a, b, edges[i], maps[i], original, controls[i], folder,
                                           feedback=feedback))
        ranked = tuple(x[0] for x in evaluated)
        details = dict(variants=[x[3] for x in evaluated])
        if choose_chain(ranked, occ) is None:
            return dict(**details, rejected="Keine vollständige Kette", lost=True)
        result = _build_generation_result(
            run_id=occ[0].run_id, mode="Harmonic Flow", occurrences=occ, input_tracks=3,
            invalid_bpm_excluded=0, bpm_tolerance=2., context=context, choice_snapshot={},
            include_dj_notes=False, ranked_boundaries=(ranked, tuple(x[1] for x in evaluated), 0),
        )
        recommendations, paths, winners = [], [], []
        for i, boundary in enumerate(result.boundaries):
            plan, wav = evaluated[i][2][boundary.selected.key]
            rec = boundary.recommendation
            if replace(rec.plan, bass_swap_fraction=plan.bass_swap_fraction) != plan:
                raise ValueError("Plan und Renderzeitpunkte weichen ab")
            # Die Standard-GUI speichert beim Umwählen nur Punkt und Länge.
            # Der Pilot veröffentlicht dort nur den tatsächlich gehörten Plan.
            winner = replace(boundary.selected, rang=1)
            winners.append(winner)
            recommendations.append(replace(rec, plan=plan, candidates=(winner,)))
            path = destination / f"proposal-{i}.wav"
            with path.open("xb") as output:
                output.write(wav.read_bytes())
            paths.append(path.name)
        result = replace(result, recommendations=tuple(recommendations), boundaries=tuple(
            replace(b, recommendation=r, snapshots=(w,), selected=w)
            for b, r, w in zip(result.boundaries, recommendations, winners)))
        saved = destination / "pilot.hpgset"
        save_result(saved, result)
        restored = load_result(saved)
        for i, rec in enumerate(recommendations):
            if (restored.recommendations[i].plan != rec.plan
                    or restored.boundaries[i].recommendation.plan != rec.plan):
                raise ValueError("Gespeicherter Übergang weicht ab")
        return dict(**details, proposal=paths, set_hash=fingerprint(saved),
                    hashes=[fingerprint(destination / p) for p in paths],
                    selected=[asdict(r.plan) for r in recommendations])


def compare(cache, work, output, *, feedback=None):
    from tools import groove_blind
    from hpg_core import candidate_path, groove_evaluation, transition_renderer, playlist, pair_candidates
    if output.exists() or (work / "key.json").exists():
        raise FileExistsError("Testsatz oder Schlüssel existiert bereits")
    cohort = json.loads((work / "cohort.json").read_text(encoding="utf-8"))
    if fingerprint(cache) != cohort["cache"]:
        raise ValueError("Analyse-Cache hat sich geändert")
    inputs = [feedback, getattr(feedback, "rows", None)]
    version = hashlib.sha256((json.dumps(inputs, sort_keys=True) + "".join(fingerprint(Path(p)) for p in (
        groove_calibration.__file__, rating_scale.__file__,
        work / "cohort.json", __file__, groove_evaluation.__file__, transition_renderer.__file__,
        playlist.__file__, pair_candidates.__file__, candidate_path.__file__,
        groove_blind.__file__))).encode()).hexdigest()
    run = work / version[:16]
    run.mkdir(exist_ok=True)
    tracks = {t.filePath: t for t in pool_for(cache)}
    groups = []
    start = time.monotonic()
    for item in cohort["groups"]:
        pid = item["id"]
        if (not pid.isdecimal() or len(item["tracks"]) != 3 or len(item["baseline"]) != 2
                or any(Path(p).name != p or not p.endswith(".wav") or (work/p).is_symlink()
                       for p in item["baseline"])):
            raise ValueError("Ungültige Gruppendaten")
        trio = tuple(tracks[k] for k in item["tracks"])
        for t, stamp in zip(trio, item["sources"], strict=True):
            stat = Path(t.filePath).stat()
            if [stat.st_size, stat.st_mtime_ns] != stamp:
                raise ValueError("Quelle geändert")
        controls = [work / name for name in item["baseline"]]
        if [fingerprint(p) for p in controls] != item["hashes"]:
            raise ValueError("Kontrollclips verändert")
        destination = run / pid
        report = destination / "report.json"
        if report.exists():
            info = json.loads(report.read_text(encoding="utf-8"))
        else:
            with TemporaryDirectory(dir=run) as staging:
                ready = Path(staging) / pid
                ready.mkdir()
                info = compare_group(trio, cohort["context"], controls, item["plans"], ready,
                                     feedback=feedback)
                info.update(version=version, id=pid)
                write_new(ready / "report.json", info)
                ready.rename(destination)
        if info.get("version") != version or info.get("id") != pid:
            raise ValueError("Fremder Vergleichsbericht")
        if "rejected" in info:
            groups.append(dict(id=pid, rejected=info["rejected"], lost=True))
        else:
            if info["proposal"] != ["proposal-0.wav", "proposal-1.wav"]:
                raise ValueError("Fremde Vergleichsdatei")
            proposal = [destination / name for name in info["proposal"]]
            saved = destination / "pilot.hpgset"
            if (any(p.is_symlink() for p in [saved, *proposal]) or
                    fingerprint(saved) != info["set_hash"]):
                raise ValueError("Vergleichsplan verändert")
            if [fingerprint(p) for p in proposal] != info["hashes"]:
                raise ValueError("Vergleichsclips verändert")
            groups.append(dict(id=pid, baseline=controls, proposal=proposal))
        print("Vergleich", pid, round(time.monotonic()-start, 1), flush=True)
    print("Version", version, flush=True)
    print(groove_blind.publish(groups, output, work / "key.json", personalized=bool(feedback)), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["prepare", "compare"])
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--ratings", type=Path)
    parser.add_argument("--ratings-key", type=Path)
    parser.add_argument("--legacy-run", type=Path)
    parser.add_argument("--calibration", type=Path, help="Profil aus tools.calibrate_groove")
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--seed", type=int, default=20261217)
    args = parser.parse_args()
    if args.calibration and args.stage != "compare":
        parser.error("--calibration gehört zu compare")
    if bool(args.ratings) != bool(args.ratings_key) or (
        (args.ratings or args.legacy_run) and (not args.ratings or args.stage != "compare")
    ):
        parser.error("--ratings und --ratings-key gehören zusammen und nur zu compare")
    if args.stage == "prepare":
        if args.count < 1:
            parser.error("--count muss positiv sein")
        prepare(args.cache, args.work, args.count, args.seed)
    elif args.output:
        feedback = load_feedback(args.ratings, args.ratings_key, args.legacy_run) if args.ratings else None
        if args.ratings and not feedback:
            parser.error("Keine eindeutigen vollständigen Einzelnoten")
        profile = args.calibration or args.work / "calibration-v3.json"
        if not args.calibration and not profile.exists():
            profile = args.work / "calibration.json"
        if args.calibration or profile.exists():
            feedback = CalibratedFeedback(json.loads(profile.read_text(encoding="utf-8")), feedback)
        compare(args.cache, args.work, args.output, feedback=feedback)
    else:
        parser.error("--output fehlt")


if __name__ == "__main__":
    main()
