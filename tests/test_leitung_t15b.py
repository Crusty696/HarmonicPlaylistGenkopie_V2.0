"""Worker-Verträge mit synthetischen Pfaden und kontrollierten Pool-Antworten."""
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hpg_core import playlist, verified_playlist
from hpg_core.app_workers import AnalysisWorker, PlaylistGenerationWorker


def _track(path, mode="librosa_full_or_tail"):
    return SimpleNamespace(filePath=str(path), analysis_mode=mode, analysis_origin="cache")


def _analyse(tmp_path, results, *, cancel=None, policy="reuse"):
    worker = AnalysisWorker(str(tmp_path), cache_policy=policy)
    events = []
    worker.analysis_issues.connect(lambda issues: events.append(
        [(issue.code, issue.path) for issue in issues]))
    worker.analysis_done.connect(lambda tracks, quality: events.append(tracks))

    def analyze_files(paths, **kwargs):
        if cancel == "pool":
            worker.request_cancel()
        return results

    def filter_tracks(tracks):
        if cancel == "filter":
            worker.request_cancel()
        return [t for t in tracks if not t.filePath.endswith("long.wav")]

    worker._create_analyzer = lambda: SimpleNamespace(analyze_files=analyze_files)
    worker._filter_tracks = filter_tracks
    worker.run()
    return events


def test_missing_before_filters_despite_duplicate_result(tmp_path):
    valid, missing, broken, long = [tmp_path / f"{name}.wav"
                                    for name in ("valid", "missing", "broken", "long")]
    for path in (valid, missing, broken, long):
        path.touch()
    track = _track(valid)
    issues, tracks = _analyse(tmp_path, [track, track, _track(broken, "bad"), _track(long)])
    assert sorted(issues) == sorted([
        ("analysis_result_missing", str(missing)),
        ("invalid_analysis_mode", str(broken)),
        ("resource_limit_excluded", str(long)),
    ])
    assert tracks == [track, track]


@pytest.mark.parametrize("policy", ["only", "fresh", "reuse"])
def test_empty_pool_reports_every_path(tmp_path, policy):
    paths = [tmp_path / name for name in ("a.wav", "b.wav")]
    for path in paths:
        path.touch()
    issues, tracks = _analyse(tmp_path, [], policy=policy)
    assert sorted(issues) == [("analysis_result_missing", str(path)) for path in paths]
    assert tracks == []


def test_alias_matches_original_request(tmp_path, monkeypatch):
    source = tmp_path / "original.wav"
    source.touch()
    alias = tmp_path / "alias.wav"
    realpath = os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda path, **kw:
                        realpath(source if str(path) == str(alias) else path, **kw))
    track = _track(alias)
    assert _analyse(tmp_path, [track]) == [[], [track]]


@pytest.mark.parametrize("stage", ["pool", "filter"])
def test_cancel_does_not_report_missing(tmp_path, stage):
    (tmp_path / "a.wav").touch()
    (tmp_path / "b.wav").touch()
    assert _analyse(tmp_path, [_track(tmp_path / "a.wav")], cancel=stage) == [[]]


@pytest.mark.parametrize("mode", ["Warm-Up", "Cool-Down"])
@pytest.mark.parametrize("verify", [False, True])
@pytest.mark.parametrize("wrong", [True, False])
def test_all_checks_direction(tmp_path, monkeypatch, mode, verify, wrong):
    ordered = []
    for bpm in sorted((120, 122), reverse=mode == "Cool-Down"):
        path = tmp_path / f"{bpm}.wav"
        path.touch()
        ordered.append(SimpleNamespace(bpm=bpm, filePath=str(path), beatgrid_status="unknown"))
    proposed = ordered[::-1] if wrong else ordered
    result = SimpleNamespace(tracks=ordered)
    search = Mock(return_value=result)
    monkeypatch.setattr(playlist, "_complete_run_scoring_context", lambda *args: {})
    monkeypatch.setattr(playlist, "generate_playlist_result",
                        lambda *args, **kwargs: SimpleNamespace(tracks=proposed))
    monkeypatch.setattr(verified_playlist, "transitions_fit", lambda result: True)
    monkeypatch.setattr(verified_playlist, "generate_verified_set", search)
    worker = PlaylistGenerationWorker(
        ordered, mode=mode, bpm_tolerance=5, advanced_params={}, scoring_context={},
        candidate_choice_snapshot={}, selection_length=0, verify_audio=verify,
    )
    errors, done = [], []
    worker.generation_failed.connect(errors.append)
    worker.generation_done.connect(done.append)
    worker.run()
    assert not errors
    assert done == [result]
    if wrong or verify:
        search.assert_called_once()
        assert search.call_args.kwargs["render_audio"] is verify
        assert search.call_args.kwargs["mode"] == mode
    else:
        search.assert_not_called()


def test_scan_prunes_junction_cycle_before_descent(tmp_path, monkeypatch):
    """Endlicher Walk mit Rückverweis auf den Scanroot und internem Alias."""
    root = str(tmp_path)
    child = str(tmp_path / "child")
    back = str(tmp_path / "child" / "back")
    alias = str(tmp_path / "child" / "alias")
    sibling = str(tmp_path / "sibling")
    realpath = os.path.realpath
    visited, requested = [], []

    def resolve(path, **kwargs):
        for link, target in ((back, root), (alias, sibling)):
            if path == link or str(path).startswith(link + os.sep):
                return realpath(target + str(path)[len(link):], **kwargs)
        return realpath(path, **kwargs)

    def walk(folder, *, onerror):
        directories = ["child", "sibling"]
        yield folder, directories, ["root.wav"]
        if "child" in directories:
            links = ["back", "alias"]
            yield child, links, ["child.wav"]
            if "back" in links:
                visited.append(back)
                yield back, ["child", "sibling"], ["root.wav"]
            if "alias" in links:
                visited.append(alias)
                yield alias, [], ["other.wav"]
        if "sibling" in directories:
            yield sibling, [], ["other.wav"]

    def analyze(paths, **kwargs):
        requested.extend(paths)
        return [_track(path) for path in paths]

    monkeypatch.setattr(os, "walk", walk)
    monkeypatch.setattr(os.path, "isjunction", lambda path: path in (back, alias))
    monkeypatch.setattr(os.path, "realpath", resolve)
    worker = AnalysisWorker(root, cache_policy="only")
    worker._create_analyzer = lambda: SimpleNamespace(analyze_files=analyze)
    worker._filter_tracks = lambda tracks: tracks
    worker.run()
    assert visited == [alias]
    assert requested == [os.path.join(root, "root.wav"), os.path.join(child, "child.wav"),
                         os.path.join(alias, "other.wav")]
    assert worker.scan_count == worker.cache_hits == 3
