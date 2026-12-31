"""BPM-Ausschluesse bleiben auch nach Vorauswahl und Verifikation sichtbar."""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import main
from hpg_core import verified_playlist
from hpg_core.app_workers import PlaylistGenerationWorker
from hpg_core.models import Track
from tests.test_main_workers import _playlist_result_publish_stub, _window


def _run(monkeypatch, tracks, length, audio):
    # Mit maximal einem ausgewaehlten Titel gibt es keine Kante zu rendern.
    monkeypatch.setattr(verified_playlist, "_render_session", lambda *args: nullcontext(None))
    monkeypatch.setattr("pathlib.Path.is_file", lambda path: True)
    worker = PlaylistGenerationWorker(
        tracks, mode="Harmonic Flow", bpm_tolerance=2., advanced_params={},
        scoring_context={}, candidate_choice_snapshot={}, selection_length=length,
        verify_audio=audio,
    )
    results, errors = [], []
    worker.generation_done.connect(results.append)
    worker.generation_failed.connect(errors.append)
    worker.run()
    assert not errors and len(results) == 1
    return worker, results[0]


def _publish(qtbot, monkeypatch, worker, result):
    window = _window(qtbot, monkeypatch)
    monkeypatch.setattr("hpg_core.saved_set.missing_source_paths", lambda result: ())
    window.playlist_worker = worker
    window._set_run_state(main.RunState.PLAYLIST)
    monkeypatch.setattr(window, "_publiziere_generation_result", _playlist_result_publish_stub(window))
    window._on_playlist_generation_done(result, worker)
    return window.run_state, window.status_bar.status_label.text()


@pytest.mark.parametrize("length", [0, 15])
@pytest.mark.parametrize("audio", [False, True])
@pytest.mark.parametrize("has_valid", [False, True])
def test_bpm_exclusion_survives_selection_and_audio(qtbot, monkeypatch, tmp_path, length, audio, has_valid):
    # Jede Variante startet mit derselben leeren Titelliste. Die vorige Variante
    # darf valid.wav nicht schon als zuletzt gewählten Song hinterlegen.
    monkeypatch.setenv("HPG_PLAYLIST_HISTORY_FILE", str(tmp_path / "history.json"))
    tracks = [Track("zero.wav", "zero.wav", bpm=0.), Track("bad.wav", "bad.wav", bpm=float("nan"))]
    if has_valid:
        tracks.append(Track("valid.wav", "valid.wav", bpm=128.))
    worker, result = _run(monkeypatch, tracks, length, audio)
    assert len(result.tracks) == int(has_valid)
    state, message = _publish(qtbot, monkeypatch, worker, result)
    assert state == (main.RunState.PARTIAL if has_valid else main.RunState.ERROR)
    assert "2 Titel wegen ung\u00fcltiger BPM" in message
    assert worker.invalid_bpm_excluded == 2


def test_legacy_worker_uses_graph_count(qtbot, monkeypatch):
    tracks = [Track("zero.wav", "zero.wav", bpm=0.), Track("valid.wav", "valid.wav", bpm=128.)]
    _, result = _run(monkeypatch, tracks, 0, False)
    # Der alte Worker hat keine audio_diagnostics. Ein freier Mock erzeugt
    # beim Zugriff ein scheinbar vorhandenes, aber nicht messbares Ergebnis.
    worker = SimpleNamespace(selection_report=None, selection_length=0, ai_failure="",
                             transition_repeats=None, isRunning=lambda: False)
    state, message = _publish(qtbot, monkeypatch, worker, result)
    assert state == main.RunState.PARTIAL
    assert "1 Titel wegen ung\u00fcltiger BPM" in message


def test_unselected_and_duplicate_titles_are_not_bpm_errors(qtbot, monkeypatch):
    a, b = [Track(name, name, bpm=128.) for name in ("a.wav", "b.wav")]
    worker, result = _run(monkeypatch, [a, a, b], 1, False)
    assert len(result.tracks) == 1
    state, message = _publish(qtbot, monkeypatch, worker, result)
    assert state == main.RunState.SUCCESS
    assert "ung\u00fcltiger BPM" not in message
    assert worker.invalid_bpm_excluded == 0


@pytest.mark.parametrize("old, expected", [(0, True), (2, False)])
def test_repeated_titles_of_the_last_list_are_reported(qtbot, monkeypatch, tmp_path, old, expected):
    from hpg_core.playlist_selection import record_last_songs, song_key
    from tests.test_reparatur_suche import _generate, _tracks

    tracks = _tracks("abc")
    result = _generate(tracks[:2], 2, render_audio=False)
    monkeypatch.setenv("HPG_PLAYLIST_HISTORY_FILE", str(tmp_path / "history.json"))
    record_last_songs(tmp_path / "playlist_last_songs.json", [tracks[old]])
    worker, _ = _run(monkeypatch, tracks[:1], 0, False)
    worker.selection_length = 2
    worker.previous_songs = frozenset({song_key(tracks[old])})
    _, message = _publish(qtbot, monkeypatch, worker, result)
    assert ("1 von 2 Titeln waren schon in der letzten Liste" in message) is expected


def test_impossible_full_set_names_the_blocked_track_before_ordering(monkeypatch):
    from hpg_core import playlist

    monkeypatch.setattr("pathlib.Path.is_file", lambda path: True)

    tracks = [Track(name, name, bpm=128., beatgrid_status="mismatch")
              for name in ("first.wav", "second.wav")]
    monkeypatch.setattr(playlist, "generate_playlist_result",
                        lambda *a, **kw: pytest.fail("unverbindbare Titel wurden sortiert"))
    worker = PlaylistGenerationWorker(
        tracks, mode="Harmonic Flow", bpm_tolerance=2., advanced_params={},
        scoring_context={}, candidate_choice_snapshot={}, selection_length=0, verify_audio=True,
    )
    errors = []
    worker.generation_failed.connect(errors.append)
    worker.run()
    assert len(errors) == 1 and "Taktanfang unsicher" in errors[0]
    assert all(track.fileName in errors[0] for track in tracks)


def test_full_set_accepts_separately_proven_audio_anchor(monkeypatch):
    from hpg_core import playlist
    from types import SimpleNamespace

    tracks = [Track(name, name, bpm=128., beatgrid_status="mismatch", beatgrid_source="audio",
                    first_downbeat=0., downbeat_confidence=.95,
                    beatgrid_windows_checked=3, beatgrid_max_phase_error_ms=1.)
              for name in ("a.wav", "b.wav")]
    monkeypatch.setattr(playlist, "generate_playlist_result", lambda items, **kw: tuple(items))
    monkeypatch.setattr(verified_playlist, "generate_verified_set",
                        lambda items, *args, **kw: SimpleNamespace(tracks=items))
    _, result = _run(monkeypatch, tracks, 0, True)
    assert len(result.tracks) == 2


def test_unplanned_result_preserves_each_track_and_reason(caplog):
    from hpg_core.playlist import generate_playlist_result

    tracks = [Track(name, name, bpm=128., beatgrid_status="mismatch")
              for name in ("a.wav", "b.wav", "c.wav")]
    result = generate_playlist_result(tracks, "Harmonic Flow", candidate_choice_snapshot={})
    assert not result.all_transitions_planned and result.path_stats.unplanned == 2
    assert sorted(t.fileName for t in result.tracks) == ["a.wav", "b.wav", "c.wav"]
    assert len(result.recommendations) == 2
    assert all(rec.plan is None and "Taktanfang unsicher" in rec.notes for rec in result.recommendations)
    assert "Playlist unvollständig" in caplog.text
    assert generate_playlist_result(tracks[:1], "Harmonic Flow", candidate_choice_snapshot={}).all_transitions_planned


@pytest.mark.parametrize("length", [0, 15])
def test_invalid_tempo_types_never_become_valid_after_ordering(monkeypatch, length):
    tracks = [Track("bool.wav", "bool.wav", bpm=True), Track("text.wav", "text.wav", bpm="120"),
              Track("valid.wav", "valid.wav", bpm=128.)]
    worker, result = _run(monkeypatch, tracks, length, False)
    assert worker.invalid_bpm_excluded == 2
    assert [t.fileName for t in result.tracks] == ["valid.wav"]
    assert tracks[0].bpm is True and tracks[1].bpm == "120"
