"""Der Rekordbox-Hinweis gehört zum zuletzt angezeigten Analyseergebnis."""

import pytest

import main
from hpg_core.models import Track
from hpg_core.playlist import generate_playlist_result
from hpg_core.saved_set import save_result
from tests.test_main_workers import _coverage, _window


@pytest.mark.parametrize("case", ["available", "missing_source", "invalid_set"])
def test_open_set_clears_previous_coverage_only_on_success(qtbot, monkeypatch, tmp_path, case):
    window = _window(qtbot, monkeypatch)
    window._on_rekordbox_coverage(_coverage(without_analysis=19, examples_without_analysis=["alt.wav"]))
    hint = window.status_bar.hint_label
    previous = hint.text(), hint.toolTip()
    assert not hint.isHidden() and "19/34" in previous[0] and "alt.wav" in previous[1]
    warnings = []
    monkeypatch.setattr(main.QMessageBox, "warning", lambda _, title, text: warnings.append(title))
    path = tmp_path / "neu.hpgset"
    if case == "invalid_set":
        path.write_bytes(b"invalid")
        window.open_saved_set(str(path))
        assert warnings == ["Set konnte nicht geöffnet werden"]
        assert not hint.isHidden() and (hint.text(), hint.toolTip()) == previous
        return

    source = tmp_path / "neu.wav"
    if case == "available":
        source.write_bytes(b"fixture")
    track = Track(str(source), source.name, duration=120., bpm=128., analysis_mode="librosa_full_or_tail")
    result = generate_playlist_result([track], "Peak-Time", candidate_choice_snapshot={})
    save_result(path, result)
    window.open_saved_set(str(path))
    assert not warnings and window.current_generation_result == result
    status = window.status_bar.status_label.text()
    assert "Gespeicherte Playlist geladen" in status
    assert ("Export gesperrt" in status) == (case == "missing_source")
    assert hint.isHidden() and hint.text() == "" and hint.toolTip() == ""
