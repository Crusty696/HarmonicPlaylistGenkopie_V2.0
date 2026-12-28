"""Warm-Up mit spätem Rücksprung und genau 62 verfügbaren Titeln."""

from hpg_core.playlist import resolve_run_scoring_context
from hpg_core.playlist_selection import song_key
from hpg_core.verified_playlist import generate_verified_set
from tests.fixtures.track_factories import make_track
from tests.test_transition_repair import _render_only


def test_warmup_recovers_at_57_by_reordering_required_tracks(monkeypatch, tmp_path):
    # Nur 57 und 58 teilen ein Tempo. Beide müssen in die Liste.
    tracks = [
        make_track(filePath=str(tmp_path / f"{i}.wav"), fileName=f"{i}.wav",
                   title=f"Song {i}", artist=f"DJ {i}", genre="Psytrance", detected_genre="Psytrance",
                   bpm=135 + (57 if i == 58 else i) / 10)
        for i in range(1, 63)
    ]
    # Nur die Ganztitel-Tonart variieren. Die lokalen Fenster von 57 und 58
    # bleiben gleich gut, damit erst die Tonprüfung den Rücksprung auslöst.
    for track in tracks[1::2]:
        track.keyNote, track.camelotCode = "E", "9A"
    left, first, second, right = tracks[55:59]
    rejected = (first.filePath, second.filePath)
    attempts = _render_only(monkeypatch, lambda spec: (spec.track_a_path, spec.track_b_path) != rejected)
    result = generate_verified_set(
        tracks, 62, 1., resolve_run_scoring_context("Warm-Up", {}), {}, None,
        mode="Warm-Up", preferred=tracks, render_audio=True,
        previous_songs=frozenset(map(song_key, tracks[:31])),
    )

    pairs = [(spec.track_a_path, spec.track_b_path) for spec in attempts]
    # Der bevorzugte Einstieg gelingt. Erst der nächste Übergang erzwingt den Rücksprung.
    assert pairs.index((left.filePath, first.filePath)) < pairs.index(rejected)
    assert pairs.index(rejected) < pairs.index((left.filePath, second.filePath))
    assert (second.filePath, first.filePath) in pairs
    assert (first.filePath, right.filePath) in pairs
    assert result.tracks == (*tracks[:56], second, first, *tracks[58:])
    assert len(result.recommendations) == 61
