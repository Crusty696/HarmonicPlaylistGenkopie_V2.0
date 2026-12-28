"""Markierter Teilersatz vom Qt-Dialog bis zum Export mit synthetischem PCM."""
from dataclasses import asdict, replace
from pathlib import Path
from time import monotonic

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox, QTableWidgetSelectionRange

from hpg_core import verified_playlist
from hpg_core.genres import genre_world
from hpg_core.playlist_selection import (
    load_last_songs, load_transition_rotation, record_generated_transitions,
    record_last_songs, song_key, transition_history_key,
)
from hpg_core.saved_set import load_result
from hpg_core.transition_renderer import _source_state
from hpg_core.ui.transition_repair import TransitionRepairDialog
from tests.fixtures.track_factories import make_track
from tests.test_leitung6_t15n import window
from tests.test_leitung17_t15r import _synthetic_session
from tests.test_transition_repair import make_set


def _track(folder, name, bpm, genre):
    source = folder / f"{name}.wav"
    source.write_bytes(name.encode("ascii"))
    e_minor = name in ("B", "D", "W", "Z", "X")
    track = make_track(filePath=str(source), fileName=source.name, title=name, artist=f"DJ {name}",
                       keyNote="E" if e_minor else "A", camelotCode="9A" if e_minor else "8A",
                       genre=genre, detected_genre=genre, bpm=bpm,
                       analysis_mode="librosa_full_or_tail", bar_position_status="audio_estimate",
                       beatgrid_max_phase_error_ms=1.)
    for point in track.mix_in_candidates + track.mix_out_candidates:
        point.provenance = "synthetic"
        point.confidence = 1.
        point.timbre_fingerprint_lokal = [1.] * 13
    for section in track.sections:
        for side in ("start", "end"):
            section[side + "_bar"] = round(section[side + "_time"] * bpm / 240)
    return track


@pytest.mark.gui
@pytest.mark.parametrize("world,mode,start,step", [
    ("Techno", "Warm-Up", 126., .5),
    ("Psytrance", "Cool-Down", 142., -.5),
])
@pytest.mark.parametrize("changed", [False, True], ids=["stable", "changed_E"])
def test_positions_dialog(window, tmp_path, monkeypatch, world, mode, start, step, changed):
    monkeypatch.setattr(verified_playlist, "_render_session", _synthetic_session)
    other = "Psytrance" if world == "Techno" else "Techno"
    # W würde die Quote verletzen, Z die Richtung. Y steht vor X im Ersatzpool.
    tracks = {name: _track(tmp_path, name, start + step * offset, other if name == "Z" else world)
              for name, offset in zip("ABCDEWZYX", (0, 1, 2, 3, 4, 1, 1, 2, 1), strict=True)}
    base = replace(make_set(*(tracks[k] for k in "ABCDE")), mode=mode)
    window._publish_with_settings(base, {"verify_audio": False})
    window.library_panel.verify_audio_box.setChecked(False)
    window._repair_library = tuple(tracks.values())
    songs = window._last_songs_file()
    pairs = window._transition_history_file()
    previous = tuple(song_key(tracks[k]) for k in "ADW")
    record_last_songs(songs, base.tracks, before=previous)
    record_generated_transitions(pairs, base)
    original = songs.read_bytes(), pairs.read_bytes()
    table = window.playlist_panel.table
    table.clearSelection()
    table.setRangeSelected(QTableWidgetSelectionRange(1, 0, 2, table.columnCount() - 1), True)
    observed = {}
    timer = QTimer(window)
    deadline = monotonic() + 15

    def confirm():
        dialog = QApplication.activeModalWidget()
        if not isinstance(dialog, TransitionRepairDialog):
            return
        if not dialog.apply_button.isEnabled():
            if dialog.worker.error or monotonic() > deadline:
                observed["error"] = dialog.worker.error or dialog.message.text()
                dialog.reject()
            return
        timer.stop()
        worker = dialog.worker
        observed.update(proposal=worker.proposal, proofs=worker.proofs,
                        previous=worker.previous, verified=worker.verify_audio,
                        text=dialog.message.text(), current=window.current_generation_result,
                        history=(songs.read_bytes(), pairs.read_bytes()))
        if changed:
            Path(tracks["E"].filePath).write_bytes(b"new E before confirmation")
        dialog.apply_button.click()

    timer.timeout.connect(confirm)
    timer.start(10)
    try:
        window.playlist_panel.replace_button.click()
    finally:
        timer.stop()
    assert "proposal" in observed, observed
    assert observed["current"] is base and observed["history"] == original
    assert observed["verified"] and observed["previous"] == set(previous)
    assert "Alle 4 Übergänge technisch geprüft" in observed["text"]
    result = observed["proposal"]
    assert [t.title for t in result.tracks] == list("AXYDE")
    assert all(genre_world(t) == world for t in result.tracks)
    assert all((b.bpm - a.bpm) * step > 0 for a, b in zip(result.tracks, result.tracks[1:]))
    assert len({song_key(t) for t in result.tracks} - set(previous)) == 3
    for i in (0, 3, 4):
        assert result.occurrences[i] == base.occurrences[i]
    assert result.recommendations[3].plan == base.recommendations[3].plan
    assert len(observed["proofs"]) == 4
    for i, proof in enumerate(observed["proofs"]):
        assert proof["plan_snapshot"] == asdict(result.recommendations[i].plan)
        assert proof["source_proof_status"] == "source_and_pcm_bound"
        assert proof["source_state_before"] == proof["source_state_after"]
        for j, track in enumerate(result.tracks[i:i + 2]):
            assert (proof["source_state_after"][j] != _source_state(track.filePath)) == (
                changed and track.title == "E")

    if changed:
        QMessageBox.warning.assert_called_once()
        assert "E.wav" in QMessageBox.warning.call_args.args[2]
        assert window.current_generation_result is base
        assert (songs.read_bytes(), pairs.read_bytes()) == original
        assert not window._replacement_excluded
        return
    QMessageBox.warning.assert_not_called()
    assert window.current_generation_result is result
    assert window._replacement_excluded == {song_key(tracks[k]) for k in "BC"}
    assert set(load_last_songs(songs)) == {song_key(tracks[k]) for k in "ABCDEXY"}
    assert load_last_songs(songs, before=True) == previous
    counts, order = load_transition_rotation(pairs)
    assert counts == {transition_history_key(tracks[a], tracks[b]): 1
                      for a, b in ("AB", "BC", "CD", "DE", "AX", "XY", "YD")}
    assert order == tuple(transition_history_key(t, t)[0] for t in result.tracks)
    target = tmp_path / "after.m3u8"
    assert window.playlist_panel.export_button.isEnabled()
    window._export_m3u8(str(target))
    lines = target.read_text(encoding="utf-8-sig").splitlines()
    assert [Path(line).stem for line in lines if line and not line.startswith("#")] == list("AXYDE")
    restored = load_result(target.with_suffix(".hpgset"))
    assert [t.title for t in restored.tracks] == list("AXYDE")
    assert [r.plan for r in restored.recommendations] == [r.plan for r in result.recommendations]
