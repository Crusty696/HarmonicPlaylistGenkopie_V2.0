"""Fehlende lokale Sektionswerte in einer HPG-Cachekopie nachmessen.

python tools/repair_section_features.py --cache kopie.db --limit 3
Schreiben nur mit --write. Vorhandene Felder bleiben standardmaessig erhalten.
--replace-tail-fallbacks ersetzt zusaetzlich die fuenf alten Trackmittel, nur
wenn sie zusammen im Fast-Path-Endfenster stehen und beide Basswerte fehlen.
Diese Option bei Bedarf bereits beim ersten Schreibdurchgang benutzen.
"""
import argparse
from contextlib import closing
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import soundfile as sf

from hpg_core import analysis, caching
from hpg_core.ai_models.native_audio_reader import _audio_source

SR = 22050
BANDS = {"avg_bass", "avg_mids", "avg_highs", "percussive_ratio", "spectral_flatness"}
BASS = {"sub_energy", "bass_punch"}


def _read_window(path, start, duration):
    if Path(path).suffix.lower() not in analysis.SUPPORTED_AUDIO_EXTENSIONS:
        raise ValueError("Nicht unterstuetzte Audioquelle")
    path = str(_audio_source(path))
    if Path(path).suffix.lower() != ".mp3":
        return analysis._load_analysis_audio(path, offset=start, duration=duration, sr=SR)[0]
    # Der normale MP3-Reader zaehlt vor jedem ersten Seek die gesamte Datei.
    # Hier belegt der aktuelle Cache-Key die bereits gemessene Laenge.
    import soxr
    with sf.SoundFile(path) as source:
        rate = source.samplerate
        if not 0 < rate <= 384000 or source.channels not in (1, 2) or source.frames < 1:
            raise ValueError("Ungueltige MP3-Dimensionen")
        if source.seek(round(start * rate)) != round(start * rate):
            raise ValueError("MP3-Fenster nicht erreichbar")
        frames = math.ceil(duration * rate)
        audio = source.read(frames, dtype="float32", always_2d=True)
    if len(audio) < frames - 1 or not np.isfinite(audio).all():
        raise ValueError("MP3-Fenster unvollstaendig")
    if rate != 44100:
        audio = soxr.resample(audio, rate, 44100, quality="HQ")
    mono = audio.mean(axis=1, dtype=np.float32)
    return analysis.librosa.resample(
        mono, orig_sr=44100, target_sr=SR, res_type="soxr_hq"
    )[:round(duration * SR)]


def _pending(row, window, replace_tail_fallbacks=False):
    for section in row["sections"]:
        if section["label"] == "unanalysed" or section.get("analysis_status") == "unanalysed":
            continue
        start = round((section["start_time"] - window["start"]) * SR)
        end = round((section["end_time"] - window["start"]) * SR)
        if start < 0 or end > round((window["end"] - window["start"]) * SR):
            continue
        length = end - start
        if length <= SR:
            continue
        fields = BANDS | BASS if length >= analysis.BASS_KENNWERTE_MIN_SEC * SR else BANDS
        missing = fields.difference(section)
        if (replace_tail_fallbacks and missing == BASS
                and row["analysis_mode"] == "rekordbox_fast_tail"
                and window["start"] > 0
                and all(name in row and row[name] == section[name] for name in BANDS)):
            missing |= BANDS
        if missing:
            yield section, missing


def repair_sections(row, *, replace_tail_fallbacks=False):
    """Nur betroffene Analysefenster laden. HPSS braucht den Fensterkontext."""
    changed = 0
    for window in row["analysis_coverage"]:
        pending = list(_pending(row, window, replace_tail_fallbacks))
        if not pending:
            continue
        offset = window["start"]
        end = window["end"]
        if offset > 0 and abs(end - row["duration"]) <= 1 / SR:
            end = row["duration"]
        audio = _read_window(row["filePath"], offset, end - offset)
        cache = analysis.FeatureCache(audio, SR)
        for section, missing in pending:
            segment, _, samples = analysis._section_audio_slice(section, [(offset, audio, cache)], SR)
            if not len(segment):
                raise ValueError("Sektion ausserhalb des decodierten Fensters")
            if missing <= BASS:
                sub, punch = analysis.bass_kennwerte(segment, SR)
                values = dict(sub_energy=sub, bass_punch=punch)
            else:
                values = analysis._section_features(segment, SR, cache, samples)
            section.update({name: float(values[name]) for name in missing})
            changed += 1
    return changed


def _current(row, path, key):
    return (row["filePath"] == path and os.path.isfile(path)
            and 0 < os.path.getsize(path) <= analysis.SECURITY_MAX_FILE_SIZE
            and 0 < row["duration"] <= analysis.SECURITY_MAX_TRACK_DURATION
            and caching.generate_cache_key(path, row["rekordbox_signature"]) == key)


def _signature_matches(importer, path, row, core):
    signature = importer.get_track_signature(path) or ""
    return row["rekordbox_signature"] == f"{signature}|neural:{core}"


def run(database, *, write=False, limit=None, replace_tail_fallbacks=False):
    database = Path(database).resolve(strict=True)
    if write:
        protected = {Path(caching._default_cache_file()), Path(caching.CACHE_FILE)}
        if os.environ.get("LOCALAPPDATA"):
            protected.add(Path(os.environ["LOCALAPPDATA"]) / "HPG" / f"hpg_cache_v{caching.CACHE_VERSION}.db")
        if any(p.exists() and database.samefile(p) for p in protected):
            raise ValueError("Schreiben nur in eine separate Cachekopie erlaubt")
    mode = "rw" if write else "ro"
    # Ein Dateischluessel allein kann auch zu frueheren Modellstaenden passen.
    core = analysis.cue_service.core_fingerprint()
    importer = analysis.get_rekordbox_importer()
    changed = sections = errors = skipped = 0
    elapsed = 0.0
    with closing(sqlite3.connect(database.as_uri() + "?mode=" + mode, uri=True)) as db:
        last = 0
        while limit is None or changed < limit:
            item = db.execute(
                "SELECT rowid,key,filepath,data FROM cache WHERE rowid>? AND version=? "
                "AND key!='version' ORDER BY rowid LIMIT 1", (last, caching.CACHE_VERSION)
            ).fetchone()
            if item is None:
                break
            last, key, path, raw = item
            try:
                row = json.loads(raw)
                if not isinstance(row, dict):
                    raise ValueError("Cachezeile ist kein Objekt")
                if not _current(row, path, key):
                    continue
                if not any(next(_pending(row, w), None) for w in row["analysis_coverage"]):
                    continue
                if (not row["rekordbox_signature"].endswith("|neural:" + core)
                        or not _signature_matches(importer, path, row, core)):
                    skipped += 1
                    continue
                start = time.perf_counter()
                caching.dict_to_track(row, check_feature_producer=False)
                count = repair_sections(row, replace_tail_fallbacks=replace_tail_fallbacks)
                caching.dict_to_track(row, check_feature_producer=False)
                updated = json.dumps(row, ensure_ascii=False, allow_nan=False)
                if not _current(row, path, key) or not _signature_matches(importer, path, row, core):
                    raise ValueError("Quelldatei geaendert")
                if write:
                    with db:
                        result = db.execute(
                            "UPDATE cache SET data=? WHERE key=? AND filepath=? AND version=? AND data=?",
                            (updated, key, path, caching.CACHE_VERSION, raw))
                        if result.rowcount != 1:
                            raise ValueError("Cachezeile zwischenzeitlich geaendert")
                seconds = time.perf_counter() - start
                elapsed += seconds
                sections += count
                changed += 1
                print(f"rowid={last} sections={count} seconds={seconds:.3f}", flush=True)
            except (OSError, ValueError, RuntimeError, TypeError, KeyError, OverflowError, sqlite3.Error) as exc:
                errors += 1
                print(f"rowid={last} {type(exc).__name__}: {exc}", file=sys.stderr)
    print(f"mode={mode} rows={changed} sections={sections} errors={errors} stale={skipped} seconds={elapsed:.3f}")
    return 1 if errors else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--replace-tail-fallbacks", action="store_true",
                        help="Eindeutige Trackmittel im Endfenster lokal nachmessen")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit muss positiv sein")
    if args.write and not args.cache:
        parser.error("--write erfordert --cache mit einer separaten Kopie")
    try:
        return run(args.cache or caching.CACHE_FILE, write=args.write, limit=args.limit,
                   replace_tail_fallbacks=args.replace_tail_fallbacks)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
