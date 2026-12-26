"""Gespeicherte Übergänge müssen die tatsächlichen Nachbarn eindeutig benennen."""
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QMessageBox

from hpg_core import candidate_choices
from hpg_core.playlist import rebuild_result_for_order
from hpg_core.saved_set import load_result, save_result
from tests.fixtures.track_factories import make_track
from tests.test_leitung6_t15n import window
from tests.test_leitung14_t15n import tracks
from tests.test_transition_repair import make_set


def _broken_references(tmp_path, tracks, case):
    path = tmp_path / "ABC.hpgset"
    save_result(path, make_set(*(tracks[k] for k in "ABC")))
    data = json.loads(path.read_text(encoding="utf8"))
    fields = data["result"]["fields"]
    first, second = [r["fields"] for r in fields["recommendations"]["items"]]
    assert first["to_occurrence_id"] == second["from_occurrence_id"]
    assert first["to_occurrence_id"] != second["to_occurrence_id"]
    if case == "A_to_C":
        first["to_occurrence_id"] = second["to_occurrence_id"]
    else:
        # Sämtliche Verweise bleiben positionsgleich. Nur die Eindeutigkeit fehlt.
        a, _, c = [o["fields"] for o in fields["occurrences"]["items"]]
        assert a["run_id"] == c["run_id"] and a["ordinal"] != c["ordinal"]
        c["ordinal"] = a["ordinal"]
        edge = fields["boundaries"]["items"][1]["fields"]
        for record in (second, edge, edge["recommendation"]["fields"]):
            record["to_occurrence_id"] = first["from_occurrence_id"]
    path.write_text(json.dumps(data), encoding="utf8")
    return path


@pytest.mark.parametrize("case", ["A_to_C", "duplicate_id"])
def test_invalid_occurrence_reference_rejected(tmp_path, tracks, case):
    path = _broken_references(tmp_path, tracks, case)
    with pytest.raises(ValueError):
        load_result(path)


@pytest.mark.parametrize("case", ["A_to_C", "duplicate_id"])
def test_invalid_reference_never_published(window, tmp_path, tracks, case, monkeypatch):
    previous = make_set(tracks["B"])
    window._publish_with_settings(previous, {})
    path = _broken_references(tmp_path, tracks, case)
    publish = Mock(wraps=window._publish_with_settings)
    monkeypatch.setattr(window, "_publish_with_settings", publish)
    window.open_saved_set(str(path))
    publish.assert_not_called()
    assert window.current_generation_result is previous
    QMessageBox.warning.assert_called_once()


@pytest.mark.parametrize("names", ["A", "ABC", "ABA", "CAB"])
def test_valid_reference_chain(tmp_path, tracks, names):
    base = make_set(*(tracks[k] for k in ("ABC" if names == "CAB" else names)))
    if names == "CAB":
        base = rebuild_result_for_order(base, [base.occurrences[i].occurrence_id for i in (2, 0, 1)], {})
    path = tmp_path / "valid.hpgset"
    save_result(path, base)
    loaded = load_result(path)
    ids = [o.occurrence_id for o in loaded.occurrences]
    assert ids == [o.occurrence_id for o in base.occurrences]
    assert len(set(ids)) == len(names)
    assert loaded.tracks == tuple(tracks[k] for k in names)
    assert [(r.from_occurrence_id, r.to_occurrence_id) for r in loaded.recommendations] == list(zip(ids, ids[1:]))
    assert [(b.index, b.from_occurrence_id, b.to_occurrence_id) for b in loaded.boundaries] == [
        (i, ids[i], ids[i + 1]) for i in range(len(ids) - 1)]


def _change_boundary(path, case):
    data = json.loads(path.read_text(encoding="utf8"))
    edges = data["result"]["fields"]["boundaries"]["items"]
    first, second = [item["fields"] for item in edges]
    assert first["to_occurrence_id"] == second["from_occurrence_id"]
    if case == "A_to_C":
        first["to_occurrence_id"] = second["to_occurrence_id"]
    elif case == "unknown":
        first["from_occurrence_id"]["items"][1] = 999
    elif case == "count":
        edges.pop()
    elif case == "index":
        first["index"] = 1
    else:
        raise AssertionError(case)
    path.write_text(json.dumps(data), encoding="utf8")


@pytest.mark.parametrize("case", ["A_to_C", "unknown", "count", "index"])
def test_boundary_must_match_chain(tmp_path, tracks, case):
    path = tmp_path / "edges.hpgset"
    save_result(path, make_set(*tracks.values()))
    _change_boundary(path, case)
    with pytest.raises(ValueError):
        load_result(path)


@pytest.mark.parametrize("corrupt", [False, True], ids=["AB", "AC"])
def test_ab_choice_never_saved_for_ac(window, tmp_path, tracks, monkeypatch, corrupt):
    # Vollständige synthetische Messfelder für das portable Set wie in W10.
    songs = []
    for name, marker in tracks.items():
        track = make_track(filePath=marker.filePath, fileName=marker.fileName, title=name, bpm=126.)
        track.analysis_mode = "librosa_full_or_tail"
        track.bar_position_status = "audio_estimate"
        track.beatgrid_max_phase_error_ms = 1.
        for point in track.mix_in_candidates + track.mix_out_candidates:
            point.provenance = "synthetic"
            point.confidence = 1.
            point.timbre_fingerprint_lokal = [1.] * 13
        for section in track.sections:
            for side in ("start", "end"):
                section[side + "_bar"] = round(section[side + "_time"] * track.bpm / 240)
        songs.append(track)
    path = tmp_path / "choice.hpgset"
    save_result(path, make_set(*songs))
    if corrupt:
        _change_boundary(path, "A_to_C")
    save = Mock()
    monkeypatch.setattr(candidate_choices, "merke", save)
    window.library_panel.verify_audio_box.setChecked(False)
    window.open_saved_set(str(path))
    if window.current_generation_result is not None:
        panel = window.mix_tips_panel
        panel._ensure_card(0)
        table = panel._kandidaten_tabellen[0]
        button = panel._candidate_buttons[0]
        for row in range(table.rowCount()):
            table.selectRow(row)
            if button.isEnabled():
                break
        assert button.isEnabled()
        button.click()
    pairs = [tuple(Path(p).name for p in call.args[:2]) for call in save.call_args_list]
    assert pairs == ([] if corrupt else [("A.wav", "B.wav")])
    if corrupt:
        assert window.current_generation_result is None
        QMessageBox.warning.assert_called_once()
    else:
        QMessageBox.warning.assert_not_called()
