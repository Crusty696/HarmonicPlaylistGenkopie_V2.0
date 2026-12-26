"""Quellen zwischen abgeschlossenem Playlist-Worker und Qt-Übernahme."""
from contextlib import nullcontext
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock

import pytest

import main
from hpg_core import verified_playlist as verified
from hpg_core.transition_renderer import _source_state
from tests.fixtures.track_factories import make_track
from tests.test_leitung6_t15n import window
from tests.test_transition_repair import make_set


def _synthetic_measurement(renderer, clip, plan, first, second):
    states = tuple(_source_state(t.filePath) for t in (first, second))
    assert all(state is not None for state in states)
    evidence = dict(source_state_before=states, source_state_after=states,
                    source_proof_status="source_and_pcm_bound", plan_snapshot=asdict(plan),
                    local_blend_harmony=[{"status": "measured_compatible"}])
    for side in ("a", "b"):
        evidence[f"candidate_scope_{side}"] = {"required_within_expected_scope": True}
        for name in ("bar_origin", "phrase_period", "phrase_origin"):
            evidence[f"{name}_confirmed_{side}"] = True
    return True, evidence


@pytest.mark.parametrize("changed", [None, 0, 2])
def test_verified_worker_delivery_rechecks_both_ends(
        qtbot, window, tmp_path, monkeypatch, changed):
    tracks = []
    for name in "ABCD":
        path = tmp_path / f"{name}.wav"
        path.write_bytes(b"synthetic")
        tracks.append(make_track(filePath=str(path), fileName=path.name, title=name, bpm=126.))
    previous = make_set(tracks[-1])
    window._publish_with_settings(previous, {})
    window._run_settings = {"verify_audio": True, "strategy": "Harmonic Flow"}
    window._set_run_state(main.RunState.PLAYLIST)
    monkeypatch.setattr(main, "get_error_reporter", Mock())
    monkeypatch.setattr(verified, "_render_session", lambda *args: nullcontext(None))
    monkeypatch.setattr(verified, "_render_with_evidence", _synthetic_measurement)
    publish = Mock(wraps=window._publish_with_settings)
    monkeypatch.setattr(window, "_publish_with_settings", publish)
    worker = main.PlaylistGenerationWorker(
        tracks[:3], mode="Harmonic Flow", bpm_tolerance=2., advanced_params={},
        scoring_context=previous.scoring_context_dict(), candidate_choice_snapshot={},
        verify_audio=True, parent=window)
    window.playlist_worker = worker
    results, errors = [], []
    worker.generation_failed.connect(errors.append)
    worker.generation_done.connect(results.append)
    worker.start()
    assert worker.wait(10000)
    qtbot.waitUntil(lambda: bool(results or errors), timeout=3000)
    assert not errors and len(results) == 1
    result = results[0]
    assert worker.audio_evidence["fully_confirmed"]
    assert len(worker.audio_diagnostics) == len(result.tracks) - 1 == 2
    verified._assert_current_observations(result, worker.audio_diagnostics)
    if changed is not None:
        source = Path(result.tracks[changed].filePath)
        before = _source_state(source)
        replacement = tmp_path / "replacement"
        replacement.write_bytes(b"new bytes at the same path")
        replacement.replace(source)
        assert source.is_file() and _source_state(source) != before
    window._on_playlist_generation_done(result, worker)
    window._cleanup_playlist_worker(worker)
    if changed is None:
        publish.assert_called_once()
        assert window.current_generation_result is result
        assert window.run_state == main.RunState.SUCCESS
    else:
        publish.assert_not_called()
        assert window.current_generation_result is previous
        assert window.playlist == [tracks[-1]]
        assert window.run_state == main.RunState.ERROR
