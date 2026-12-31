"""Gezielte Regressionstests fuer Paket rep-ui (26.12.2026)."""
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF
from PyQt6.QtGui import QCloseEvent, QHelpEvent
from PyQt6.QtMultimedia import QMediaPlayer
from PyQt6.QtWidgets import QApplication, QFrame, QToolTip, QVBoxLayout, QWidget

from hpg_core import saved_set
from hpg_core.app_workers import (
    AnalysisWorker,
    PlaylistGenerationWorker,
    TransitionRenderWorker,
)
from hpg_core.exporters.m3u8_exporter import M3U8Exporter
from hpg_core.exporters.rekordbox_xml_exporter import RekordboxXMLExporter
from hpg_core.caching import VALID_ANALYSIS_MODES
from hpg_core.models import Track
from hpg_core.playlist_results import (
    GraphStats,
    PathStats,
    PlaylistGenerationResult,
    TransitionPlan,
    _FrozenMapping,
)
from hpg_core.set_timeline import SetTimelineEntry
from hpg_core.transition_renderer import TransitionClipSpec
from hpg_core.ui.key_overview import KeyOverview
from hpg_core.ui.navigation import StatusBarWidget
from hpg_core.ui.phase_bar import PhaseBar
from hpg_core.ui.preview_widgets import TransitionPreviewWidget, WaveformWidget
from hpg_core.ui.transition_repair import TransitionRepairDialog
from tests.fixtures.track_factories import make_track


def _make_transition(mix_out=40.0, mix_in=10.0, crossfade=8.0):
    track_a = make_track(filePath="C:/music/a.wav", fileName="a.wav", bpm=128.0, duration=240.0)
    track_b = make_track(filePath="C:/music/b.wav", fileName="b.wav", bpm=128.0, duration=240.0)
    plan = TransitionPlan(
        mix_out_a=mix_out,
        mix_in_b=mix_in,
        fade_out_start=mix_out,
        fade_out_end=mix_out + crossfade,
        overlap=crossfade,
        transition_type="smooth_blend",
    )
    return SimpleNamespace(
        from_track=track_a,
        to_track=track_b,
        plan=plan,
        transition_type="smooth_blend",
        adjusted_mix_out_a=mix_out,
        adjusted_mix_in_b=mix_in,
        recommended_overlap=crossfade,
        kandidaten=[],
    )


class _FakeXmlTrack(dict):
    def __init__(self, location):
        super().__init__(Location=location)
        self.tempos = []
        self.marks = []

    def add_tempo(self, **kwargs):
        self.tempos.append(kwargs)

    def add_mark(self, **kwargs):
        self.marks.append(kwargs)


class _FakeXmlPlaylist:
    def __init__(self, name):
        self.name = name
        self.tracks = []

    def add_track(self, track_id):
        self.tracks.append(track_id)


class _FakeXmlFolder:
    def __init__(self, name):
        self.name = name
        self.playlists = {}

    def add_playlist(self, name):
        pl = _FakeXmlPlaylist(name)
        self.playlists[name] = pl
        return pl


class _FakeRekordboxXml:
    def __init__(self):
        self.tracks = []
        self.folders = {}

    def add_track(self, location):
        tr = _FakeXmlTrack(location)
        self.tracks.append(tr)
        return tr

    def remove_track(self, tr):
        self.tracks.remove(tr)

    def add_playlist_folder(self, name):
        folder = _FakeXmlFolder(name)
        self.folders[name] = folder
        return folder

    def save(self, path):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("<DJ_PLAYLISTS Version='1.0.0'><COLLECTION/></DJ_PLAYLISTS>")


# 1. agy-b_ui1 Nr. 1
def test_status_bar_show_and_hide_progress_toggles_progress_bar(qtbot):
    status = StatusBarWidget()
    qtbot.addWidget(status)

    assert status.progress_bar.isHidden()
    status.show_progress()
    assert not status.progress_bar.isHidden()
    assert not status.cancel_btn.isHidden()

    status.hide_progress()
    assert status.progress_bar.isHidden()
    assert status.cancel_btn.isHidden()


# 2. agy-b_ui1 Nr. 2
def test_preview_stop_and_reset_clears_state_and_disables_controls(qtbot, monkeypatch):
    widget = TransitionPreviewWidget(0, _make_transition())
    qtbot.addWidget(widget)
    monkeypatch.setattr(widget._waveform, "load", lambda *a, **kw: None)
    monkeypatch.setattr(widget._player, "setSource", lambda *a, **kw: None)

    widget.set_wav_path("C:/tmp/preview.wav")
    widget._source_signature = ("sig",)
    widget._stop_btn.setEnabled(True)
    widget._slider.setValue(400)

    widget.stop_and_reset()

    assert widget._wav_path is None
    assert widget._source_signature is None
    assert not widget._play_btn.isEnabled()
    assert not widget._stop_btn.isEnabled()
    assert not widget._slider.isEnabled()
    assert widget._slider.value() == 0
    assert not widget._rate_button.isEnabled()
    assert widget._time_label.text() == "—"
    assert widget._waveform._placeholder == "Vorschau nicht geladen"


# 3. agy-b_ui1 Nr. 3
def test_phase_bar_does_not_expand_minimum_width_for_many_phases(qtbot):
    bar = PhaseBar()
    qtbot.addWidget(bar)
    bar.resize(400, 24)
    entries = [
        SetTimelineEntry(
            make_track(filePath=f"C:/m/{i}.wav", fileName=f"{i}.wav", camelotCode="8A"),
            0.0, 60.0, 60.0, 0.0, False, "build" if i % 2 == 0 else "peak",
        )
        for i in range(60)
    ]
    bar.set_entries(entries)

    assert bar.minimumWidth() == 0
    total_width = sum(btn.width() for btn, *_ in bar._buttons)
    assert total_width <= bar.width()


# 3b. pruef-ui Nr. 2 & Nr. 6
def test_phase_bar_allows_parent_window_shrink_and_keeps_min_1px_per_block(qtbot):
    for count in (15, 51, 100):
        parent = QWidget()
        layout = QVBoxLayout(parent)
        bar = PhaseBar(parent)
        layout.addWidget(bar)
        qtbot.addWidget(parent)
        parent.resize(1000, 80)
        parent.show()

        entries = [
            SetTimelineEntry(
                make_track(filePath=f"C:/m/{i}.wav", fileName=f"{i}.wav", camelotCode="8A"),
                0.0, 60.0, 60.0, 0.0, False, "build" if i % 2 == 0 else "peak",
            )
            for i in range(count)
        ]
        bar.set_entries(entries)
        QApplication.processEvents()

        assert bar.minimumSizeHint().width() == 0
        parent.resize(420, 80)
        QApplication.processEvents()
        assert parent.width() <= 420
        assert sum(btn.width() for btn, *_ in bar._buttons) <= bar.width()

    # Nr. 6: stark unterschiedliche Dauern (1s vor 99 x 60s) bei 400 px -> mind. 1 px je Block
    bar2 = PhaseBar()
    qtbot.addWidget(bar2)
    bar2.resize(400, 24)
    unequal = [
        SetTimelineEntry(
            make_track(filePath="C:/m/short.wav", fileName="short.wav", camelotCode="8A"),
            0.0, 1.0, 1.0, 0.0, False, "build",
        )
    ] + [
        SetTimelineEntry(
            make_track(filePath=f"C:/m/l{i}.wav", fileName=f"l{i}.wav", camelotCode="8A"),
            0.0, 60.0, 60.0, 0.0, False, "peak" if i % 2 == 0 else "build",
        )
        for i in range(99)
    ]
    bar2.set_entries(unequal)
    assert bar2._buttons[0][0].width() >= 1
    assert all(btn.width() >= 1 for btn, *_ in bar2._buttons)


# 4. agy-b_ui1 Nr. 4
def test_waveform_decode_failure_updates_placeholder_text(qtbot, monkeypatch):
    widget = WaveformWidget()
    qtbot.addWidget(widget)

    class _FailWorker:
        def __init__(self, path):
            self._done_cb = None
            self._finished_cb = None
            self.done = SimpleNamespace(connect=lambda cb: setattr(self, "_done_cb", cb))
            self.finished = SimpleNamespace(connect=lambda cb: setattr(self, "_finished_cb", cb))

        def requestInterruption(self):
            pass

        def deleteLater(self):
            pass

        def start(self):
            self._done_cb(None, 0.0)
            self._finished_cb()

    monkeypatch.setattr("hpg_core.ui.preview_widgets._PeakWorker", _FailWorker)
    widget.load("broken.wav", 8.0, 10.0)

    assert widget._peaks is None
    assert widget._placeholder != "Wellenform wird geladen …"
    assert "nicht geladen" in widget._placeholder


# 5. agy-b_ui1 Nr. 5
def test_preview_set_wav_path_passes_actual_preroll_and_set_wav_bytes_clears_wav_path(
    qtbot, monkeypatch
):
    widget = TransitionPreviewWidget(0, _make_transition(mix_out=12.0, mix_in=10.0, crossfade=8.0))
    qtbot.addWidget(widget)

    captured = []
    monkeypatch.setattr(widget._player, "setSource", lambda *a, **kw: None)
    monkeypatch.setattr(widget._player, "setSourceDevice", lambda *a, **kw: None)
    monkeypatch.setattr(
        widget._waveform,
        "load",
        lambda path, cf, pre=30.0: captured.append((path, cf, pre)),
    )
    widget.set_wav_path("C:/tmp/short_pre.wav")

    assert captured == [("C:/tmp/short_pre.wav", 8.0, 12.0)]

    spec = TransitionClipSpec.from_plan(
        widget._tr.plan, widget._tr.from_track, widget._tr.to_track
    )
    widget.set_wav_bytes(b"RIFF0000", [0.5], 20.0, spec)
    assert widget._wav_path is None


# 6. agy-b_ui1 Nr. 6
def test_preview_on_error_disables_slider_and_rating_and_exposes_reason(qtbot, monkeypatch):
    widget = TransitionPreviewWidget(0, _make_transition())
    qtbot.addWidget(widget)
    monkeypatch.setattr(widget._waveform, "load", lambda *a, **kw: None)
    monkeypatch.setattr(widget._player, "setSource", lambda *a, **kw: None)
    widget.set_wav_path("C:/tmp/preview.wav")

    widget._on_error(QMediaPlayer.Error.FormatError, "Codec fehlt")

    assert not widget._play_btn.isEnabled()
    assert not widget._stop_btn.isEnabled()
    assert not widget._slider.isEnabled()
    assert not widget._rate_button.isEnabled()
    assert "Codec fehlt" in widget._time_label.toolTip()
    assert "Codec fehlt" in widget._waveform._placeholder


# 7. agy-b_ui1 Nr. 7
def test_transition_repair_dialog_close_event_ignores_while_worker_running(qtbot, monkeypatch):
    base = SimpleNamespace(tracks=(make_track(filePath="C:/a.wav", fileName="a.wav"),))
    dialog = TransitionRepairDialog(base, 0, "insert", ())
    qtbot.addWidget(dialog)

    interrupted = []
    monkeypatch.setattr(dialog.worker, "isRunning", lambda: True)
    monkeypatch.setattr(dialog.worker, "requestInterruption", lambda: interrupted.append(True))

    event = QCloseEvent()
    dialog.closeEvent(event)

    assert not event.isAccepted()
    assert interrupted == [True]
    assert not dialog.discard_button.isEnabled()
    assert "abgebrochen" in dialog.message.text()


# 8. agy-b_ui1 Nr. 8 (KeyOverview strip without per-edge QFrames)
def test_key_overview_strip_uses_single_painted_widget_without_per_edge_frames(qtbot):
    overview = KeyOverview()
    qtbot.addWidget(overview)
    tracks = [
        Track(f"C:/m/{i}.wav", f"{i}.wav", camelotCode="8A", bpm=128.0)
        for i in range(200)
    ]
    overview.set_playlist(tracks)

    assert overview._strip.findChildren(QFrame) == []
    assert not overview._strip.isHidden()


# 8b. pruef-ui Nr. 3 (KeyOverview strip matches HEAD: exact width, threshold 50 tracks, per-segment tooltip)
def test_key_overview_strip_matches_head_threshold_width_and_per_segment_tooltip(qtbot, monkeypatch):
    overview = KeyOverview()
    qtbot.addWidget(overview)
    overview.resize(218, 260)
    overview.show()
    QApplication.processEvents()

    # 3 Tracks -> 2 Wechsel: unterschiedliche Bewertungen fuer Tooltip-Pruefung
    overview.set_playlist([
        Track("C:/m/1.wav", "1.wav", camelotCode="8A", bpm=128.0),
        Track("C:/m/2.wav", "2.wav", camelotCode="8A", bpm=128.0),
        Track("C:/m/3.wav", "3.wav", camelotCode="1A", bpm=128.0),
    ])
    QApplication.processEvents()
    strip_w = overview._strip.width()
    assert strip_w > 0
    assert overview._strip.pixmap().width() == strip_w

    shown_tips = []
    monkeypatch.setattr(QToolTip, "showText", lambda pos, text, widget=None: shown_tips.append(text))
    left_ev = QHelpEvent(QEvent.Type.ToolTip, QPoint(5, 6), QPoint(5, 6))
    right_ev = QHelpEvent(QEvent.Type.ToolTip, QPoint(strip_w - 5, 6), QPoint(strip_w - 5, 6))
    QApplication.sendEvent(overview._strip, left_ev)
    QApplication.sendEvent(overview._strip, right_ev)
    assert shown_tips == ["Titel 1 → 2 · passt", "Titel 2 → 3 · passt nicht"]

    # Schwelle 50 Tracks (wie HEAD: 2 px Abstand bei <= 50 Titeln, 0 px ab 51 Titeln)
    overview.set_playlist([
        Track(f"C:/m/{i}.wav", f"{i}.wav", camelotCode="8A", bpm=128.0)
        for i in range(51)
    ])
    QApplication.processEvents()
    img51 = overview._strip.pixmap().toImage()
    # Bei 51 Titeln (50 Wechsel) darf keine transparente Luecke in der Mitte des Streifens sein
    mid_alphas = [img51.pixelColor(x, 6).alpha() for x in range(img51.width())]
    assert all(a > 0 for a in mid_alphas)


# 9. agy-b_ui1 Nr. 9 (cancel before clip_ready + locked temp files retained in cleanup)
def test_transition_render_worker_skips_clip_ready_when_cancelled_and_retains_locked_temp_files(
    tmp_path, monkeypatch
):
    tr = _make_transition()
    worker = TransitionRenderWorker([tr])
    ready = []
    errors = []
    worker.clip_ready.connect(lambda idx, path: ready.append((idx, path)))
    worker.clip_error.connect(lambda idx, msg: errors.append((idx, msg)))

    class _FakeFuture:
        def result(self, timeout=None):
            worker._should_cancel = True
            return None

    class _FakeExecutor:
        def __init__(self, max_workers=1):
            self._processes = {}

        def submit(self, fn, arg):
            return _FakeFuture()

        def shutdown(self, wait=False, cancel_futures=True):
            pass

    monkeypatch.setattr("concurrent.futures.ProcessPoolExecutor", _FakeExecutor)
    worker.run()
    assert ready == []
    assert errors == []

    # Cleanup retains locked temp files until they can actually be deleted
    locked = tmp_path / "locked.wav"
    locked.write_bytes(b"wav")
    worker._temp_files = [str(locked)]
    worker._temp_dir = str(tmp_path)

    real_remove = os.remove
    fail_once = {"flag": True}

    def flaky_remove(path):
        if fail_once["flag"]:
            fail_once["flag"] = False
            raise PermissionError("file in use")
        return real_remove(path)

    monkeypatch.setattr(os, "remove", flaky_remove)
    worker.cleanup()
    assert str(locked) in worker._temp_files
    assert locked.exists()

    worker.cleanup()
    assert worker._temp_files == []
    assert not locked.exists()


# 10. agy-b_ui1 Nr. 12
def test_preview_segment_a_has_nonzero_stretch_when_mix_out_is_zero(qtbot):
    widget = TransitionPreviewWidget(0, _make_transition(mix_out=0.0, mix_in=10.0, crossfade=8.0))
    qtbot.addWidget(widget)
    assert widget.segments_layout.stretch(0) >= 1


# 11. agy-b_ui1 Nr. 14
def test_analysis_worker_skips_rekordbox_coverage_on_pure_cache_run(tmp_path, monkeypatch):
    audio = tmp_path / "cached.mp3"
    audio.write_bytes(b"dummy")
    cached_track = make_track(
        filePath=str(audio), fileName=audio.name, bpm=128.0, duration=200.0
    )
    cached_track.analysis_origin = "cache"
    cached_track.analysis_mode = next(iter(VALID_ANALYSIS_MODES))

    worker = AnalysisWorker(str(tmp_path), cache_policy="only")
    monkeypatch.setattr(
        worker,
        "_create_analyzer",
        lambda: SimpleNamespace(analyze_files=lambda *a, **kw: [cached_track]),
    )
    monkeypatch.setattr(worker, "_filter_tracks", lambda tracks: list(tracks))
    coverage_spy = Mock()
    monkeypatch.setattr(worker, "_report_rekordbox_coverage", coverage_spy)

    done = []
    worker.analysis_done.connect(lambda tracks, _: done.append(tracks))
    worker.run()

    assert len(done) == 1 and len(done[0]) == 1
    coverage_spy.assert_not_called()


# 12. codex-claudearbeit Nr. 12 (Teil app_workers)
def test_playlist_generation_worker_keep_all_rejects_invalid_bpm_instead_of_dropping(tmp_path):
    tracks = [
        make_track(filePath=str(tmp_path / "a.wav"), fileName="a.wav", bpm=128.0),
        make_track(filePath=str(tmp_path / "bad.wav"), fileName="bad.wav", bpm=0.0),
        make_track(filePath=str(tmp_path / "c.wav"), fileName="c.wav", bpm=128.0),
    ]
    worker = PlaylistGenerationWorker(
        tracks,
        mode="Harmonic Flow",
        bpm_tolerance=3.0,
        advanced_params={},
        scoring_context={},
        candidate_choice_snapshot={},
        verify_audio=False,
        keep_all=True,
    )
    results, errors = [], []
    worker.generation_done.connect(results.append)
    worker.generation_failed.connect(errors.append)
    worker.run()

    assert results == []
    assert errors and "bad.wav" in errors[0]


def test_playlist_generation_worker_forwards_keep_all_to_generate_verified_set(tmp_path, monkeypatch):
    a = tmp_path / "a.wav"
    b = tmp_path / "b.wav"
    a.write_bytes(b"a")
    b.write_bytes(b"b")
    tracks = [
        make_track(filePath=str(a), fileName="a.wav", bpm=128.0),
        make_track(filePath=str(b), fileName="b.wav", bpm=128.0),
    ]
    calls = []

    def fake_verified(*args, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(tracks=tuple(args[0]))

    monkeypatch.setattr("hpg_core.verified_playlist.generate_verified_set", fake_verified)
    monkeypatch.setattr("hpg_core.verified_playlist.audio_evidence_summary", lambda *a, **kw: {})

    for flag in (True, False):
        worker = PlaylistGenerationWorker(
            tracks,
            mode="Harmonic Flow",
            bpm_tolerance=3.0,
            advanced_params={},
            scoring_context={},
            candidate_choice_snapshot={},
            verify_audio=True,
            keep_all=flag,
        )
        results, errors = [], []
        worker.generation_done.connect(results.append)
        worker.generation_failed.connect(errors.append)
        worker.run()
        assert errors == [] and len(results) == 1
        assert len(results[0].tracks) == (2 if flag else 1)

    assert calls[0].get("keep_all") is True
    assert "keep_all" not in calls[1]


# 13. codex-claudearbeit Nr. 22 (M3U8 & XML: disappearing source + partial must not overwrite existing file)
def test_m3u8_exporter_rechecks_disappearing_source_and_preserves_existing_file(tmp_path, monkeypatch):
    good = tmp_path / "good.mp3"
    good.write_bytes(b"audio")
    missing = tmp_path / "missing.mp3"
    out = tmp_path / "set.m3u8"
    out.write_text("#EXTM3U\nEXISTING_GOOD_SET\n", encoding="utf-8")

    # Part A: Partial list must not replace an existing file (names missing track + hints alternate filename)
    with pytest.raises(IOError) as exc_info:
        M3U8Exporter().export([Track(str(good), good.name), Track(str(missing), missing.name)], str(out))
    assert "missing.mp3" in str(exc_info.value)
    assert "anderen Dateinamen" in str(exc_info.value)
    assert out.read_text(encoding="utf-8") == "#EXTM3U\nEXISTING_GOOD_SET\n"

    # Part B: Source disappears after initial availability check before os.replace
    calls = {"n": 0}

    def flaky_available(path):
        calls["n"] += 1
        return calls["n"] == 1

    monkeypatch.setattr("hpg_core.exporters.m3u8_exporter.source_is_available", flaky_available)
    with pytest.raises(IOError):
        M3U8Exporter().export([Track(str(good), good.name)], str(out))
    assert out.read_text(encoding="utf-8") == "#EXTM3U\nEXISTING_GOOD_SET\n"


def test_rekordbox_xml_partial_does_not_overwrite_existing_file(tmp_path, monkeypatch):
    good = tmp_path / "good.mp3"
    good.write_bytes(b"audio")
    missing = tmp_path / "missing.mp3"
    out = tmp_path / "set.xml"
    out.write_text("<EXISTING/>", encoding="utf-8")

    monkeypatch.setattr("hpg_core.exporters.rekordbox_xml_exporter.source_is_available", os.path.isfile)
    with patch("hpg_core.exporters.rekordbox_xml_exporter.PYREKORDBOX_AVAILABLE", True), patch(
        "hpg_core.exporters.rekordbox_xml_exporter.RekordboxXml", _FakeRekordboxXml, create=True
    ):
        with pytest.raises(IOError) as exc_info:
            RekordboxXMLExporter().export(
                [make_track(filePath=str(good), fileName=good.name, bpm=128.0),
                 make_track(filePath=str(missing), fileName=missing.name, bpm=128.0)],
                str(out),
            )
    assert "missing.mp3" in str(exc_info.value)
    assert "anderen Dateinamen" in str(exc_info.value)
    assert out.read_text(encoding="utf-8") == "<EXISTING/>"


# 14a. Export-Befund agy-d_playlist2 Nr. 6 (omitted beatgrid must not mark export partial)
def test_rekordbox_xml_omitted_beatgrid_is_not_partial(tmp_path, monkeypatch):
    audio = tmp_path / "t1.mp3"
    audio.write_bytes(b"audio")
    track = make_track(
        filePath=str(audio),
        fileName=audio.name,
        bpm=128.0,
        duration=240.0,
        mix_in_point=30.0,
        mix_out_point=180.0,
    )
    track.beatgrid_status = "verified"
    track.beatgrid_source = "audio"
    track.downbeat_confidence = 0.9
    track.first_downbeat = 0.0
    track.phrase_unit = 16
    track.bar_position_status = "audio_estimate"
    # Native grid not verified -> beatgrid intentionally omitted, cues allowed
    monkeypatch.setattr("hpg_core.exporters.rekordbox_xml_exporter.source_is_available", os.path.isfile)
    fake_xml = _FakeRekordboxXml()
    out = tmp_path / "clean.xml"
    with patch("hpg_core.exporters.rekordbox_xml_exporter.PYREKORDBOX_AVAILABLE", True), patch(
        "hpg_core.exporters.rekordbox_xml_exporter.RekordboxXml", lambda: fake_xml, create=True
    ):
        report = RekordboxXMLExporter().export([track], str(out))

    assert report.beatgrids_written == 0
    assert report.status == "success"
    assert report.errors == ()


# 14b. Export-Befund agy-d_playlist2 Nr. 9 (missing track suppresses orphan neighbor cues)
def test_rekordbox_xml_missing_track_suppresses_orphan_neighbor_cues(tmp_path, monkeypatch):
    a_path = tmp_path / "a.mp3"
    b_path = tmp_path / "b_missing.mp3"
    c_path = tmp_path / "c.mp3"
    a_path.write_bytes(b"a")
    c_path.write_bytes(b"c")

    def _exportable(path):
        tr = make_track(
            filePath=str(path), fileName=path.name, bpm=128.0, duration=240.0,
            mix_in_point=30.0, mix_out_point=200.0,
        )
        tr.beatgrid_status = "verified"
        tr.beatgrid_source = "audio"
        tr.downbeat_confidence = 0.9
        tr.first_downbeat = 0.0
        return tr

    ta, tb, tc = _exportable(a_path), _exportable(b_path), _exportable(c_path)
    plan_ab = TransitionPlan(180.0, 20.0, 180.0, 196.0, 16.0, "blend")
    plan_bc = TransitionPlan(190.0, 25.0, 190.0, 206.0, 16.0, "blend")
    rec_ab = SimpleNamespace(
        index=0, from_track=ta, to_track=tb, plan=plan_ab,
        kandidaten=[{"t_out": 180.0, "t_in": 20.0, "out_a": {"schema": ["S"]}, "in_b": {"schema": ["S"]}}],
    )
    rec_bc = SimpleNamespace(
        index=1, from_track=tb, to_track=tc, plan=plan_bc,
        kandidaten=[{"t_out": 190.0, "t_in": 25.0, "out_a": {"schema": ["S"]}, "in_b": {"schema": ["S"]}}],
    )

    monkeypatch.setattr("hpg_core.exporters.rekordbox_xml_exporter.source_is_available", os.path.isfile)
    fake_xml = _FakeRekordboxXml()
    out = tmp_path / "orphan_cues.xml"
    with patch("hpg_core.exporters.rekordbox_xml_exporter.PYREKORDBOX_AVAILABLE", True), patch(
        "hpg_core.exporters.rekordbox_xml_exporter.RekordboxXml", lambda: fake_xml, create=True
    ):
        report = RekordboxXMLExporter().export([ta, tb, tc], str(out), transitions=[rec_ab, rec_bc])

    assert report.status == "partial"
    assert len(fake_xml.tracks) == 2
    marks_a = [m["Name"] for m in fake_xml.tracks[0].marks]
    marks_c = [m["Name"] for m in fake_xml.tracks[1].marks]
    assert "MIX OUT" not in marks_a
    assert not any("OUT" in name for name in marks_a)
    assert "MIX IN" not in marks_c
    assert not any("IN" in name for name in marks_c)


# 14c. pruef-ui Nr. 1 (late source disappearance during XML write rebuilds without orphan cues)
def test_rekordbox_xml_late_source_disappearance_rebuilds_without_orphan_cues(tmp_path, monkeypatch):
    a_path = tmp_path / "a.mp3"
    b_path = tmp_path / "b_late.mp3"
    c_path = tmp_path / "c.mp3"
    for p in (a_path, b_path, c_path):
        p.write_bytes(b"audio")

    def _exportable(path):
        tr = make_track(
            filePath=str(path), fileName=path.name, bpm=128.0, duration=240.0,
            mix_in_point=30.0, mix_out_point=180.0,
        )
        tr.beatgrid_status = "verified"
        tr.beatgrid_source = "audio"
        tr.downbeat_confidence = 0.9
        tr.first_downbeat = 0.0
        tr.phrase_unit = 16
        tr.bar_position_status = "audio_estimate"
        return tr

    ta, tb, tc = _exportable(a_path), _exportable(b_path), _exportable(c_path)
    plan_ab = TransitionPlan(180.0, 20.0, 180.0, 196.0, 16.0, "smooth_blend")
    plan_bc = TransitionPlan(190.0, 25.0, 190.0, 206.0, 16.0, "smooth_blend")
    rec_ab = SimpleNamespace(
        index=0, from_track=ta, to_track=tb, plan=plan_ab,
        kandidaten=[{"t_out": 180.0, "t_in": 20.0, "out_a": {"schema": ["S"]}, "in_b": {"schema": ["S"]}}],
    )
    rec_bc = SimpleNamespace(
        index=1, from_track=tb, to_track=tc, plan=plan_bc,
        kandidaten=[{"t_out": 190.0, "t_in": 25.0, "out_a": {"schema": ["S"]}, "in_b": {"schema": ["S"]}}],
    )

    b_checks = {"n": 0}

    def late_missing(path):
        if os.path.normcase(path) == os.path.normcase(str(b_path)):
            b_checks["n"] += 1
            return b_checks["n"] == 1  # Erstes Pruefen OK, beim Schreiben weg
        return os.path.isfile(path)

    monkeypatch.setattr("hpg_core.exporters.rekordbox_xml_exporter.source_is_available", late_missing)
    created_xmls = []

    def make_xml():
        inst = _FakeRekordboxXml()
        created_xmls.append(inst)
        return inst

    out = tmp_path / "late_orphan.xml"
    with patch("hpg_core.exporters.rekordbox_xml_exporter.PYREKORDBOX_AVAILABLE", True), patch(
        "hpg_core.exporters.rekordbox_xml_exporter.RekordboxXml", make_xml, create=True
    ):
        report = RekordboxXMLExporter().export([ta, tb, tc], str(out), transitions=[rec_ab, rec_bc])

    assert report.status == "partial"
    final_xml = created_xmls[-1]
    assert len(final_xml.tracks) == 2
    marks_a = [m["Name"] for m in final_xml.tracks[0].marks]
    marks_c = [m["Name"] for m in final_xml.tracks[1].marks]
    assert "MIX OUT" not in marks_a
    assert not any("OUT" in name for name in marks_a)
    assert "MIX IN" not in marks_c
    assert not any("IN" in name for name in marks_c)


# 15. agy-c_rekordbox2 Nr. 7 (saved_set empty set + corrupt JSON -> ValueError)
def test_saved_set_loads_empty_set_and_wraps_corrupt_json_as_value_error(tmp_path):
    empty = PlaylistGenerationResult(
        run_id="empty-run",
        mode="Harmonic Flow",
        tracks=(),
        occurrences=(),
        boundaries=(),
        metrics=(),
        recommendations=(),
        quality=_FrozenMapping(),
        scoring_context=_FrozenMapping(),
        candidate_choice_snapshot=(),
        graph_stats=GraphStats(0, 0, 0, 0, 0, 0, 0, 0),
        path_stats=PathStats(0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0.0),
        bpm_tolerance=3.0,
    )
    empty_path = tmp_path / "empty.hpgset"
    saved_set.save_result(empty_path, empty)
    loaded = saved_set.load_result(empty_path)
    assert loaded.tracks == ()
    assert loaded.recommendations == ()

    for idx, payload in enumerate([
        {"version": 1, "tracks": [], "result": {"type": "UnknownType", "fields": {}}},
        {"version": 1, "tracks": [], "result": {"type": "GraphStats"}},
        {"version": 1, "tracks": [], "result": {"track": 99}},
        {"wrong": True},
        {"version": 1, "tracks": [], "result": {"seq": ["unhashable"], "items": []}},
        {"version": 1, "tracks": [], "result": {"type": ["unhashable"], "fields": {}}},
    ]):
        corrupt = tmp_path / f"corrupt_{idx}.hpgset"
        corrupt.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ValueError):
            saved_set.load_result(corrupt)


def test_key_strip_never_keeps_the_window_wide(qapp):
    overview = KeyOverview()
    overview.resize(900, 400)
    overview.show()
    overview.set_playlist([
        Track(filePath=str(i), fileName=str(i), bpm=140.0, camelotCode=f"{i % 12 + 1}A")
        for i in range(100)])
    qapp.processEvents()
    overview.resize(500, 400)
    qapp.processEvents()
    assert overview.width() == 500
    assert overview._strip.width() <= 500
    overview.close()
