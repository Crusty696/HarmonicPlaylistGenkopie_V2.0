"""Neue Playlists wählen Songs, gespeicherte Sets behalten ihre Dateien."""
from contextlib import nullcontext

import pytest

from hpg_core import verified_playlist
from hpg_core.app_workers import PlaylistGenerationWorker
from hpg_core.playlist_selection import song_key
from tests.fixtures.track_factories import make_track


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("HPG_TOLERANCES_FILE", str(tmp_path / "tolerances.json"))


def _track(folder, name, title, **overrides):
    path = folder / name
    path.touch()
    return make_track(filePath=str(path), fileName=name, title=title, **overrides)


def _run(tracks, **options):
    worker = PlaylistGenerationWorker(
        tracks, mode="Harmonic Flow", bpm_tolerance=2., advanced_params={},
        scoring_context={}, candidate_choice_snapshot={}, **options,
    )
    done, errors = [], []
    worker.generation_done.connect(done.append)
    worker.generation_failed.connect(errors.append)
    worker.run()
    assert len(done) + len(errors) == 1
    return worker, done, errors


@pytest.mark.parametrize("length", [0, 2])
@pytest.mark.parametrize("verify", [False, True])
@pytest.mark.parametrize("same_pcm", [False, True])
def test_new_list_chooses_usable_copy_before_checking_the_chain(
        tmp_path, monkeypatch, length, verify, same_pcm):
    weak = _track(tmp_path, "weak.wav", "Alias" if same_pcm else "Start",
                  beatgrid_status="mismatch", downbeat_confidence=0.)
    good = _track(tmp_path, "good.wav", "Start")
    other = _track(tmp_path, "other.wav", "End", artist="Other")
    if same_pcm:
        weak._pcm_identity = good._pcm_identity = "ab" * 32

    rendered = []

    def render(renderer, clip, plan, first, second):
        rendered.append({first.fileName, second.fileName})
        return True, {}

    monkeypatch.setattr(verified_playlist, "_render_session", lambda *a, **kw: nullcontext())
    monkeypatch.setattr(verified_playlist, "_render_with_evidence", render)
    worker, done, errors = _run([weak, other, good], selection_length=length, verify_audio=verify)
    assert not errors, errors
    expected = {"good.wav", "other.wav"}
    assert len(done[0].tracks) == 2
    assert {t.fileName for t in done[0].tracks} == expected
    assert done[0].all_transitions_planned
    assert worker.invalid_bpm_excluded == worker.missing_source_excluded == 0
    assert worker.selection_target == 2
    if length:
        assert worker.selection_report.eligible == 2
    assert bool(rendered) == verify
    assert all(pair == expected for pair in rendered)


def test_all_still_rejects_a_distinct_song_without_an_anchor(tmp_path):
    blocked = _track(tmp_path, "blocked.wav", "Blocked",
                     beatgrid_status="mismatch", downbeat_confidence=0.)
    good = _track(tmp_path, "good.wav", "Start")
    _, done, errors = _run([good, good, blocked])
    assert not done
    assert "alle 2 Titel" in errors[0] and "blocked.wav" in errors[0]


def test_all_excludes_only_bad_tempo_from_the_bpm_count(tmp_path):
    bad = _track(tmp_path, "bad.wav", "Start", bpm=0.)
    good = _track(tmp_path, "good.wav", "Start")
    copy = _track(tmp_path, "copy.wav", "Start")
    worker, done, errors = _run([bad, good, good, copy])
    assert not errors, errors
    result = done[0]
    assert len(result.tracks) == 1
    assert result.graph_stats.invalid_bpm_excluded == worker.invalid_bpm_excluded == 1
    assert result.graph_stats.input_tracks == 2


def test_fixed_length_remembers_discarded_copy_without_changing_history(tmp_path):
    old = _track(tmp_path, "old.wav", "Old", beatgrid_status="mismatch", downbeat_confidence=0.)
    good = _track(tmp_path, "good.wav", "Updated")
    old._pcm_identity = good._pcm_identity = "cd" * 32
    previous = frozenset({song_key(old)})
    worker, done, errors = _run([old, good], selection_length=1, previous_songs=previous)
    assert not done and "Zu wenig neue Titel" in errors[0]
    assert worker.previous_songs == previous


def test_worker_counts_exports_of_weaker_copies_before_choosing_seed(tmp_path):
    from hpg_core.playlist_selection import record_successful_export

    old = _track(tmp_path, "old.wav", "Old", downbeat_confidence=.5)
    best = _track(tmp_path, "best.wav", "Best", downbeat_confidence=.95)
    other = _track(tmp_path, "other.wav", "Other")
    old._pcm_identity = best._pcm_identity = "cd" * 32
    history = record_successful_export(tmp_path / "exports.json", [old], timestamp=123)
    worker, done, errors = _run([old, best, other], selection_length=1, selection_history=history)
    assert not errors, errors
    assert worker.selection_target == 1
    assert done[0].tracks[0].fileName == "other.wav"
    assert worker.selection_history == history


def test_unusable_previous_copy_still_identifies_its_replacement(tmp_path):
    old = _track(tmp_path, "old.wav", "Old", bpm=0.)
    best = _track(tmp_path, "best.wav", "New")
    old._pcm_identity = best._pcm_identity = "ef" * 32
    _, done, errors = _run([old, best], selection_length=1, previous_songs={song_key(old)})
    assert not done and "Zu wenig neue Titel" in errors[0]


def test_resorting_an_existing_set_retains_both_copies(tmp_path):
    first = _track(tmp_path, "first.wav", "Start")
    second = _track(tmp_path, "second.wav", "Start")
    first._pcm_identity = second._pcm_identity = "ef" * 32
    _, done, errors = _run([first, second], keep_all=True)
    assert not errors, errors
    assert sorted(t.fileName for t in done[0].tracks) == ["first.wav", "second.wav"]


@pytest.mark.parametrize("length", [0, 2])
def test_verified_search_counts_songs_instead_of_input_files(tmp_path, length):
    first = _track(tmp_path, "a.wav", "Song", downbeat_confidence=.5)
    second = _track(tmp_path, "b.wav", "Alias", downbeat_confidence=1.)
    first._pcm_identity = second._pcm_identity = "34" * 32
    result = verified_playlist.generate_verified_set(
        [first, second], length, 2., {}, {}, None, render_audio=False, preferred=[first, second])
    assert [t.fileName for t in result.tracks] == ["b.wav"]
