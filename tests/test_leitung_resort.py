"""Ctrl+R darf die Filter eines anderen Ordners nicht überschreiben."""
from unittest.mock import Mock

import pytest

import main
from tests.fixtures.track_factories import make_track
from tests.test_gui_einbau import _window


@pytest.fixture
def ready(qtbot, monkeypatch, tmp_path):
    w = _window(qtbot, monkeypatch, tmp_path)
    w.playlist = w.analyzed_raw_tracks = [
        make_track(filePath=str(tmp_path / f"{i}.wav"), fileName=str(i),
                   genre="Techno", detected_genre="Techno", bpm=128.)
        for i in range(2)]
    monkeypatch.setattr(main.PlaylistGenerationWorker, "start", lambda worker: None)
    monkeypatch.setattr(main.candidate_choices, "snapshot", dict)
    return w


@pytest.mark.parametrize("pending", [True, False])
def test_old_playlist_does_not_replace_new_folder_filter(ready, tmp_path, monkeypatch, pending):
    p = ready.library_panel
    p.track_filter.set_tracks(ready.playlist)
    p.track_filter._buttons["Techno"].setChecked(True)
    new_tracks = [ready.playlist[0], make_track(genre="Psytrance", detected_genre="Psytrance", bpm=140.)]
    monkeypatch.setattr(main, "cached_folder_tracks", lambda _: new_tracks)
    p.set_folder_path(str(tmp_path))
    p._genre_read[0].join(timeout=2)
    if not pending:
        p._poll_genre_read()
    assert ready.regenerate_loaded_playlist()
    if pending:
        assert p._genre_want is not None
        p._poll_genre_read()
    assert set(p.track_filter._buttons) == {"Techno", "Psytrance"}
    assert p.track_filter._buttons["Techno"].isChecked()
    assert not p.track_filter._buttons["Psytrance"].isChecked()


@pytest.mark.parametrize("error", [PermissionError, TimeoutError, RuntimeError])
def test_unavailable_settings_do_not_start_resort(ready, monkeypatch, error):
    failure = Mock(side_effect=error("nicht verfügbar"))
    if error is RuntimeError:
        monkeypatch.setattr(main, "resolve_run_scoring_context", failure)
    else:
        monkeypatch.setattr(main.candidate_choices, "snapshot", failure)
    before = ready._run_settings
    assert not ready.regenerate_loaded_playlist()
    assert ready._run_settings is before
    assert ready.playlist_worker is None
    assert "Neusortieren nicht gestartet: nicht verfügbar" in ready.status_bar.status_label.text()


@pytest.mark.parametrize("action", ["start_analysis", "regenerate_loaded_playlist"])
def test_pending_hearing_cleanup_owns_run_until_prepare(
        ready, tmp_path, monkeypatch, action):
    from hpg_core.hearing_managed import managed_config

    config = managed_config(tmp_path, mode="einzel")
    ready.library_panel.current_folder = str(tmp_path)
    old = Mock()
    old.isRunning.return_value = False
    ready.worker = old
    ready._run_id = 17
    ready._hearing_analysis_pending = (config, old, ready._run_id)
    ready._hearing_analysis_snapshot = (str(tmp_path), ("metadata",), ready._run_id)
    ready._set_run_state(main.RunState.SUCCESS)
    monkeypatch.setattr(main.AnalysisWorker, "start", lambda worker: None)
    prepare = Mock()
    monkeypatch.setattr(ready, "_start_hearing_worker", prepare)
    assert not getattr(ready, action)()
    assert ready.worker is old
    assert ready.playlist_worker is None
    assert ready._run_id == 17
    ready._cleanup_analysis_worker(old)
    assert ready.worker is None and ready._hearing_analysis_pending is None
    prepare.assert_called_once()
    assert prepare.call_args.args[1] == "prepare"


@pytest.mark.parametrize("state", [main.RunState.ERROR, main.RunState.CANCELLED])
@pytest.mark.parametrize("ranking", [False, True])
def test_failed_resort_keeps_settings_of_loaded_set(ready, monkeypatch, tmp_path, state, ranking):
    from hpg_core.saved_set import save_result
    from tests.test_transition_repair import make_set

    path = tmp_path / "set.hpgset"
    source = tmp_path / "one.wav"
    source.touch()
    from hpg_core.models import Track
    save_result(path, make_set(Track(str(source), source.name, duration=120., bpm=128.,
                                     analysis_mode="librosa_full_or_tail")))
    monkeypatch.setattr(main.QMessageBox, "warning", lambda _, title, text: pytest.fail(text))
    ready.open_saved_set(str(path))
    assert ready._replacement_from_cache
    ready.library_panel.verify_audio_box.setChecked(True)
    if ranking:
        ready._refresh_hearing_ranking()
    else:
        assert ready.regenerate_loaded_playlist()
    assert ready.playlist_worker is not None and ready._run_settings["verify_audio"]
    ready._finish_run(state, "abgebrochen")
    ready.library_panel.verify_audio_box.setChecked(False)
    assert not ready._requires_audio_verification()
    assert ready._run_settings is None


def test_resort_preserves_membership_despite_unused_filter(ready):
    ready.library_panel.track_filter.bpm_values.setText("14x")
    assert ready.regenerate_loaded_playlist()
    assert len(ready.playlist_worker.tracks) == 2
    assert ready.library_panel.track_filter.bpm_values.text() == "14x"
