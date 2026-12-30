"""Kickreiche Fensterwahl und Rasterbewertung: Breakdowns meiden, Versatz nur konstant."""
import numpy as np
import pytest

from hpg_core.grid_evidence import (
    GridEvidence,
    evaluate_grid,
    kick_rich_starts_for_audio,
    pick_kick_rich_starts,
    WINDOW_SECONDS,
)

SR = 8000
PERIOD = 0.5  # 120 BPM
FIRST_KICK = 0.2


def _track(seconds=150, silent=(40.0, 75.0), kick_shift=0.0, period=PERIOD):
    """Kick mit Anschlag und Basskörper; optional ein kickloser Breakdown."""
    audio = np.zeros(int(SR * seconds))
    t = np.arange(int(SR * 0.12)) / SR
    click = np.sin(2 * np.pi * 1700 * t) * np.exp(-90 * t)
    body = np.sin(2 * np.pi * 60 * t) * np.exp(-25 * t) * 3
    pulse = click + body
    for beat in np.arange(FIRST_KICK, seconds - 0.5, period):
        if silent and silent[0] <= beat < silent[1]:
            continue
        start = round((beat + kick_shift) * SR)
        audio[start:start + len(pulse)] += pulse[: len(audio) - start]
    return audio


def _windows(audio, starts):
    width = int(WINDOW_SECONDS * SR)
    return [(float(s), audio[int(s * SR):int(s * SR) + width]) for s in starts]


def test_windows_avoid_the_kickless_breakdown():
    audio = _track()
    starts = kick_rich_starts_for_audio(audio, SR)
    assert starts is not None and len(starts) == 3
    for start in starts:
        # Ein Fenster darf den kicklosen Abschnitt 40 bis 75 s nicht beruehren.
        assert start + WINDOW_SECONDS <= 40.0 or start >= 75.0
    ordered = list(starts)
    assert all(b - a >= WINDOW_SECONDS for a, b in zip(ordered, ordered[1:]))


def test_no_windows_for_silence_or_short_tracks():
    assert kick_rich_starts_for_audio(np.zeros(SR * 150), SR) is None
    assert kick_rich_starts_for_audio(_track(seconds=20, silent=None), SR) is None
    assert pick_kick_rich_starts(np.ones(10)) is None


def test_exactly_three_windows_fit_only_from_the_first_second():
    # Die Quantile wählen 1 und 17, danach fehlt eine Sekunde.
    assert pick_kick_rich_starts(np.ones(48)) == (0.0, 16.0, 32.0)
    assert pick_kick_rich_starts(np.ones(47)) is None


def test_earliest_fallback_skips_weak_seconds():
    energy = np.r_[np.ones(24), 0.0, np.ones(32)]
    assert pick_kick_rich_starts(energy) == (0.0, 25.0, 41.0)


def test_successful_quantile_selection_is_preserved():
    assert pick_kick_rich_starts(np.ones(97)) == (4.0, 40.0, 76.0)


def test_exact_grid_is_aligned():
    audio = _track()
    starts = kick_rich_starts_for_audio(audio, SR)
    evidence = evaluate_grid(_windows(audio, starts), SR, 120.0, FIRST_KICK)
    assert evidence.verdict == 'aligned'
    assert evidence.offset_ms == 0.0
    assert evidence.max_error_ms <= 6.0


@pytest.mark.parametrize('shift', [0.025, -0.025, 0.017])
def test_constant_offset_is_reported_for_the_whole_track(shift):
    audio = _track()
    starts = kick_rich_starts_for_audio(audio, SR)
    # Das Raster liegt ``shift`` neben den Kicks, gleich in allen Fenstern.
    evidence = evaluate_grid(_windows(audio, starts), SR, 120.0, FIRST_KICK - shift)
    assert evidence.verdict == 'constant_offset'
    assert abs(abs(evidence.offset_ms) - abs(shift) * 1000.0) < 3.0
    assert evidence.method == 'native_attack_v1'


def test_drifting_offset_is_rejected_not_averaged():
    audio = _track(period=0.5)
    starts = kick_rich_starts_for_audio(audio, SR)
    # Raster mit 1 % falschem Tempo: der Versatz waechst von Fenster zu Fenster.
    evidence = evaluate_grid(_windows(audio, starts), SR, 118.8, FIRST_KICK)
    assert evidence.verdict == 'rejected'
    assert evidence.offset_ms == 0.0


def test_large_constant_offset_is_not_silently_corrected():
    audio = _track()
    starts = kick_rich_starts_for_audio(audio, SR)
    evidence = evaluate_grid(_windows(audio, starts), SR, 120.0, FIRST_KICK - 0.120)
    assert evidence.verdict == 'rejected'


def test_silence_is_unmeasurable_not_verified():
    windows = [(0.0, np.zeros(int(SR * WINDOW_SECONDS))),
               (30.0, np.zeros(int(SR * WINDOW_SECONDS))),
               (60.0, np.zeros(int(SR * WINDOW_SECONDS)))]
    evidence = evaluate_grid(windows, SR, 120.0, FIRST_KICK)
    assert evidence.verdict in {'unmeasurable', 'rejected'}
    assert isinstance(evidence, GridEvidence)
