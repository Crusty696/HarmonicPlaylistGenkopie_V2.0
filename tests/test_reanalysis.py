"""Gezielte Neuanalyse mit echtem SQLite und isolierten Analyseergebnissen."""
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hpg_core import analysis, caching, parallel_analyzer, rekordbox_importer as rb
from hpg_core.ai_models import cue_service
from hpg_core.analysis_pipeline import finalize_track
from hpg_core.models import Track
from hpg_core.replacement_library import load_replacement_library
from hpg_core.ui.display_status import track_usability_reason

PRODUCER = "a" * 64
SUFFIX = "|neural:" + PRODUCER


def _finish(track, degraded=False, transient=False):
    return finalize_track(
        track, cache_policy="fresh",
        cache_key=caching.generate_cache_key(track.filePath, track.rekordbox_signature),
        analysis_degraded=degraded, anchor_transient=transient, attach_features=lambda _: None,
        transient_failure=lambda _: False, persist=lambda *_: pytest.fail("Worker schreibt"),
        logger=logging.getLogger(__name__))


def _track(path, signature=SUFFIX, bpm=128.):
    return Track(filePath=path, fileName=Path(path).name, title=Path(path).stem,
                 bpm=bpm, genre="Techno", duration=200., camelotCode="8A",
                 analysis_mode="rekordbox_fast_tail" if not signature.startswith("|") else "librosa_full_or_tail",
                 rekordbox_signature=signature)


def _rows():
    with closing(sqlite3.connect(caching.CACHE_FILE)) as db:
        return dict(db.execute("SELECT key, data FROM cache WHERE key != 'version'"))


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "cache.db"))
    monkeypatch.setattr(caching, "LOCK_FILE", str(tmp_path / "cache.lock"))
    monkeypatch.setenv("HPG_MIX_ANALYSER_DB", str(tmp_path / "absent.db"))
    monkeypatch.setattr(cue_service, "core_fingerprint", lambda: PRODUCER)
    monkeypatch.setattr(analysis, "_get_file_duration", lambda _: 200.)
    caching.init_cache()
    paths = [str(tmp_path / f"{letter}.wav") for letter in "ABC"]
    for path in paths:
        Path(path).write_bytes(b"synthetic identity")
    record = rb.RekordboxTrackData(bpm=128., genre="Techno", artist="DJ", title="A",
                                   rating=2, color="Red", cue_points=[])
    reader = object.__new__(rb.RekordboxImporter)
    reader.db = object()
    reader.get_track_data = lambda path: record if path == paths[0] else None
    reader.is_available = lambda: reader.db is not None
    reader.get_beatgrid = lambda _: []
    reader.get_phrases = lambda _, duration=None: []
    reader.close = Mock()
    monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: reader)
    monkeypatch.setattr(rb, "get_rekordbox_importer", lambda: reader)
    for path in paths[:2]:
        track = _track(path, reader.get_track_signature(path) + SUFFIX)
        if path == paths[0]:
            analysis._bind_rb_display(track, record)
        assert caching.cache_track(caching.generate_cache_key(path, track.rekordbox_signature), track)
    return SimpleNamespace(paths=paths, reader=reader, record=record)


@pytest.fixture
def api(library, monkeypatch):
    from hpg_core import reanalysis
    monkeypatch.setattr(reanalysis, "rekordbox_readable", lambda: True)
    monkeypatch.setattr(reanalysis, "RekordboxImporter", lambda: library.reader)
    return reanalysis


@pytest.mark.parametrize("degraded,transient", [(True, False), (False, True), (False, False)])
def test_fresh_worker_proves_source_and_quality(library, degraded, transient):
    path = library.paths[0]
    track = _finish(_track(path), degraded, transient)
    assert track._analysis_cacheable is (not degraded and not transient)
    assert track._analysis_cache_key == caching.generate_cache_key(path, SUFFIX)


def test_first_external_bpm_before_commit_preserves_old_analysis(library, api, monkeypatch):
    path = library.paths[0]
    old = _rows()
    signature = library.reader.get_track_signature(path) + SUFFIX
    track = _track(path, signature)
    track.analysis_mode = "librosa_full_or_tail"
    track._audio_tempo_inputs = {"bpm": None, "genre": "Techno"}
    result = _finish(track)
    monkeypatch.setattr(analysis, "read_collection_metadata", lambda _: {"bpm": 142.})
    with pytest.raises(ValueError, match="Analysedaten"):
        api._replace(path, result, "", Event())
    assert _rows() == old


def test_changes_are_read_only_and_explain_add_remove_and_cues(library, api):
    a, b, c = library.paths
    before = _rows()
    progress = []
    library.record.color, library.record.rating = "Blue", 5
    library.record.artist, library.record.title = "neu", "Umbenannt"
    result = api.find_rekordbox_changes([a, b, c], cancel=Event(), progress=lambda *args: progress.append(args))
    assert result.available and result.unchanged == 2 and result.not_analyzed == 1
    assert not result.changes and not result.errors and not result.cancelled
    assert progress[-1] == (3, 3, c)
    library.record.cue_points = [{"name": "", "position": 2.}]
    changed = api.find_rekordbox_changes([a], cancel=Event()).changes
    assert len(changed) == 1 and changed[0].selectable and "Cues" in changed[0].reasons
    library.reader.get_track_data = lambda path: library.record if path == b else None
    result = api.find_rekordbox_changes([a, b], cancel=Event())
    assert [(row.path, row.selectable) for row in result.changes] == [(a, False), (b, True)]
    assert "neu in Rekordbox" in result.changes[1].reasons
    assert _rows() == before


def test_grid_only_and_locked_and_cancelled(library, api, monkeypatch):
    library.reader.get_beatgrid = lambda _: [{"time": .012, "beat": 1}]
    check = api.find_rekordbox_changes(library.paths, cancel=Event())
    assert [r.path for r in check.changes] == library.paths[:1]
    cancelled = Event()
    result = api.find_rekordbox_changes(library.paths, cancel=cancelled, progress=lambda *_: cancelled.set())
    assert result.cancelled
    monkeypatch.setattr(api, "rekordbox_readable", lambda: False)
    result = api.find_rekordbox_changes(library.paths, cancel=Event())
    assert not result.available and not result.changes and "Bitte Rekordbox schließen" in " ".join(result.errors)


@pytest.mark.parametrize("detail", ["unverified", "error"])
@pytest.mark.parametrize("cue_changed", [False, True])
def test_partial_phrases_do_not_abort_or_invent_changes(library, api, detail, cue_changed):
    a, b, c = library.paths
    library.record.content_id = "113"
    library.reader.get_track_data = lambda p: library.record if p in (a, b) else None
    library.reader.get_track_read_status = lambda p: {"beatgrid": "ok", "phrases": detail}
    if cue_changed:
        library.record.cue_points = [{"name": "", "position": 5.}]
    progress = []
    check = api.find_rekordbox_changes([a, b, c], cancel=Event(), progress=lambda *args: progress.append(args))
    assert check.available and check.not_analyzed == 1 and progress[-1] == (3, 3, c)
    assert check.changes[-1].path == b and check.changes[-1].reasons == ("neu in Rekordbox",)
    if cue_changed:
        assert check.changes[0].path == a and check.changes[0].reasons == ("Cues",)
        assert not check.errors
    else:
        assert len(check.changes) == 1 and len(check.errors) == 1 and "A.wav" in check.errors[0]


def test_real_importer_dat_fallback_keeps_check_running(library, api):
    reader = library.reader
    del reader.get_beatgrid, reader.get_phrases
    reader._beatgrid_cache, reader._phrases_cache, reader._anlz_files_by_kind = {}, {}, {}
    dat = SimpleNamespace(PQTZ=SimpleNamespace(beats=[1, 2, 3, 4], times=[0., .5, 1., 1.5]))
    reader.db = SimpleNamespace(read_anlz_files=Mock(side_effect=OSError("EXT fehlt")),
                                read_anlz_file=Mock(return_value=dat))
    library.record.content_id = "113"
    library.record.duration = 200.
    a, b, c = library.paths
    check = api.find_rekordbox_changes([a, b, c], cancel=Event())
    assert reader._anlz_read_status["113"] == {"all": False, "dat": True, "error": True}
    assert reader.get_track_read_status(a) == {"beatgrid": "ok", "phrases": "unverified"}
    assert check.available and check.unchanged == 1 and check.not_analyzed == 1
    assert len(check.errors) == 1 and "A.wav" in check.errors[0] and not check.changes


def test_unreadable_detail_closing_reader_only_skips_that_title(library, api, monkeypatch):
    a, b, _ = library.paths
    broken = Mock()
    broken.get_track_data.return_value = library.record

    def fail_detail(path):
        broken.db = None  # Auch ein gesperrter ANLZ-Pfad schließt den Reader.
        raise api.ReadOnlyRekordboxError("Einzelner Pfad gesperrt")

    broken.get_track_signature.side_effect = fail_detail
    library.reader.get_track_data = lambda p: library.record if p == b else None
    monkeypatch.setattr(api, "RekordboxImporter", Mock(side_effect=[broken, library.reader]))
    check = api.find_rekordbox_changes([a, b], cancel=Event())
    assert check.available and len(check.errors) == 1 and "A.wav" in check.errors[0]
    assert [change.path for change in check.changes] == [b]
    library.reader.close.assert_called_once()


def test_failed_database_during_comparison_is_not_a_deleted_title(library, api):
    def disconnect(path):
        library.reader.db = None
        return None

    library.reader.get_track_data = disconnect
    check = api.find_rekordbox_changes(library.paths, cancel=Event())
    assert not check.available and not check.changes and "Bitte Rekordbox schließen" in check.errors[0]


def _simulate(api, monkeypatch, job):
    def run(self, paths, *, result_callback, use_rekordbox, cancel_callback, cache_policy):
        assert cache_policy == "fresh"
        for path in paths:
            if cancel_callback():
                raise InterruptedError()
            track, status = job(path, use_rekordbox)
            result_callback(path, track, status)
        return []
    monkeypatch.setattr(api.ParallelAnalyzer, "analyze_files", run)


@pytest.mark.parametrize("when", ["before", "during", "worker", "without"])
def test_confirmed_source_cannot_switch(library, api, monkeypatch, when):
    a, b, _ = library.paths
    seen = []
    readable = Mock(side_effect=lambda: when != "before" and not (when == "during" and len(seen) == 2))
    monkeypatch.setattr(api, "rekordbox_readable", readable)
    before = _rows()

    def job(path, use_rb):
        seen.append((path, use_rb))
        signature = library.reader.get_track_signature(path) if use_rb and when != "worker" else ""
        return _finish(_track(path, signature + SUFFIX, bpm=135.)), "ok"

    _simulate(api, monkeypatch, job)
    first, second = api.reanalyze([a, b], cancel=Event(), use_rekordbox=when != "without")
    if when == "without":
        readable.assert_not_called()
        assert seen == [(a, False), (b, False)]
        assert first.status == second.status == "replaced"
    elif when == "before":
        assert not seen and first.status == second.status == "kept" and _rows() == before
        assert "Rekordbox" in first.message and "Rekordbox" in second.message
    elif when == "during":
        assert first.status == "replaced" and second.status == "kept" and "Rekordbox" in second.message
        assert analysis.analyze_track(a, cache_policy="only").bpm == 135.
        assert analysis.analyze_track(b, cache_policy="only").bpm == 128.
    else:
        # Nur B fehlt wirklich in Rekordbox. Bei A hat der Worker die Quelle verloren.
        assert first.status == "kept" and "Rekordbox" in first.message and second.status == "replaced"
        assert analysis.analyze_track(a, cache_policy="only").bpm == 128.


@pytest.mark.parametrize("cancelled", [False, True])
def test_no_previous_analysis_never_claims_kept(library, api, monkeypatch, cancelled):
    path = library.paths[2]
    cancel = Event()
    if cancelled:
        cancel.set()
    _simulate(api, monkeypatch, lambda *_: (None, "[TIMEOUT]"))
    result, = api.reanalyze([path], use_rekordbox=False, cancel=cancel)
    assert result.before is None and result.after is None
    assert result.status == ("cancelled" if cancelled else "kept")
    assert "alte analyse" not in result.message.lower()
    assert ("Abgebrochen" if cancelled else "Zeit") in result.message


def test_replace_is_durable_across_all_readers(library, api, monkeypatch):
    a, b, _ = library.paths
    before = _rows()
    key_b = caching.generate_cache_key(b, SUFFIX)
    _simulate(api, monkeypatch, lambda path, rb_ok: (_finish(_track(path, bpm=133.)), "ok"))
    events = []
    item, = api.reanalyze([a], use_rekordbox=False, cancel=Event(), progress=lambda *args: events.append(args))
    assert item.status == "replaced" and item.before["bpm"] == 128. and item.after["bpm"] == 133.
    assert set(item.after) == {"bpm", "key", "genre", "usable", "reason", "grid_source"}
    assert events[-1] == (1, 1, a)
    assert _rows()[key_b] == before[key_b]
    key_a = caching.generate_cache_key(a, SUFFIX)
    with closing(sqlite3.connect(caching.CACHE_FILE)) as db:
        assert db.execute("SELECT cache_key FROM rb_confirmed").fetchall() == [(key_a,)]
        assert db.execute("SELECT count(*) FROM cache_history WHERE filepath=?", (a,)).fetchone() == (1,)
    monkeypatch.setattr(caching, "_read_only_hits", {})
    for policy in ("reuse", "only"):
        hit = analysis.analyze_track(a, cache_policy=policy)
        assert hit.bpm == 133. and item.after["reason"] == track_usability_reason(hit)
    assert {t.filePath: t.bpm for t in caching.cached_folder_tracks(str(Path(a).parent))} == {a: 133., b: 128.}
    assert {t.filePath: t.bpm for t in load_replacement_library(SimpleNamespace(tracks=[_track(b)]))}[a] == 133.


@pytest.mark.parametrize("old_blocked,new_blocked,status", [
    (False, True, "kept"), (True, True, "replaced"), (True, False, "replaced"), (False, False, "replaced")])
def test_usable_title_is_never_replaced_by_a_blocked_one(library, api, monkeypatch, old_blocked, new_blocked, status):
    path = library.paths[1]
    monkeypatch.setattr(api, "track_usability_reason",
                        lambda track: "Takt nicht sicher erkannt" if (
                            old_blocked if track.bpm == 128. else new_blocked) else None)
    before = _rows()
    _simulate(api, monkeypatch, lambda path, rb_ok: (_finish(_track(path, bpm=133.)), "ok"))
    result, = api.reanalyze([path], use_rekordbox=False, cancel=Event())
    assert result.status == status and result.before["usable"] is (not old_blocked)
    if status == "kept":
        assert _rows() == before and result.after is None
        assert result.message == ("Alte Analyse behalten. Die neue wäre gesperrt (Takt nicht sicher erkannt).")
        with closing(sqlite3.connect(caching.CACHE_FILE)) as db:
            assert db.execute("SELECT count(*) FROM cache_history").fetchone() == (0,)
    else:
        assert result.after["usable"] is (not new_blocked) and _rows() != before


@pytest.mark.parametrize("failure", ["degraded", "timeout", "foreign", "changed", "producer", "readback", "cancel"])
def test_no_false_success_or_partial_write(library, api, monkeypatch, failure):
    a, b, _ = library.paths
    before = _rows()
    cancel = Event()
    if failure == "readback":
        with closing(sqlite3.connect(caching.CACHE_FILE)) as db:
            db.execute("CREATE TRIGGER bad_read AFTER INSERT ON cache BEGIN "
                       "UPDATE cache SET data='{}' WHERE key=NEW.key; END")

    def job(path, rb_ok):
        if failure == "timeout":
            return None, "[TIMEOUT] A.wav"
        track = _finish(_track(b if failure == "foreign" else path, bpm=139.), failure == "degraded")
        if failure == "changed":
            Path(path).write_bytes(b"new identity")
        if failure == "producer":
            monkeypatch.setattr(cue_service, "core_fingerprint", lambda: "c" * 64)
        if failure == "cancel":
            cancel.set()
        return track, "ok"

    _simulate(api, monkeypatch, job)
    result, = api.reanalyze([a], use_rekordbox=False, cancel=cancel)
    assert result.status == ("cancelled" if failure == "cancel" else "kept")
    assert result.after is None and result.message and _rows() == before


@pytest.mark.parametrize("failure", ["cancel", "pool", "progress"])
def test_partial_success_never_lost(library, api, monkeypatch, failure):
    a, b, _ = library.paths
    cancel = Event()
    monkeypatch.setattr(api, "rekordbox_readable", lambda: False)

    def job(path, rb_ok):
        assert not rb_ok
        if path == b and failure == "pool":
            raise RuntimeError("Worker beendet")
        return _finish(_track(path, bpm=131.)), "ok"

    def progress(done, total, path):
        if done == 1 and failure == "cancel":
            cancel.set()
        if done == 1 and failure == "progress":
            raise RuntimeError("Fenster geschlossen")

    _simulate(api, monkeypatch, job)
    first, second = api.reanalyze([a, b], use_rekordbox=False, cancel=cancel, progress=progress)
    assert first.status == "replaced" and first.after["bpm"] == 131.
    assert analysis.analyze_track(a, cache_policy="only").bpm == 131.
    assert second.status == {"cancel": "cancelled", "pool": "kept", "progress": "replaced"}[failure]
    assert analysis.analyze_track(b, cache_policy="only").bpm == (131. if failure == "progress" else 128.)


@pytest.mark.parametrize("explicit", [False, True])
def test_parallel_legacy_and_opt_in_callback(library, monkeypatch, explicit):
    calls, results = [], []
    monkeypatch.setattr(cue_service, "CueServiceOwner", lambda **_: nullcontext())
    monkeypatch.setattr(parallel_analyzer, "_create_executor", lambda n, owner, **kwargs: ThreadPoolExecutor(n))

    def analyze(path, **options):
        calls.append(options)
        return _track(path)

    monkeypatch.setattr(analysis, "analyze_track", analyze)
    options = (dict(cache_policy="fresh", use_rekordbox=False, result_callback=lambda *args: results.append(args))
               if explicit else {})
    tracks = parallel_analyzer.ParallelAnalyzer(1).analyze_files(library.paths, **options)
    assert [t.filePath for t in tracks] == library.paths
    expected = {"cache_policy": "fresh", "use_rekordbox": False} if explicit else {"cache_policy": "reuse"}
    assert calls == [expected] * 3
    assert [row[0] for row in results] == (library.paths if explicit else [])


@pytest.mark.parametrize("bound", [True, False])
def test_audio_fallback_mode_keeps_original_external_binding(library, monkeypatch, bound):
    from hpg_core import mix_analyser_metadata as external
    path = library.paths[0]
    digest = library.reader.get_track_signature(path)
    signature = digest + (external.metadata_signature({"bpm": 130.}) if bound else "") + SUFFIX
    old = _track(path, signature)
    old.analysis_mode = "librosa_full_or_tail"
    assert caching.cache_track(caching.generate_cache_key(path, signature), old)
    for target in (analysis, external):
        monkeypatch.setattr(target, "read_collection_metadata", lambda _: {"bpm": 146.})
    analyze = Mock(return_value=None)
    monkeypatch.setattr(analysis, "_analyze_rekordbox_path", analyze)
    assert (analysis.analyze_track(path, cache_policy="only") is None) == bound
    assert (analysis.analyze_track(path) is None) == bound
    assert analyze.call_count == int(bound)
    assert (path not in {t.filePath for t in caching.cached_folder_tracks(str(Path(path).parent))}) == bound


@pytest.mark.parametrize("same_file", [True, False])
def test_replacement_preserves_ai_only_for_current_file(library, api, monkeypatch, same_file):
    path = library.paths[0]
    digest = library.reader.get_track_signature(path)
    saved = _track(path, digest + SUFFIX)
    from tests.test_caching import _ai_metadata
    saved.ai_metadata = dict(_ai_metadata(), mix_out_time=180.)
    key = caching.generate_cache_key(path, saved.rekordbox_signature)
    assert caching.merge_cached_ai_metadata(key, path, saved.ai_metadata)
    if not same_file:
        Path(path).write_bytes(b"changed file")
    _simulate(api, monkeypatch, lambda p, _: (_finish(_track(p, bpm=132.)), "ok"))
    item, = api.reanalyze([path], use_rekordbox=False, cancel=Event())
    assert item.status == "replaced"
    hit = analysis.analyze_track(path, cache_policy="only")
    assert hit.ai_metadata == (saved.ai_metadata if same_file else _track(path).ai_metadata)


def test_cancel_after_readback_rolls_back(library, api, monkeypatch):
    path = library.paths[0]
    before = _rows()
    cancel = Event()
    verify = caching._verify_replacement

    def stop(*args):
        verify(*args)
        cancel.set()

    monkeypatch.setattr(caching, "_verify_replacement", stop)
    _simulate(api, monkeypatch, lambda p, _: (_finish(_track(p, bpm=132.)), "ok"))
    item, = api.reanalyze([path], use_rekordbox=False, cancel=cancel)
    assert item.status == "cancelled" and _rows() == before


def test_readability_checks_actual_read_and_respects_disable(monkeypatch):
    from hpg_core import reanalysis
    db = Mock()
    probe = Mock(return_value=nullcontext(db))
    monkeypatch.setattr(reanalysis, "open_rekordbox_readonly", probe)
    monkeypatch.setattr(reanalysis, "is_rekordbox_running", lambda: False)
    monkeypatch.setenv("HPG_DISABLE_REKORDBOX", "1")
    assert not reanalysis.rekordbox_readable()
    probe.assert_not_called()
    monkeypatch.delenv("HPG_DISABLE_REKORDBOX")
    assert reanalysis.rekordbox_readable()
    db.get_content.side_effect = OSError("gesperrt")
    assert not reanalysis.rekordbox_readable()


def test_fresh_audio_skips_importer(library, monkeypatch):
    fail = Mock(side_effect=AssertionError("Rekordbox-Zugriff"))
    monkeypatch.setattr(analysis, "get_rekordbox_importer", fail)
    audio = Mock(return_value=None)
    monkeypatch.setattr(analysis, "_analyze_audio_path", audio)
    analysis.analyze_track(library.paths[0], cache_policy="fresh", use_rekordbox=False)
    fail.assert_not_called()
    audio.assert_called_once()
    assert audio.call_args.kwargs["rekordbox_data"] is None
