"""Offbeat ist ein weiterer Filter. Die anderen Freigaben bleiben bestehen."""
from types import SimpleNamespace

import numpy as np
import pytest

import main
from hpg_core import offbeat, offbeat_model
from hpg_core.hearing_smoke import _check_offbeat_model
from tests.test_gui_einbau import _window


def _entry(status, genre="Psytrance", bpm=137):
    return SimpleNamespace(
        genre=genre, bpm=bpm, _offbeat_result=(status, ()),
    )


@pytest.mark.parametrize("mode,expected", [
    ("off", [0, 1, 2, 3, 4]), ("show", [0, 1, 2, 3, 4]),
    ("strict", [0]), ("mixed", [0, 1]),
])
def test_playlist_intersection(mode, expected):
    tracks = [_entry("offbeat"), _entry("mixed"), _entry("other"), _entry("unknown"),
              SimpleNamespace(genre="Psytrance", bpm=137), _entry("offbeat", bpm=141),
              _entry("offbeat", genre="Techno")]
    window = SimpleNamespace(analyzed_raw_tracks=tracks)
    settings = dict(genre_filter=["Psytrance"], bpm_values=[137.], offbeat_mode=mode)
    selected = main.MainWindow._filtered_library(window, settings)
    assert selected == [tracks[i] for i in expected]
    if mode in ("mixed", "strict"):
        assert main.MainWindow._filtered_library(window, dict(settings, genre_filter=[])) == selected


def test_off_never_opens_a_sidecar_or_reuses_old_results(monkeypatch):
    from hpg_core import offbeat_cache
    monkeypatch.setattr(offbeat_cache, "OffbeatCache", lambda: pytest.fail("Cache geöffnet"))
    tracks = [_entry("mixed"), _entry("offbeat")]
    assert offbeat.analyze(tracks, {}, lambda: False, pytest.fail) == ""
    assert not any(hasattr(track, "_offbeat_result") for track in tracks)


@pytest.mark.parametrize("sets", [True, False])
def test_contradictory_filters_stop_before_the_worker(qtbot, monkeypatch, tmp_path, sets):
    window = _window(qtbot, monkeypatch, tmp_path)
    panel = window.library_panel
    panel.current_folder = str(tmp_path)
    panel._genre_want = None
    row = panel.track_filter
    row.set_tracks([_entry("offbeat"), _entry("other", genre="Techno")])
    row._buttons["Techno"].setChecked(not sets)
    row.restore_offbeat_mode("strict")
    panel.three_sets_box.setChecked(sets)
    messages = []
    monkeypatch.setattr(main.QMessageBox, "information", lambda *a: messages.append(a[2]))
    assert not window.start_analysis()
    assert "Offbeat" in messages[-1] and window.worker is None


def test_model_signal_and_invalid_features():
    assert _check_offbeat_model()
    for features in (np.empty((0, 2, 3, 124)), np.zeros((3, 124)), np.full((3, 2, 3, 124), np.nan)):
        with pytest.raises(ValueError):
            offbeat_model.predict(features)
