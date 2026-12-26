"""Warmlauf mit genau einem gleich schnellen Ersatztitel."""

from hpg_core.playlist import resolve_run_scoring_context
from hpg_core.verified_playlist import generate_verified_set
from tests.fixtures.track_factories import make_track
from tests.test_transition_repair import _render_only


def test_warmup_replaces_rejected_preference_at_tempo_cutoff(monkeypatch):
    start, wanted, spare, end = tracks = [
        make_track(filePath=f"{name}.wav", fileName=name, title=name, bpm=bpm)
        for name, bpm in (("A", 136), ("B", 137), ("C", 137), ("D", 138))
    ]
    # A ist als Start bevorzugt. Nur Übergänge zu B scheitern, B selbst könnte starten.
    # Mit Start A bleibt nur A → C → D. Nach D wäre kein gleich schneller oder schnellerer Titel übrig.
    attempts = _render_only(monkeypatch, lambda spec: spec.track_b_path != wanted.filePath)
    result = generate_verified_set(
        tracks, 3, 1., resolve_run_scoring_context("Warm-Up", {}), {}, None,
        mode="Warm-Up", preferred=(start, wanted, end), render_audio=True,
    )

    pairs = [(spec.track_a_path, spec.track_b_path) for spec in attempts]
    assert pairs[0] == (start.filePath, wanted.filePath)
    assert (start.filePath, end.filePath) not in pairs
    assert (start.filePath, spare.filePath) in pairs
    assert (spare.filePath, end.filePath) in pairs
    assert result.tracks == (start, spare, end)
