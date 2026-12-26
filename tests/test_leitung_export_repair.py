"""Exportfreigabe nach Reparatur eines im laufenden Programm erzeugten Sets."""
from types import SimpleNamespace

import pytest

import main
from hpg_core import playlist_selection
from tests.test_reparatur_oberflaeche import repair, window
from tests.test_transition_repair import make_set


@pytest.mark.parametrize("missing_before,missing_after,stale", [
    (True, False, False),
    (False, True, False),
    (True, False, True),
    (False, False, False),
])
def test_export_rechecks_repaired_membership(
        window, repair, tmp_path, missing_before, missing_after, stale):
    a, b, f = (repair.tracks[name] for name in "ABF")
    if missing_before:
        b.filePath = str(tmp_path / "missing-b.wav")
    worker = SimpleNamespace(verify_audio=False, finalize_run=True, ai_failure="",
                             tracks=[a, b, f], selection_length=0, isRunning=lambda: False)
    window._set_run_state(main.RunState.PLAYLIST)
    window.playlist_worker = worker
    window._on_playlist_generation_done(make_set(a, b), worker)
    window.playlist_worker = None
    assert not window._replacement_from_cache
    assert window._export_blocked == missing_before
    if missing_after:
        a.filePath = str(tmp_path / "missing-a.wav")
    if stale:
        window._set_export_enabled(False, ranking_stale=True)
    proposal = make_set(a, f)
    repair.apply(proposal, "replace", 0)
    assert window.current_generation_result is proposal
    assert window._ranking_stale is stale
    assert window._export_blocked == (missing_after or stale)
    assert window.playlist_panel.export_button.isEnabled() == (not missing_after and not stale)


@pytest.mark.parametrize("songs,pairs", [(True, False), (False, True), (True, True), (False, False)])
def test_repair_reports_only_current_history_failures(window, repair, monkeypatch, songs, pairs):
    window._replacement_from_cache = False
    window._published_all_tracks = False
    window._remember_songs(repair.base.tracks)
    window._playlist_selection_warning = "alter Fehler"

    def locked(*args, **kwargs):
        raise TimeoutError("Sperre")

    if songs:
        monkeypatch.setattr(playlist_selection, "record_last_songs", locked)
    if pairs:
        monkeypatch.setattr(playlist_selection, "record_generated_transitions", locked)
    proposal = make_set(repair.tracks["A"], repair.tracks["F"])
    repair.apply(proposal, "replace", 0)
    assert window.current_generation_result is proposal
    status = window.status_bar.status_label.text()
    assert "Vorschlag uebernommen" in status and "alter Fehler" not in status
    assert ("Titelliste nicht gespeichert" in status) == songs
    assert ("Übergänge nicht für die Rotation gespeichert" in status) == pairs
