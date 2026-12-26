"""Ctrl+O und echtes Qt-Reorder ohne Audioprüfung im gespeicherten Set."""

import pytest
from PyQt6.QtCore import QModelIndex, Qt
from PyQt6.QtGui import QKeySequence

import main
from hpg_core.genres import genre_world
from hpg_core.saved_set import save_result
from hpg_core.models import Track
from tests.test_collection_main_integration import window
from tests.test_transition_repair import make_set


@pytest.mark.parametrize("worlds", [
    pytest.param(("Techno", "Techno", "Psytrance", "Psytrance"), id="gemischt"),
    pytest.param(("Techno",) * 4, id="techno"),
    pytest.param(("Psytrance",) * 4, id="psytrance"),
])
def test_ctrl_o_drag_ohne_audio(window, tmp_path, monkeypatch, worlds):
    monkeypatch.setenv("HPG_TOLERANCES_FILE", str(tmp_path / "tolerances.json"))
    tracks = []
    for name, world in zip("ABCD", worlds, strict=True):
        source = tmp_path / f"{name}.wav"
        source.touch()
        tracks.append(Track(filePath=str(source), fileName=source.name, title=name,
                            genre=world, detected_genre=world, bpm=132., duration=240.,
                            analysis_mode="librosa_full_or_tail"))
    path = tmp_path / "alt.hpgset"
    save_result(path, make_set(*tracks))
    monkeypatch.setattr(main.QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    monkeypatch.setattr(main.QMessageBox, "information", lambda *_: None)
    warnings = []
    monkeypatch.setattr(main.QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    next(action for action in window.menuBar().actions()
         if action.shortcut() == QKeySequence("Ctrl+O")).trigger()
    base = window.current_generation_result
    assert base is not None and window._replacement_from_cache, warnings
    assert tuple(genre_world(t) for t in base.tracks) == worlds
    assert [t.title for t in base.tracks] == list("ABCD")
    window.library_panel.verify_audio_box.setChecked(False)
    assert not window._requires_audio_verification()

    panel = window.playlist_panel
    requested = []
    panel.playlist_reordered.connect(requested.append)
    assert panel.table.model().moveRows(QModelIndex(), 2, 1, QModelIndex(), 1)
    ids = [item.occurrence_id for item in base.occurrences]
    assert requested == [(ids[0], ids[2], ids[1], ids[3])]

    mixed = len(set(worlds)) > 1
    expected = list("ABCD" if mixed else "ACBD")
    result = window.current_generation_result
    assert [t.title for t in result.tracks] == expected
    assert [t.title for t in window.playlist] == expected
    assert (result is base) == mixed
    status = window.status_bar.status_label.text()
    if mixed:
        assert status == "Die Auswahl enthält Techno und Psytrance. Bitte unter „Filter“ eine Richtung wählen."
    else:
        assert status.startswith("Playlist umsortiert")
    table = window.playlist_panel.table
    assert [table.item(row, main.PlaylistColumn.TITLE).data(Qt.ItemDataRole.UserRole)
            for row in range(table.rowCount())] == (ids if mixed else list(requested[0]))
