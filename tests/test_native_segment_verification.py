"""Stabile Modellfenster langer Tracks bleiben von Taktphase und Nahtstellen getrennt."""
from hpg_core.ai_models.native_beat_selection import stable_full_window_start


def test_stable_segment_window_excludes_conflicting_bar_phase_at_model7_seam():
    rows = [[index * .5, index % 4 + 1] for index in range(360)]
    rows.insert(121, [60., 4])
    start = stable_full_window_start(rows, 180 * 44100, require_bar_sequence=True)
    assert start is not None and start >= 61 * 44100
