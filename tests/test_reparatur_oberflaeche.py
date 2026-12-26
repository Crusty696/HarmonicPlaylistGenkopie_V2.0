"""Regressionen der Oberfläche: Vorschauquelle, Titelbestand, Audiomeldungen."""
import os
import time
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from PyQt6.QtMultimedia import QMediaPlayer
from PyQt6.QtWidgets import QDialog

import main
from hpg_core import caching, playlist_selection, saved_set
from hpg_core.models import Track
from hpg_core.playlist_selection import retain_membership
from hpg_core.ui import transition_repair
from tests.fixtures.track_factories import make_track
from tests.test_main_workers import _window
from tests.test_transition_repair import make_set


@pytest.fixture
def window(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(main, "get_error_reporter", Mock())
    monkeypatch.setenv("HPG_PLAYLIST_HISTORY_FILE", str(tmp_path / "history.json"))
    return _window(qtbot, monkeypatch)


# --- Befund 3: Vorschau und Quelldatei -------------------------------------

def _replace_same_size(path):
    """Anderer Inhalt am selben Ort, gleiche Größe, mtime wiederhergestellt."""
    before = os.stat(path)
    time.sleep(.05)
    with open(path, "r+b") as handle:
        handle.write(b"B" * before.st_size)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = os.stat(path)
    assert (after.st_size, after.st_mtime_ns, after.st_ino) == (
        before.st_size, before.st_mtime_ns, before.st_ino)


@pytest.fixture
def preview(qtbot, monkeypatch, tmp_path):
    paths = [tmp_path / "a.wav", tmp_path / "b.wav"]
    for path in paths:
        path.write_bytes(b"A" * 500_000)
    transition = NS(
        from_track=Track(filePath=str(paths[0]), fileName="a.wav"),
        to_track=Track(filePath=str(paths[1]), fileName="b.wav"),
        plan=NS(mix_out_a=30., mix_in_b=0., overlap=8.), transition_type="blend")
    panel = main.MixTipsPanel()
    qtbot.addWidget(panel)
    panel._preview_transitions = {0: transition}
    monkeypatch.setattr(panel, "_start_next_preview", Mock())
    spec = NS(mix_out_sec=30., pre_roll_sec=8., crossfade_sec=8.)
    return NS(panel=panel, paths=paths, spec=spec)


@pytest.mark.parametrize("changed", [None, 0, 1])
def test_ram_preview_is_only_reused_for_the_same_source(preview, changed):
    panel = preview.panel
    panel._show_ram_preview(0, b"OLD", [.1], 1., preview.spec)
    if changed is not None:
        _replace_same_size(preview.paths[changed])
    panel._request_preview(0)
    assert bool(panel._ram_preview_cache) is (changed is None)
    assert panel._start_next_preview.called is (changed is not None)


@pytest.mark.parametrize("changed", [False, True])
def test_file_preview_is_only_reused_for_the_same_source(preview, tmp_path, changed):
    panel = preview.panel
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"OLD")
    panel._on_clip_ready(0, str(clip))
    if changed:
        _replace_same_size(preview.paths[0])
    panel._request_preview(0)
    assert bool(panel._preview_cache) is not changed
    assert panel._start_next_preview.called is changed


@pytest.mark.parametrize("changed", [False, True])
def test_playback_start_rejects_a_replaced_source(preview, monkeypatch, changed):
    panel = preview.panel
    panel._show_ram_preview(0, b"OLD", [.1], 1., preview.spec)
    widget = panel._preview_widgets[0]
    play = Mock()
    monkeypatch.setattr(widget._player, "play", play)
    monkeypatch.setattr(widget._player, "playbackState",
                        lambda: QMediaPlayer.PlaybackState.StoppedState)
    if changed:
        _replace_same_size(preview.paths[1])
    widget._toggle_play()
    assert play.called is not changed
    assert (widget._error_msg is not None) is changed


def test_file_preview_keeps_the_signature_of_its_render(preview, monkeypatch, tmp_path):
    """Ein Wechsel direkt nach der Prüfung darf den alten Clip nicht als neu ablegen."""
    panel = preview.panel
    signatures = iter([("render",), ("replaced",)])
    monkeypatch.setattr(panel, "_preview_source_signature", lambda index: next(signatures))
    panel._render_worker = worker = NS(preview_source_signatures={0: ("render",)})
    panel._on_clip_ready(0, str(tmp_path / "clip.wav"), worker)
    panel._render_worker = None
    assert panel._preview_cache_sources[0] == ("render",)


# --- Befund 5: Titelbestand nach übernommenem Vorschlag --------------------

@pytest.fixture
def repair(window, monkeypatch, tmp_path):
    def track(name, bpm=128.):
        path = tmp_path / f"{name}.wav"
        path.touch()
        return make_track(filePath=str(path), fileName=name, bpm=bpm,
                          genre="Techno", detected_genre="Techno")

    def apply(proposal, action="positions", index=(1,)):
        dialog = Mock()
        dialog.exec.return_value = QDialog.DialogCode.Accepted
        dialog.worker = NS(proposal=proposal, proofs=[], removed=set(), verify_audio=False,
                           start=Mock(), isRunning=lambda: False)
        factory = Mock(return_value=dialog)
        monkeypatch.setattr(transition_repair, "TransitionRepairDialog", factory)
        monkeypatch.setattr("hpg_core.verified_playlist._assert_current_observations", Mock())
        window._on_transition_repair_requested(index, action)
        return factory

    tracks = {name: track(name) for name in "ABF"}
    base = make_set(tracks["A"], tracks["B"])
    monkeypatch.setattr(saved_set, "load_result", lambda path: base)
    window.open_saved_set("set.hpgset")
    assert window.current_generation_result is base
    return NS(tracks=tracks, base=base, apply=apply, track=track)


def _names(tracks):
    return "".join(track.fileName for track in tracks)


def test_resort_and_filters_know_the_replacement_from_the_cache(window, repair, monkeypatch):
    repair.apply(make_set(repair.tracks["A"], repair.tracks["F"]))
    assert _names(window.playlist) == "AF"
    assert _names(window.analyzed_raw_tracks) == "ABF"
    assert _names(window._filtered_library({"genre_filter": ["Techno"]})) == "ABF"

    monkeypatch.setattr(main.candidate_choices, "snapshot", dict)
    started = []
    monkeypatch.setattr(main.PlaylistGenerationWorker, "start",
                        lambda worker: started.append(_names(worker.tracks)))
    assert window.regenerate_loaded_playlist()
    assert started == ["AF"]
    window._finish_run(main.RunState.SUCCESS, "Testende")
    window.playlist_worker = None

    # Geladene Sets beziehen Ersatz aus dem Cache. Die aktuelle Auswahl
    # bleibt vom erneuten Einfügen ausgeschlossen.
    dialog = repair.apply(None, "insert", 0)
    assert dialog.call_args.args[3] is None
    assert {playlist_selection.song_key(t) for t in window.playlist} <= dialog.return_value.worker.excluded


def test_inserted_title_is_known_and_going_back_loses_nothing(window, repair):
    tracks = repair.tracks
    repair.apply(make_set(tracks["A"], tracks["F"], tracks["B"]), "insert", 0)
    assert _names(window.analyzed_raw_tracks) == "ABF"
    repair.apply(repair.base)
    assert _names(window.analyzed_raw_tracks) == "ABF"
    assert retain_membership(window.analyzed_raw_tracks, window.playlist) == [tracks["A"], tracks["B"]]


def test_known_replacement_is_updated_without_a_duplicate(window, repair):
    newer_a, older_f = repair.track("A", 129.), repair.track("F", 129.)
    window.analyzed_raw_tracks = [newer_a, repair.tracks["B"], older_f]
    repair.apply(make_set(repair.tracks["A"], repair.tracks["F"]))
    first, second, third = window.analyzed_raw_tracks
    assert first is newer_a  # im Set geblieben: die Analyse im Bestand gilt weiter
    assert second is repair.tracks["B"]
    assert third is repair.tracks["F"]


def test_failed_publication_keeps_the_pool(window, repair, monkeypatch):
    monkeypatch.setattr(main.QMessageBox, "warning", Mock())
    monkeypatch.setattr(window, "_publiziere_generation_result", Mock(side_effect=RuntimeError("x")))
    repair.apply(make_set(repair.tracks["A"], repair.tracks["F"]))
    main.QMessageBox.warning.assert_called_once()
    assert _names(window.analyzed_raw_tracks) == "AB"


# --- Befund 10 und Drei Sets: ehrliche Audiomeldungen ----------------------

def _evidence(expected, *, technical=True, full=False):
    return dict(rendered_transitions=expected, expected_transitions=expected,
                unknown_harmony_transitions=0, unconfirmed_harmony_windows=0 if full else 5,
                unconfirmed_barphase_transitions=0 if full else expected,
                unconfirmed_phraseperiod_transitions=0 if full else expected,
                unconfirmed_phraseorigin_transitions=0 if full else expected,
                unconfirmed_source_proof_transitions=0 if technical else 1,
                technically_confirmed=technical, fully_confirmed=full)


def _finish(window, tmp_path, count, evidence):
    tracks = []
    for number in range(count):
        path = tmp_path / f"{number}.wav"
        path.touch()
        tracks.append(make_track(filePath=str(path), fileName=str(number), bpm=128.))
    result = make_set(*tracks)
    window._set_run_state(main.RunState.PLAYLIST)
    worker = NS(verify_audio=True, audio_evidence=evidence, finalize_run=True, ai_failure="", isRunning=lambda: False)
    window.playlist_worker = worker
    window._on_playlist_generation_done(result, worker)
    window.playlist_worker = None
    return window.status_bar.status_label.text()


def test_single_title_reports_no_transition_instead_of_a_passed_check(window, tmp_path):
    text = _finish(window, tmp_path, 1, _evidence(0, technical=False))
    assert "kein Übergang zu prüfen" in text
    assert "bestanden" not in text.lower()
    assert window.run_state == main.RunState.SUCCESS


@pytest.mark.parametrize("full,state", [(False, main.RunState.PARTIAL), (True, main.RunState.SUCCESS)])
def test_normal_set_keeps_its_audio_message(window, tmp_path, full, state):
    text = _finish(window, tmp_path, 3, _evidence(2, full=full))
    assert "bestanden" in text
    assert window.run_state == state


@pytest.fixture
def collection(window, monkeypatch, tmp_path):
    monkeypatch.setattr(main.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(main.M3U8Exporter, "export", Mock(return_value=NS(status="success")))
    monkeypatch.setattr(saved_set, "save_result", Mock())
    monkeypatch.setattr(playlist_selection, "record_successful_export", Mock())
    monkeypatch.setattr(window, "grab", Mock())
    monkeypatch.setattr(main.QTimer, "singleShot", Mock())
    window._run_settings = {"collection_set_length": 15}
    return window


def test_three_sets_are_saved_when_technically_confirmed(collection, tmp_path):
    for length in (15, 30, 100):
        text = _finish(collection, tmp_path, length, _evidence(length - 1))
        if length < 100:
            assert collection.run_state == main.RunState.PLAYLIST, text
            assert collection._run_is_active()
            assert collection._run_settings["collection_set_length"] == {15: 30, 30: 100}[length]
        else:
            assert collection.run_state == main.RunState.SUCCESS, text
            assert "icht musikalisch bestätigt" in text
    lengths = [len(call.args[0]) for call in main.M3U8Exporter.export.call_args_list]
    assert lengths == [15, 30, 100]
    assert saved_set.save_result.call_count == 3
    # Schlussmeldung nennt die Summe aller drei Sets.
    assert "Drei Sets gespeichert" in text
    assert "Harmonie 15" in text and "Takt 142" in text and "Phrasen 142" in text
    assert not collection._run_is_active()


def test_fully_confirmed_sets_mention_no_gap(collection, tmp_path):
    for length in (15, 30, 100):
        text = _finish(collection, tmp_path, length, _evidence(length - 1, full=True))
    assert "Drei Sets gespeichert" in text and "icht musikalisch" not in text


def test_unproven_followup_set_is_not_saved_and_releases_the_app(collection, tmp_path):
    _finish(collection, tmp_path, 15, _evidence(14))
    text = _finish(collection, tmp_path, 30, _evidence(29, technical=False))
    assert "nicht gespeichert" in text
    assert collection.run_state == main.RunState.PARTIAL
    assert main.M3U8Exporter.export.call_count == 1
    # Der schon gespeicherte erste Satz ist verbucht, die App bleibt bedienbar.
    playlist_selection.record_successful_export.assert_called_once()
    assert not collection._run_is_active()
