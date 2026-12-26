from dataclasses import replace
from types import SimpleNamespace

import pytest

from hpg_core import hearing_jobs, hearing_managed, hearing_playback
from hpg_core.hearing_discovery import discover_sets
from hpg_core.hearing_panel import HearingRatingDialog
from hpg_core.hearing_ratings import load_session, save_rating
from hpg_core.hearing_workflow import (
    CancellationToken, HearingCancelledError, HearingOperationError, create_set,
)
from tests.hearing_e2e_fixtures import producer_fixture
from tests.test_hearing_workflow import config_fixture
from tools import audit_candidate_set as audit, rate_transitions as rt


def test_collection_reuses_cache(monkeypatch):
    from hpg_core import hearing_collection, hearing_cohorts
    monkeypatch.setattr(hearing_jobs, "frozen_cohort_index", lambda index: index)
    monkeypatch.setattr(hearing_cohorts, "select_cohort", lambda *a, **kw:
                        SimpleNamespace(paths=["a", "b"], shortfall=0))
    policies = []

    def analyze(*args, **kw):
        policies.append(kw["cache_policy"])
        return SimpleNamespace(complete=True, track_snapshots=("a", "b"),
                               analysis_origin="cache", analysis_origins=(("a", "cache"), ("b", "cache")))

    monkeypatch.setattr(hearing_collection, "analyze_cohort", analyze)
    worker = hearing_jobs.HearingCohortWorker(None, 2, 1, 1, "einzel")
    results = []
    worker.completed.connect(results.append)
    worker.run()
    assert policies == ["reuse"]
    assert results[0]["ok"]


def test_cohort_failure_names_source(monkeypatch):
    from hpg_core import hearing_collection, hearing_cohorts
    monkeypatch.setattr(hearing_jobs, "frozen_cohort_index", lambda index: index)
    monkeypatch.setattr(hearing_cohorts, "select_cohort", lambda *a, **kw:
                        SimpleNamespace(paths=["a", "b"], shortfall=0))
    issue = hearing_collection.CohortAnalysisIssue("b.mp3", "analysis_result_missing")
    monkeypatch.setattr(hearing_collection, "analyze_cohort", lambda *a, **kw:
                        SimpleNamespace(complete=False, issues=(issue,)))
    worker = hearing_jobs.HearingCohortWorker(None, 2, 1, 1, "einzel")
    results = []
    worker.completed.connect(results.append)
    worker.run()
    assert not results[0]["ok"]
    assert "b.mp3" in results[0]["output"] and "Analyseergebnis fehlt" in results[0]["output"]


def test_cancel_apply_is_no_warning():
    worker = hearing_jobs.HearingApplyWorker({})
    results = []
    worker.completed.connect(results.append)
    assert worker.request_cancel()
    worker.run()
    assert not results[0]["ok"] and results[0].get("cancelled")


def test_parallel_search_finishes_in_order(tmp_path):
    config, _, _ = producer_fixture(tmp_path, count=2)
    events = []
    result = create_set(replace(config, workers=2), progress=events.append)
    assert [event.completed for event in events if event.phase == "Paarsuche"] == list(range(5))
    assert result.pair_count == 2


def test_managed_discovery(config_fixture, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    config = hearing_managed.managed_config(config_fixture.source_roots[0], mode="einzel", count=1)
    create_set(replace(config_fixture, output_dir=config.output_dir))
    summaries = discover_sets(hearing_managed.managed_root())
    assert [(s.path, s.total) for s in summaries] == [(config.output_dir, 1)]


def test_discovery_unavailable_managed_root(config_fixture, tmp_path, monkeypatch):
    create_set(config_fixture)

    def unavailable():
        raise OSError("LOCALAPPDATA nicht erreichbar")

    monkeypatch.setattr(hearing_managed, "managed_root", unavailable)
    assert [s.path for s in discover_sets(tmp_path)] == [config_fixture.output_dir]


@pytest.mark.parametrize("short_reserve", [True, False])
def test_single_crossfade_reserve_only(tmp_path, monkeypatch, short_reserve):
    config, _, _ = producer_fixture(tmp_path, count=2)
    config = replace(config, mode="einzel", count=1, tracks_once=False, max_versions_per_pair=5)
    original = rt.crossfade_reserve
    attempts, checked = [], []

    def reserve(*args):
        attempts.append(args)
        if len(attempts) == 1:
            if not short_reserve:
                raise ValueError("Ungültige Plandaten")
            return 0., 0.
        return original(*args)

    def preflight(spec, sources):
        checked.append(spec)
        return True

    monkeypatch.setattr(rt, "crossfade_reserve", reserve)
    if short_reserve:
        result = create_set(config, preflight=preflight)
        assert result.clip_count == len(checked) == 1
        assert len(attempts) == 2
    else:
        with pytest.raises(HearingOperationError, match="Ungültige Plandaten"):
            create_set(config, preflight=preflight)
        assert len(attempts) == 1 and not checked
        assert not config.output_dir.exists()


def test_single_reserve(tmp_path):
    config, _, _ = producer_fixture(tmp_path, count=2)
    calls = []

    def check(spec, sources):
        calls.append(spec)
        return len(calls) > 1

    result = create_set(replace(config, mode="einzel", count=1, tracks_once=False,
                                max_versions_per_pair=5), preflight=check)
    assert result.clip_count == 1 and len(calls) == 2
    assert calls[0] != calls[1]


def test_dramaturgie_reserve(tmp_path, monkeypatch):
    from tests.test_hearing_producer_sink import _source_service_config
    config = _source_service_config(monkeypatch, tmp_path, "dramaturgie")
    calls = []

    def check(spec, sources):
        calls.append(spec)
        return len(calls) > 1

    result = create_set(config, preflight=check)
    assert len(calls) == result.clip_count + 1


@pytest.mark.parametrize("mode", ["einzel", "kandidaten"])
def test_partial_count_report(tmp_path, mode):
    config, _, _ = producer_fixture(tmp_path, count=1)
    with pytest.raises(HearingOperationError, match="1 von 3"):
        create_set(replace(config, mode=mode, count=3, tracks_once=False, max_versions_per_pair=5))
    assert not config.output_dir.exists()


@pytest.mark.parametrize("mode", ["einzel", "kandidaten"])
def test_shortage_reason(tmp_path, monkeypatch, mode):
    config, _, _ = producer_fixture(tmp_path, count=1)
    monkeypatch.setattr(rt, "lade_tracks_aus_cache", lambda *_: [])
    with pytest.raises(HearingOperationError, match="Keine (Kandidaten|Paare)"):
        create_set(replace(config, mode=mode, tracks_once=False, max_versions_per_pair=5))
    assert not config.output_dir.exists()


@pytest.mark.parametrize("mode,workers", [("einzel", 1), ("kandidaten", 1), ("kandidaten", 2)])
def test_search_cancel(tmp_path, mode, workers):
    config, _, _ = producer_fixture(tmp_path, count=2)
    token = CancellationToken()
    events = []

    def progress(event):
        if event.phase == "Paarsuche":
            events.append(event.completed)
            if event.completed:
                token.request_cancel()

    with pytest.raises(HearingCancelledError):
        create_set(replace(config, mode=mode, workers=workers, tracks_once=False,
                           max_versions_per_pair=5), progress=progress, cancel=token)
    assert events[:2] == [0, 1]
    assert not config.output_dir.exists()


@pytest.fixture
def dialog(qtbot):
    clip = {"pair_id": "p1", "clip_id": "", "path": None, "ratings": {"bewertung": ""},
            "spec": {"track_a_path": "a"}, "sources": [{"path": "a", "size_bytes": 1, "sha256": "a"}]}
    session = {"mode": "einzel", "groups": [{"id": "p1", "ratings": {}, "clips": [clip]}]}
    widget = HearingRatingDialog(session, save=lambda *_: None)
    qtbot.addWidget(widget)
    return widget


@pytest.mark.parametrize("audio", [True, False])
def test_start_error_releases_dialog(dialog, monkeypatch, audio):
    def fail(worker):
        raise RuntimeError("Teststart")

    cls = hearing_playback.HearingAudioWorker if audio else hearing_jobs.HearingSourceCheckWorker
    monkeypatch.setattr(cls, "start", fail)
    if audio:
        dialog._start_render()
    else:
        dialog._check_sources_before_rating([dialog._clip()], lambda: pytest.fail("save"))
    assert dialog._audio_worker is dialog._source_check_worker is dialog._pending_source_action is None
    assert "Teststart" in dialog.status_label.text()


def test_double_play_keeps_render(dialog, monkeypatch):
    monkeypatch.setattr(hearing_playback.HearingAudioWorker, "start", lambda self: None)
    dialog._toggle_playback()
    worker = dialog._audio_worker
    dialog._toggle_playback()
    try:
        assert not worker._cancel.is_set() and not dialog._pending_render
    finally:
        dialog._pending_render = False
        dialog._render_finished(worker)


def test_switch_clears_render_status(dialog, monkeypatch):
    monkeypatch.setattr(hearing_playback.HearingAudioWorker, "start", lambda self: None)
    dialog._start_render()
    worker = dialog._audio_worker
    dialog._show_clip()
    dialog._render_finished(worker)
    assert "gerendert" not in dialog.status_label.text()


@pytest.mark.parametrize("audio", [True, False])
def test_connect_error_releases_dialog(dialog, monkeypatch, audio):
    class BrokenSignal:
        def connect(self, callback):
            raise RuntimeError("Testsignal")

    cls = hearing_playback.HearingAudioWorker if audio else hearing_jobs.HearingSourceCheckWorker
    monkeypatch.setattr(cls, "audio_ready" if audio else "completed", BrokenSignal())
    if audio:
        dialog._start_render()
    else:
        dialog._check_sources_before_rating([dialog._clip()], lambda: pytest.fail("save"))
    assert dialog._audio_worker is dialog._source_check_worker is dialog._pending_source_action is None
    assert "Testsignal" in dialog.status_label.text()


def test_server_ready_before_cache(tmp_path, monkeypatch):
    from tools import hoertest_server as server
    server.schreibe_csv(tmp_path / "bewertung.csv", server.BEWERTUNG_SPALTEN, [])
    events = []

    class Server:
        def __init__(self, address, handler):
            self.handler = handler

        def serve_forever(self):
            events.append("ready")
            assert events == ["ready"]
            assert self.handler._track_infos() == self.handler._track_infos() == {}

        def server_close(self):
            pass

    monkeypatch.setattr(server, "HoertestHandler", type("Handler", (server.HoertestHandler,), {}))
    monkeypatch.setattr(server, "ThreadingHTTPServer", Server)
    monkeypatch.setattr(server, "lade_track_infos", lambda cache: events.append(cache) or {})
    assert server.main(["--dir", str(tmp_path), "--cache", "fixture"]) == 0
    assert events == ["ready", "fixture"]


def test_cancel_load_stops_before_second_source(config_fixture, monkeypatch):
    from hpg_core import hearing_sources
    folder = create_set(config_fixture).output_dir
    worker = hearing_jobs.HearingLoadWorker(folder)
    seen, results = [], []
    original = hearing_sources._fingerprint

    def fingerprint(path):
        if path.parent == config_fixture.source_roots[0]:
            seen.append(path)
        return original(path)

    monkeypatch.setattr(hearing_sources, "_fingerprint", fingerprint)
    monkeypatch.setattr(worker, "isInterruptionRequested", lambda: bool(seen))
    worker.completed.connect(results.append)
    worker.run()
    assert results[0]["cancelled"]
    assert len(seen) == 1


def test_close_stops_rating_hash(config_fixture, monkeypatch):
    from hpg_core import hearing_sources
    original = hearing_sources._fingerprint
    files = sorted(config_fixture.source_roots[0].iterdir())
    sources = [dict(path=str(p), size_bytes=p.stat().st_size, sha256=original(p)["sha256"])
               for p in files]
    worker = hearing_jobs.HearingSourceCheckWorker(sources)
    seen, results = [], []

    def fingerprint(path):
        seen.append(path)
        return original(path)

    monkeypatch.setattr(hearing_sources, "_fingerprint", fingerprint)
    monkeypatch.setattr(worker, "isInterruptionRequested", lambda: bool(seen))
    worker.completed.connect(results.append)
    worker.run()
    assert results[0]["cancelled"] and seen == files[:1]


@pytest.mark.parametrize("three_notes", [True, False])
def test_previous_build_rating_keeps_strict_audit(tmp_path, monkeypatch, three_notes):
    config, _, _ = producer_fixture(tmp_path, count=1)
    folder = create_set(replace(config, three_notes=three_notes)).output_dir
    if three_notes:
        monkeypatch.setattr(audit, "APP_VERSION", "next")
    monkeypatch.setattr(audit, "_algorithm_build_fingerprint", lambda: {})
    path = folder / rt.KANDIDATEN_MANIFEST_NAME
    with pytest.raises(audit.AuditError, match="app_version" if three_notes else "Build-Digest"):
        audit._load_manifest(path)
    clip = load_session(folder)["groups"][0]["clips"][0]
    if not three_notes:
        audio = hearing_playback.render_wav_bytes(clip["spec"], clip["sources"])
        assert audio[:4] == b"RIFF" and audio[8:12] == b"WAVE"
    dimension = next(iter(clip["ratings"]))
    save_rating(folder, "/note", dict(pair_id=clip["pair_id"], clip_id=clip["clip_id"],
                                      dimension=dimension, note=4))
    reopened = load_session(folder)["groups"][0]["clips"][0]
    assert str(reopened["ratings"][dimension]) == "4"
    assert reopened["spec"] == clip["spec"]


def test_existing_tooltips_explain_limits(qtbot):
    from hpg_core.hearing_panel import HearingPrepareDialog
    form = HearingPrepareDialog()
    qtbot.addWidget(form)
    assert "30 unabhängige" in form.mode_box.toolTip()
    assert "keine Gewichtsübernahme" in form.mode_box.toolTip()
    assert "vollständig" in form.count_box.toolTip()


def test_preview_reports_error(qtbot, tmp_path):
    from hpg_core.hearing_preview import HearingPreviewDialog
    from PyQt6.QtMultimedia import QMediaPlayer
    preview = HearingPreviewDialog([[tmp_path / "broken.wav"]])
    qtbot.addWidget(preview)
    preview.player.errorOccurred.emit(QMediaPlayer.Error.FormatError, "Testformat")
    assert "Testformat" in preview.clip_label.text()


def test_preview_legacy_single(tmp_path):
    from hpg_core.hearing_preview import load_candidate_preview
    path = tmp_path / "clips" / "001.wav"
    path.parent.mkdir()
    path.touch()
    ratings = tmp_path / "bewertung.csv"
    ratings.write_text("pair_id,clip,bewertung\n001,clips/001.wav,4\n", encoding="utf8")
    assert load_candidate_preview(tmp_path) == [[path]]
    ratings.write_text("pair_id,clip,bewertung\n001,../001.wav,4\n", encoding="utf8")
    with pytest.raises(ValueError):
        load_candidate_preview(tmp_path)
