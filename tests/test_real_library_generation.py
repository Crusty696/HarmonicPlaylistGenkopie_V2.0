"""Opt-in real-library verification of the application worker; no GUI or analysis."""
import json
import os
from pathlib import Path
import sqlite3
import time

import pytest

from hpg_core import caching, playlist
from hpg_core.app_workers import PlaylistGenerationWorker
from hpg_core.verified_playlist import transitions_fit


pytestmark = pytest.mark.skipif(os.environ.get('HPG_REAL_LIBRARY_CHECK') != '1',
                                reason='Explicit real-cache check required')


@pytest.fixture(scope='module')
def real_library():
    # The test cache is deliberately bypassed for this read-only source snapshot.
    cache_path = os.environ['HPG_REAL_LIBRARY_CACHE']
    tracks = []
    manifest = json.loads(Path(os.environ['HPG_REAL_LIBRARY_MANIFEST']).read_text(encoding='utf8'))
    assert Path(manifest['cache']).resolve() == Path(cache_path).resolve()
    with sqlite3.connect(Path(cache_path).as_uri() + '?mode=ro', uri=True) as connection:
        for entry in manifest['entries']:
            row = connection.execute("SELECT data FROM cache WHERE key=? AND version=?",
                                     (entry['key'], caching.CACHE_VERSION)).fetchone()
            assert row is not None, entry['path']
            data = json.loads(row[0])
            assert Path(data['filePath']) == Path(entry['path'])
            assert caching.generate_cache_key(entry['path'], data['rekordbox_signature']) == entry['key']
            tracks.append(caching.dict_to_track(data))
    assert len(set(t.track_id for t in tracks)) == len(manifest['entries'])
    assert len(tracks) > 25
    return tracks


def _audit_mix_window(track, lo, hi):
    # Eigenständiger Nachweis anhand der gespeicherten Zeitabschnitte.
    slices = [dict(label=s['label'], start=s['start_time'], end=s['end_time'])
              for s in track.sections if s['start_time'] < hi and s['end_time'] > lo]
    cursor = lo
    for segment in slices:
        assert segment['label'] in {'build', 'breakdown', 'drop', 'main'}
        assert segment['start'] <= cursor < segment['end']
        cursor = segment['end']
    assert cursor >= hi
    cursor = lo
    for window in sorted(track.analysis_coverage, key=lambda w: w['start']):
        if window['end'] <= cursor:
            continue
        assert window['start'] <= cursor
        cursor = window['end']
        if cursor >= hi:
            break
    assert cursor >= hi
    return dict(path=track.filePath, source_window=[lo, hi], sections=slices)


def _audit_set(result):
    from hpg_core.transition_renderer import _half_double_relation
    rows = []
    for a, b, rec in zip(result.tracks, result.tracks[1:], result.recommendations):
        plan = rec.plan
        relation = _half_double_relation(a.bpm, b.bpm)
        target = b.bpm * 2 if relation == 'half' else b.bpm / 2 if relation == 'double' else b.bpm
        rate = max(.92, min(1.08, a.bpm / target)) if abs(a.bpm - b.bpm) > .05 else 1.
        lead = max(240./a.bpm, 240./b.bpm)
        rows.append(dict(overlap=plan.overlap, mix_in=plan.mix_in_b,
            mix_out=plan.mix_out_a, bpm_a=a.bpm, bpm_b=b.bpm,
            a=_audit_mix_window(a, plan.mix_out_a, plan.mix_out_a + plan.overlap),
            b=_audit_mix_window(b, max(0., plan.mix_in_b-lead),
                                plan.mix_in_b+(plan.overlap+30./a.bpm+.001)*rate)))
    return rows


@pytest.mark.parametrize('mode', tuple(playlist.STRATEGIES))
def test_real_application_worker_25_from_full_library(real_library, mode, monkeypatch):
    # Reproduzierbarer Vergleich alt/neu: gleicher Startpool statt SystemRandom.
    import random
    seed = int(os.environ.get('HPG_REAL_LIBRARY_SEED', '0'))
    monkeypatch.setattr('hpg_core.playlist_selection.random.SystemRandom', lambda: random.Random(seed))
    started = time.monotonic()
    worker = PlaylistGenerationWorker(real_library, mode=mode, bpm_tolerance=2.,
        advanced_params={}, scoring_context=playlist.resolve_run_scoring_context(mode, {}),
        candidate_choice_snapshot={}, selection_length=25, verify_audio=True)
    results, errors, events = [], [], []
    worker.generation_done.connect(results.append)
    worker.generation_failed.connect(errors.append)
    worker.selection_progress.connect(lambda size, track: events.append((time.monotonic()-started, size)))
    worker.run()
    elapsed = round(time.monotonic() - started, 3)
    report = dict(mode=mode, seed=seed, library_tracks=len(real_library), seconds=elapsed,
                  errors=errors, events=events, tracks=[t.filePath for t in results[0].tracks] if results else [],
                  planned=results[0].path_stats.planned if results else 0, successful=bool(results and transitions_fit(results[0])))
    if results and report['successful']:
        report['verified_source_windows'] = _audit_set(results[0])
        assert len(report['verified_source_windows']) == 24
    output = Path(os.environ.get('HPG_REAL_LIBRARY_REPORT', 'validation/real-library-application-worker'))
    output.mkdir(parents=True, exist_ok=True)
    (output / f'{mode}.json').write_text(json.dumps(report, indent=2), encoding='utf8')
    assert not errors, errors
    assert results and transitions_fit(results[0])
    assert len(results[0].tracks) == 25
    assert worker.selection_report.eligible == len(playlist_selection_eligible(real_library))
    assert any(size == 25 for _, size in events)


def playlist_selection_eligible(tracks):
    from hpg_core.playlist_selection import _eligible_unique
    return _eligible_unique(tracks)
