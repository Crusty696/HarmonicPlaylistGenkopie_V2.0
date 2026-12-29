"""Qt-Veröffentlichung einer kurzen Reserve zwischen zwei abweichenden Wahlen."""

import io
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf
from PyQt6.QtCore import Qt

import main
from hpg_core import candidate_choices, render_selection, render_selection_worker
from hpg_core.playlist import _build_generation_result
from hpg_core.transition_renderer import TransitionLoudnessError
from tests.test_collection_main_integration import window
from tests.test_pair_candidates import _grid, _track_mit_kandidaten, _voll
from tests.test_transition_repair import make_set


def _vier_titel(tmp_path, invalid_field):
    entry, exit_time = (round(n * _grid(), 3) for n in (3, 6))
    tracks = []
    for name in "ABCD":
        path = tmp_path / f"{name}.wav"
        path.write_bytes(name.encode("ascii"))
        track = _track_mit_kandidaten(str(path), ins=[_voll(entry)], outs=[_voll(exit_time)])
        track.beatgrid_source = "rekordbox"
        track.phrases = [dict(start_s=0., end_s=track.duration, label="Chorus", mood=1)]
        track.phrase_grid = [0., entry, exit_time]
        tracks.append(track)

    normal = make_set(*tracks)
    choices, pinned = {}, {}
    for index, edge in enumerate(normal.boundaries):
        a, b = tracks[index:index + 2]
        pinned[index] = next(c for c in edge.snapshots if c.blend_bars == 16)
        # A→B und C→D haben eine echte 32-Takt-Wahl, aktiv bleiben 16 Takte.
        bars = 8 if index == 1 else 32
        choice = dict(version=2, bpm_a=a.bpm, bpm_b=b.bpm, t_out=exit_time,
                      t_in=entry, blend_bars=bars, overlap_sec=bars * 240 / a.bpm)
        if index == 1:
            choice[invalid_field] += 1
        choices[candidate_choices.schluessel(a.filePath, b.filePath)] = choice
    base = _build_generation_result(
        run_id=normal.run_id, mode=normal.mode, occurrences=normal.occurrences,
        input_tracks=4, invalid_bpm_excluded=0, bpm_tolerance=normal.bpm_tolerance,
        context=normal.scoring_context_dict(), choice_snapshot=choices, preferred=pinned)
    assert [e.selected.blend_bars for e in base.boundaries] == [16, 16, 16]
    assert all(c.blend_bars != 8 for c in base.boundaries[1].snapshots)
    for neighbor in base.boundaries[::2]:
        assert [c.blend_bars for c in neighbor.snapshots if dict(c.flags)["gespeicherte_wahl"]] == [32]
    return base, choices


@pytest.mark.parametrize("invalid_field", ["bpm_a", "overlap_sec"])
def test_qt_kurzreserve_mit_abweichenden_nachbarwahlen(window, qtbot, tmp_path, monkeypatch, invalid_field):
    base, choices = _vier_titel(tmp_path, invalid_field)
    save = Mock(side_effect=AssertionError("Automatische Reserve darf keine Wahl speichern"))
    monkeypatch.setattr(candidate_choices, "merke", save)
    window.library_panel.verify_audio_box.setChecked(False)
    window._publish_with_settings(base, {"verify_audio": True})
    original = window.mix_tips_panel
    original._ensure_card(1)
    attempts = []
    buffer = io.BytesIO()
    sf.write(buffer, np.full((4410, 2), .5, dtype="float32"), 44100, format="WAV")
    audible = buffer.getvalue()
    short = 8 * 240 / base.tracks[1].bpm

    def render(spec, sources, **kwargs):
        attempts.append(spec["crossfade_sec"])
        if spec["crossfade_sec"] > short + 1e-6:
            raise TransitionLoudnessError("Lange Blende abgelehnt")
        return audible, {}

    # Echter Qt-Worker und Kindfunktion. Nur Prozessgrenze und Audio ersetzen.
    reserve = render_selection.render_with_reserve
    monkeypatch.setattr(render_selection, "render_with_reserve",
                        lambda *args, **kw: reserve(*args, render=render, **kw))
    mp = Mock()
    monkeypatch.setattr(render_selection_worker, "multiprocessing", mp)
    ctx = mp.get_context.return_value
    receiver, sender = Mock(), Mock()
    ctx.Pipe.return_value = receiver, sender
    process = ctx.Process.return_value
    process.is_alive.return_value = False
    process.exitcode = 0

    def start():
        job = ctx.Process.call_args.kwargs
        job["target"](*job["args"])
        receiver.recv.return_value = sender.send.call_args.args[0]

    process.start.side_effect = start
    original._preview_buttons[1].click()
    qtbot.waitUntil(lambda: not original._render_workers, timeout=5000)
    assert ctx.Process.call_args.kwargs["args"][-1] is True
    assert attempts[0] == pytest.approx(base.boundaries[1].selected.overlap_sec)
    assert attempts[-1] == pytest.approx(short)
    assert window.run_state == main.RunState.SUCCESS, window.status_bar.status_label.text()
    panel = window.mix_tips_panel
    assert panel is not original
    result = window.current_generation_result
    assert panel._generation_result is window.playlist_panel.generation_result is result
    assert result.candidate_choice_snapshot_dict() == choices
    assert result.boundaries[::2] == base.boundaries[::2]
    assert result.path_stats.saved_present == result.graph_stats.saved_present == 3
    assert result.path_stats.saved_honored == 0
    active = result.boundaries[1].selected
    assert active.blend_bars == 8
    flags = dict(active.flags)
    assert flags["gespeicherte_wahl_ungueltig"] and not flags["gespeicherte_wahl"]
    assert flags["gespeicherte_wahl_grund"] == invalid_field + "_abweichung"
    failed = {c.overlap_sec for c in result.boundaries[1].snapshots if c.key in panel.failed_checks(1)}
    assert failed == {c.overlap_sec for c in result.boundaries[1].snapshots} & set(attempts[:-1]) != set()
    assert panel._ram_preview_cache[1][0] == audible
    assert panel._ram_preview_cache[1][3].crossfade_sec == active.overlap_sec
    assert panel._preview_buttons[1].text() == "Vorschau geladen"
    for index, edge in enumerate(result.boundaries):
        panel._ensure_card(index)
        table = panel._kandidaten_tabellen[index]
        marked = [row for row in range(table.rowCount()) if "✓" in table.item(row, 0).text()]
        assert len(marked) == 1
        row = marked[0]
        assert table.item(row, 0).isSelected()
        assert table.item(row, 4).text() == f"{edge.selected.blend_bars} Takte"
        key = table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        assert window._tuple_key(key) == edge.selected.key
        assert not panel._candidate_buttons[index].isEnabled()
        assert window.playlist_panel.transition_recommendations[index].plan == edge.recommendation.plan
    save.assert_not_called()
