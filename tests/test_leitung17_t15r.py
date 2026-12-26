"""Quellenwechsel nach dem echten QThread-Ende vor Zustellung von finished."""

from contextlib import contextmanager
from hashlib import sha256
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf
from PyQt6.QtCore import QModelIndex

from hpg_core import candidate_choices, verified_playlist
from hpg_core.app_workers import VerifiedPlaylistEditWorker
from hpg_core.transition_renderer import _source_state
from tests.fixtures.track_factories import make_track
from tests.test_collection_main_integration import window
from tests.test_transition_repair import make_set


@contextmanager
def _synthetic_session(enabled, cancel_check):
    """Nur die Rendergrenze ersetzen. Quellzustände stammen vom echten Dateisystem."""
    def render(spec, destination):
        pcm = np.full((64, 2), .5, dtype="float32")
        proof = dict(source_binding="current", technical_audio_gate_passed=True)
        for side, path in (("a", spec.track_a_path), ("b", spec.track_b_path)):
            state = _source_state(path)
            proof[side] = dict(source_before=state, source_after=state,
                               pcm_sha256=sha256(pcm.tobytes()).hexdigest())
        sf.write(destination, pcm, 44100)
        return {"diagnostics": {"local_proof": proof}}

    yield render


@pytest.mark.parametrize("action", ["drag", "wahl"])
@pytest.mark.parametrize("changed", [False, True], ids=["unveraendert", "spaeter_wechsel"])
def test_quelle_nach_pruefende_vor_gui_commit(window, qtbot, tmp_path, monkeypatch, action, changed):
    tracks = []
    for name in "ABC":
        path = tmp_path / f"{name}.wav"
        path.write_bytes(name.encode("ascii"))
        tracks.append(make_track(filePath=str(path), fileName=name, title=name, bpm=126.))
    base = make_set(*tracks)
    window._publish_with_settings(base, {"verify_audio": True})
    window.library_panel.verify_audio_box.setChecked(True)
    monkeypatch.setattr(verified_playlist, "_render_session", _synthetic_session)
    save = Mock()
    monkeypatch.setattr(candidate_choices, "merke", save)
    publish = Mock(wraps=window._publiziere_generation_result)
    monkeypatch.setattr(window, "_publiziere_generation_result", publish)

    if action == "drag":
        model = window.playlist_panel.table.model()
        assert model.moveRows(QModelIndex(), 2, 1, QModelIndex(), 0)
    else:
        edge = base.boundaries[0]
        row, choice = next((i, c) for i, c in enumerate(edge.snapshots) if c.key != edge.selected.key)
        panel = window.mix_tips_panel
        panel._ensure_card(0)
        panel._kandidaten_tabellen[0].selectRow(row)
        panel._candidate_buttons[0].click()

    # wait() lässt im GUI-Thread keine queued Slots laufen. Kein Timing per sleep.
    worker = window._verified_edit_worker
    assert isinstance(worker, VerifiedPlaylistEditWorker)
    assert worker.wait(10000) and worker.isFinished()
    proposal = worker.result
    assert proposal is not None, worker.error
    assert worker.audio_evidence["technically_confirmed"]
    assert worker.audio_evidence["rendered_transitions"] == 2
    assert window._verified_edit_worker is worker and window.current_generation_result is base
    publish.assert_not_called()
    save.assert_not_called()
    if action == "drag":
        assert [t.fileName for t in proposal.tracks] == list("CAB")
    else:
        assert proposal.boundaries[0].selected.key[:-1] == choice.key[:-1]

    # Letztes Deck B liegt bei der Wahl außerhalb des bearbeiteten Paars.
    last = tmp_path / (proposal.tracks[-1].fileName + ".wav")
    measured = _source_state(last)
    assert measured is not None
    if changed:
        last.write_bytes(b"anderer Inhalt am selben lesbaren Pfad")
    assert (_source_state(last) != measured) is changed
    qtbot.waitUntil(lambda: window._verified_edit_worker is None, timeout=5000)
    assert not window._run_is_active()
    assert (publish.call_count, save.call_count) == (
        (0, 0) if changed else (1, int(action == "wahl")))
    expected = base if changed else proposal
    assert window.current_generation_result is expected
    assert window.playlist_panel.generation_result is expected
    assert window.mix_tips_panel._generation_result is expected
