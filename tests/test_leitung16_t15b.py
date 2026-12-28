"""Quellausfälle zwischen Vorprüfung und geprüfter Kette im echten Worker."""
from contextlib import nullcontext
from pathlib import Path

import pytest

from hpg_core import verified_playlist as verified
from hpg_core.app_workers import PlaylistGenerationWorker
from hpg_core.playlist_selection import empty_history
from hpg_core.transition_renderer import TransitionSourceError
from tests.fixtures.track_factories import make_track


def _run(tmp_path, monkeypatch, *, early=False, invalid=False, late=1,
         length=0, keep_all=False, ambiguous=False):
    def track(name, bpm=126., present=True):
        path = tmp_path / f"{name}.wav"
        if present:
            path.touch()
        return make_track(filePath=str(path), fileName=path.name, title=name, artist=f"DJ {name}", bpm=bpm)

    tracks = [track(name) for name in ("Alpha", "Bravo", "Charlie", "Delta")]
    if length:
        tracks[2].keyNote, tracks[2].camelotCode = "E", "9A"
    if early:
        tracks.append(track("Missing", present=False))
    if invalid:
        tracks.append(track("Invalid", bpm=0.))
    failures = []

    def render(renderer, clip, plan, a, b):
        if len(failures) < late:
            assert Path(a.filePath).is_file()
            failures.append(a.filePath)
            if ambiguous:
                raise TransitionSourceError("Quelle geändert")
            raise TransitionSourceError(f"Konnte Datei nicht laden: {a.filePath!r} — defekt")
        return True, {}

    monkeypatch.setattr(verified, "_render_session", lambda *_: nullcontext(None))
    monkeypatch.setattr(verified, "_render_with_evidence", render)
    worker = PlaylistGenerationWorker(
        tracks, mode="Harmonic Flow", bpm_tolerance=2., advanced_params={},
        scoring_context={}, candidate_choice_snapshot={}, verify_audio=True,
        selection_length=length, selection_history=empty_history(), keep_all=keep_all,
    )
    results, errors = [], []
    worker.generation_done.connect(results.append)
    worker.generation_failed.connect(errors.append)
    worker.run()
    assert len(set(failures)) == late, (errors, failures)
    if keep_all:
        assert not results and len(errors) == 1 and failures[0] in errors[0]
    else:
        assert not errors and len(results) == 1, errors
        paths = [t.filePath for t in results[0].tracks]
        assert len(paths) == (length or (4 if ambiguous else 4 - late))
        if not ambiguous:
            assert set(paths).isdisjoint(failures)
    return worker


@pytest.mark.parametrize("early,invalid,late", [
    (False, False, 1), (True, True, 2), (True, True, 0), (False, True, 0),
])
def test_all_reports_late_sources_separately_from_invalid_bpm(
        tmp_path, monkeypatch, early, invalid, late):
    worker = _run(tmp_path, monkeypatch, early=early, invalid=invalid, late=late)
    assert worker.invalid_bpm_excluded == int(invalid)
    assert worker.missing_source_excluded == int(early) + late


@pytest.mark.parametrize("options", [{"length": 3}, {"keep_all": True}, {"ambiguous": True}])
def test_replacement_abort_and_pair_retry_are_not_all_source_losses(tmp_path, monkeypatch, options):
    worker = _run(tmp_path, monkeypatch, **options)
    assert worker.missing_source_excluded == worker.invalid_bpm_excluded == 0
