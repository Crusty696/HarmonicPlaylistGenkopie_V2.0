"""Hörtest-Ordner und vollständige Übergabe unabhängig von der Playlist."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import main
from hpg_core.config import LIBRARY_EXTRA_LIST_NAME
from hpg_core.models import Track
from tests.test_main_workers import _window


@pytest.mark.parametrize("invalid_filter", [False, True])
def test_hearing_uses_only_selected_folder(qtbot, monkeypatch, tmp_path, invalid_filter):
    w = _window(qtbot, monkeypatch)
    root = tmp_path / "auswahl"
    root.mkdir()
    outside = tmp_path / "fremd.wav"
    inside = root / "innen.wav"
    outside.touch()
    inside.touch()
    (root / LIBRARY_EXTRA_LIST_NAME).write_text(str(outside), encoding="utf8")
    w.library_panel.current_folder = str(root)
    if invalid_filter:
        w.library_panel.track_filter.bpm_values.setText("14x")
    seen = []

    def analyze(files, **kwargs):
        seen.extend(files)
        return [Track(str(inside), inside.name, bpm=128., duration=60.,
                      analysis_mode="librosa_full_or_tail")]

    prepare = Mock()
    monkeypatch.setattr(w, "_start_hearing_worker", prepare)
    monkeypatch.setattr(main, "ParallelAnalyzer", lambda **kw: SimpleNamespace(analyze_files=analyze))
    monkeypatch.setattr(main, "apply_resource_limits", lambda tracks: tracks)
    monkeypatch.setattr(main, "get_error_reporter", Mock())
    assert w.start_analysis(_hearing_config=SimpleNamespace(source_roots=(root,)))
    qtbot.waitUntil(lambda: w.worker is None and w._hearing_analysis_pending is None)
    assert seen == [str(inside)]
    assert w.run_state == main.RunState.SUCCESS
    prepare.assert_called_once()
    assert len(prepare.call_args.args[0].managed_metadata) == 1
    if invalid_filter:
        assert w.library_panel.track_filter.bpm_values.text() == "14x"
        assert not w.start_analysis()


def test_hearing_rejects_shorter_frozen_list(qtbot, monkeypatch, tmp_path):
    from hpg_core.hearing_managed import freeze_tracks
    w = _window(qtbot, monkeypatch)
    root = tmp_path / "musik"
    root.mkdir()
    w.worker = Mock(folder_path=str(root), scan_count=2, prepare_only=False)
    w.worker.isRunning.return_value = False
    w._hearing_analysis_pending = (None, w.worker, w._run_id)
    tracks = [Track(str(p), p.name, bpm=128., duration=120., analysis_mode="librosa_full_or_tail")
              for p in (root / "innen.wav", tmp_path / "extern.wav")]
    assert len(freeze_tracks(tracks, root)) == 1
    w.analysis_finished(tracks, {}, w.worker)
    assert w.run_state == main.RunState.ERROR
    assert w._hearing_analysis_snapshot is None


@pytest.mark.parametrize("cancel", [False, True])
def test_handoff_blocks_preview_and_edits_until_release(qtbot, monkeypatch, cancel):
    w = _window(qtbot, monkeypatch)
    source = Mock()
    source.isRunning.return_value = False
    w.worker = source
    w.playlist = [Track("one.wav", "one.wav", bpm=128.)]
    w.current_generation_result = Mock()
    w._hearing_analysis_pending = (None, source, w._run_id)
    w._set_run_state(main.RunState.ERROR)
    request = Mock()
    monkeypatch.setattr(w.mix_tips_panel, "_request_preview", request)
    monkeypatch.setattr(w, "_show_transition", Mock())
    w._open_transition_preview(0)
    request.assert_not_called()
    assert not w._can_replace_marked_tracks()
    assert not w.playlist_panel.replace_button.isEnabled()
    if cancel:
        w._cancel_hearing_work()
    w._cleanup_analysis_worker(source)
    assert w._hearing_analysis_pending is None
    assert not w._run_is_active()
    assert w.playlist_panel.replace_button.isEnabled()
    w._open_transition_preview(0)
    request.assert_called_once_with(0)
