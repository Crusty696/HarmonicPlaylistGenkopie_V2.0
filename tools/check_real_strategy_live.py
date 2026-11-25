"""Exercise playlist creation using the entire valid, source-bound cache library."""
import argparse
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--count', type=int, default=4)
    parser.add_argument('--timeout', type=float, default=120.)
    parser.add_argument('--strategy')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    from hpg_core import caching, playlist
    from hpg_core.app_workers import PlaylistGenerationWorker
    from hpg_core.verified_playlist import transitions_fit
    logging.basicConfig(level=logging.WARNING)
    started = time.monotonic()
    with sqlite3.connect(Path(caching.CACHE_FILE).as_uri() + '?mode=ro', uri=True) as conn:
        rows = conn.execute("SELECT key, data FROM cache WHERE key <> 'version'").fetchall()
    candidates = []
    for key, raw in rows:
        data = json.loads(raw)
        if (Path(data['filePath']).is_file()
                and caching.generate_cache_key(data['filePath'], data['rekordbox_signature']) == key):
            candidates.append(caching.dict_to_track(data))
    if not 1 <= args.count <= len(candidates):
        raise ValueError(f'Requested {args.count} tracks; {len(candidates)} matching cached tracks available')
    tracks = candidates
    print(f'Using entire valid cache library: {len(tracks)} tracks; playlist length {args.count}', flush=True)

    def source_state(track):
        path = Path(track.filePath)
        stat = path.stat()
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        return dict(path=str(path), size=stat.st_size, mtime_ns=stat.st_mtime_ns, sha256=digest)

    before = [source_state(t) for t in tracks]
    (args.output / 'cohort.json').write_text(json.dumps(before, indent=2), encoding='utf8')
    report = dict(cache=caching.CACHE_FILE, cohort=before, count=args.count,
                  timeout_seconds=args.timeout, verify_audio=True,
                  preparation_seconds=time.monotonic()-started,
                  strategies=[])
    modes = [args.strategy] if args.strategy else list(playlist.STRATEGIES)
    if any(mode not in playlist.STRATEGIES for mode in modes):
        raise ValueError('Unknown strategy')
    for mode in modes:
        begin = time.monotonic()
        events, results, errors = [], [], []
        worker = PlaylistGenerationWorker(tracks, mode=mode, bpm_tolerance=2., selection_length=args.count,
            advanced_params={}, scoring_context=playlist.resolve_run_scoring_context(mode, {}),
            candidate_choice_snapshot={}, verify_audio=True)
        # Bound an unsuccessful search without changing scores or candidate gates.
        worker.isInterruptionRequested = lambda: time.monotonic() - begin > args.timeout
        last_print = [0.]
        def progress(size, track):
            event = dict(seconds=round(time.monotonic()-begin, 4), size=size,
                         path=track.filePath if track is not None else None)
            events.append(event)
            if (size in (1, 5, 10, 15, 20, args.count)
                    and (not last_print[0] or event['seconds'] - last_print[0] >= 2.)):
                print(f'{mode}: {size}/{args.count} at {event["seconds"]:.1f}s', flush=True)
                last_print[0] = event['seconds']
        worker.selection_progress.connect(progress)
        worker.generation_done.connect(results.append)
        worker.generation_failed.connect(errors.append)
        worker.run()
        row = dict(mode=mode, library_count=len(tracks), seconds=round(time.monotonic()-begin, 3), errors=errors,
                   events=events, successful=False, timed_out=not results and not errors,
                   max_visible=max((e['size'] for e in events), default=0))
        if results:
            result = results[0]
            row.update(successful=transitions_fit(result), planned=result.path_stats.planned,
                       tracks=[t.filePath for t in result.tracks], quality=result.quality_dict())
            # Persist the actual plans for the subsequent native GUI check.
            from hpg_core.saved_set import save_result
            save_result(args.output / (mode + '.hpgset'), result)
        report['strategies'].append(row)
        (args.output / 'report.json').write_text(json.dumps(report, indent=2), encoding='utf8')
        print(mode, 'OK' if row['successful'] else 'FAILED', row['seconds'], 'seconds', flush=True)
    report['sources_unchanged'] = before == [source_state(t) for t in tracks]
    (args.output / 'report.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    return 0 if report['sources_unchanged'] and all(r['successful'] for r in report['strategies']) else 1


if __name__ == '__main__':
    raise SystemExit(main())
