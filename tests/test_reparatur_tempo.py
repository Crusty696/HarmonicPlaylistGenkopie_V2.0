"""Regressionstests fuer Paket rep-tempo (Performance & Ergebnistoleranz)."""
from __future__ import annotations

import hashlib
from collections import OrderedDict

import pytest

from hpg_core import playlist as pl
from hpg_core.mix_candidates import MixCandidate
from hpg_core.models import Track


def _make_track(idx: int, bpm: float = 140.0, camelot: str = "8A", energy: int = 70, genre: str = "Psytrance") -> Track:
    g = (60.0 / bpm) * 4 * 16
    t = Track(
        filePath=f"C:/synth/rep_tempo_{idx:04d}.mp3",
        fileName=f"rep_tempo_{idx:04d}.mp3",
        title=f"Synth {idx:04d}",
    )
    t.bpm = bpm
    t.duration = 300.0
    t.detected_genre = genre
    t.genre = genre
    t.phrase_unit = 16
    t.first_downbeat = 0.0
    t.downbeat_confidence = 1.0
    t.beatgrid_source = "rekordbox"
    t.beatgrid_status = "verified"
    t.bar_position_status = "reference_verified"
    t.measurement_diagnostics = {"anchor": {"bar_position_comparison": {"status": "aligned"}}}
    t.phrase_grid = [round(k * g, 3) for k in range(int(t.duration / g) + 1)]
    t.phrases = [
        {"start_s": s, "end_s": e, "label": "Chorus"}
        for s, e in zip(t.phrase_grid, t.phrase_grid[1:])
    ]
    t.beatgrid_windows_checked = 3
    t.beatgrid_max_phase_error_ms = 0.0
    t.analysis_mode = "test_fixture"
    t.sections = [
        {"label": "intro", "start_time": 0.0, "end_time": 60.0, "avg_energy": 30},
        {"label": "main", "start_time": 60.0, "end_time": 240.0, "avg_energy": energy},
        {"label": "outro", "start_time": 240.0, "end_time": 300.0, "avg_energy": 30},
    ]
    t.outro_covered = True
    t.analysis_coverage = [{"start": 0.0, "end": t.duration}]
    t.camelotCode = camelot
    t.keyNote = "A"
    t.keyMode = "Minor"
    t.energy = energy
    t.mix_in_point = round(3 * g, 3)
    t.mix_out_point = round(6 * g, 3)
    c_out = MixCandidate(
        t=round(5 * g, 3), schema=["pssi_phrase"], section_label="main", phrase_label="Chorus",
        neuheit=0.6, traegt_allein=True,
        groove_pattern_lokal=[0.25 if s % 4 == 0 else 0.0 for s in range(16)],
        bass_pattern_lokal=[0.25 if s % 4 == 0 else 0.0 for s in range(16)],
        syncopation_lokal=0.2, percussive_ratio_lokal=0.5, sub_energy=0.5, bass_punch=2.0,
        bass_rms_dbfs=-20.0, kick_aktiv=False, camelot_lokal=camelot, key_confidence_lokal=0.9,
        timbre_fingerprint_lokal=[1.0, 0.5, 0.2], brightness_lokal=50, flatness_lokal=0.1,
        avg_mids_lokal=40.0, avg_highs_lokal=20.0, energy_lokal=energy, energy_trend="rising",
        lufs_lokal=-10.0, mood={"pssi_mood": 1, "brightness": 50, "flatness": 0.1, "key_mode": "Minor"},
        vocal_aktiv_lokal=False,
    )
    c_in = MixCandidate(
        t=round(3 * g, 3), schema=["pssi_phrase"], section_label="main", phrase_label="Chorus",
        neuheit=0.6, traegt_allein=True,
        groove_pattern_lokal=[0.25 if s % 4 == 0 else 0.0 for s in range(16)],
        bass_pattern_lokal=[0.25 if s % 4 == 0 else 0.0 for s in range(16)],
        syncopation_lokal=0.2, percussive_ratio_lokal=0.5, sub_energy=0.5, bass_punch=2.0,
        bass_rms_dbfs=-20.0, kick_aktiv=False, camelot_lokal=camelot, key_confidence_lokal=0.9,
        timbre_fingerprint_lokal=[1.0, 0.5, 0.2], brightness_lokal=50, flatness_lokal=0.1,
        avg_mids_lokal=40.0, avg_highs_lokal=20.0, energy_lokal=energy, energy_trend="rising",
        lufs_lokal=-10.0, mood={"pssi_mood": 1, "brightness": 50, "flatness": 0.1, "key_mode": "Minor"},
        vocal_aktiv_lokal=False,
    )
    t.mix_out_candidates = [c_out.to_dict()]
    t.mix_in_candidates = [c_in.to_dict()]
    return t


def _make_pool(n: int = 30) -> list[Track]:
    camelots = ["1A", "2A", "3A", "4A", "5A", "6A", "7A", "8A", "9A", "10A", "11A", "12A"]
    bpms = [138.0, 140.0, 140.0, 142.0, 144.0]
    return [
        _make_track(i, bpm=bpms[i % len(bpms)], camelot=camelots[i % len(camelots)], energy=30 + (i * 13) % 65)
        for i in range(n)
    ]


def test_measurement_revision_computed_at_most_once_per_track_in_run(monkeypatch):
    pl.reset_pair_candidate_cache()
    tracks = _make_pool(20)
    real_sha256 = hashlib.sha256
    sha_calls = 0

    def counting_sha256(*args, **kwargs):
        nonlocal sha_calls
        sha_calls += 1
        return real_sha256(*args, **kwargs)

    monkeypatch.setattr(hashlib, "sha256", counting_sha256)
    pl.generate_playlist_result(tracks, "Harmonic Flow", bpm_tolerance=2.0)
    # Hoechstens einmal je Titel im gesamten Lauf (statt 2 * Paare)
    assert sha_calls <= len(tracks)


def test_pair_candidate_cache_is_lru_and_larger_than_4096():
    assert isinstance(pl._PAIR_CANDIDATE_CACHE, OrderedDict)
    assert pl._PAIR_CANDIDATE_CACHE_MAX > 4096

    pl.reset_pair_candidate_cache()
    a = _make_track(1, bpm=140.0, camelot="8A")
    b = _make_track(2, bpm=140.0, camelot="8A")
    c = _make_track(3, bpm=140.0, camelot="9A")
    pl._kandidaten_fuer_paar(a, b, 2.0, None, {})
    first_key = next(iter(pl._PAIR_CANDIDATE_CACHE))
    pl._kandidaten_fuer_paar(a, c, 2.0, None, {})
    # Erneuter Zugriff auf (a, b) muss first_key ans LRU-Ende schieben
    pl._kandidaten_fuer_paar(a, b, 2.0, None, {})
    keys = list(pl._PAIR_CANDIDATE_CACHE.keys())
    assert keys[-1] == first_key


def test_mutated_track_never_returns_stale_cached_score():
    pl.reset_pair_candidate_cache()
    a = _make_track(1, bpm=140.0, camelot="8A", energy=70)
    b = _make_track(2, bpm=140.0, camelot="8A", energy=70)

    before = pl.calculate_enhanced_compatibility(a, b, 2.0)
    res_before = pl.generate_playlist_result([a, b], "Warm-Up", bpm_tolerance=2.0)

    # Titel a in-place aendern: entfernte Tonart (Camelot-Clash in beide Richtungen)
    a.keyNote = "F#"
    a.keyMode = "Major"
    a.camelotCode = "2B"
    a.mix_out_candidates[0]["camelot_lokal"] = "2B"
    a.mix_in_candidates[0]["camelot_lokal"] = "2B"

    after = pl.calculate_enhanced_compatibility(a, b, 2.0)
    res_after = pl.generate_playlist_result([a, b], "Warm-Up", bpm_tolerance=2.0)

    assert after.overall_score < before.overall_score
    assert res_after.metrics[0].overall_score < res_before.metrics[0].overall_score


@pytest.mark.parametrize("mode", ["Warm-Up", "Cool-Down"])
def test_directional_bpm_avoids_cubic_objective_calls(monkeypatch, mode):
    pl.reset_pair_candidate_cache()
    n = 25
    camelots = ["1A", "2A", "3A", "4A", "5A", "6A", "7A", "8A", "9A", "10A", "11A", "12A"]
    tracks = [
        _make_track(i, bpm=140.0, camelot=camelots[i % len(camelots)], energy=40 + (i * 7) % 50)
        for i in range(n)
    ]

    calls = 0
    real_obj = pl.calculate_transition_objective

    def counting_obj(t1, t2, tol, **kwargs):
        nonlocal calls
        calls += 1
        return real_obj(t1, t2, tol, **kwargs)

    monkeypatch.setattr(pl, "calculate_transition_objective", counting_obj)
    result = pl.generate_playlist_result(tracks, mode, bpm_tolerance=2.0, _order_only=True)
    assert len(result) == n
    # Quadratisch: hoechstens n * (n - 1) statt kubisch (~5200 bei n=25)
    assert calls <= n * (n - 1)


def test_stable_fingerprint_not_recomputed_per_pair_in_generation(monkeypatch):
    pl.reset_pair_candidate_cache()
    tracks = _make_pool(25)
    calls = 0
    real_fp = pl._stable_fingerprint

    def counting_fp(value):
        nonlocal calls
        calls += 1
        return real_fp(value)

    monkeypatch.setattr(pl, "_stable_fingerprint", counting_fp)
    pl.generate_playlist_result(tracks, "Harmonic Flow", bpm_tolerance=2.0)
    assert calls < 500


def test_strategies_preserve_direction_and_shape():
    pl.reset_pair_candidate_cache()
    tracks = [
        _make_track(i, bpm=136.0 + (i % 8), camelot=f"{(i % 12) + 1}A", energy=25 + (i * 9) % 70)
        for i in range(24)
    ]

    warm = pl.generate_playlist_result(tracks, "Warm-Up", bpm_tolerance=2.0)
    warm_bpms = [t.bpm for t in warm.tracks]
    assert warm_bpms == sorted(warm_bpms)

    cool = pl.generate_playlist_result(tracks, "Cool-Down", bpm_tolerance=2.0)
    cool_bpms = [t.bpm for t in cool.tracks]
    assert cool_bpms == sorted(cool_bpms, reverse=True)

    peak = pl.generate_playlist_result(
        tracks, "Peak-Time", bpm_tolerance=2.0, advanced_params={"peak_position": 70}
    )
    assert len(peak.tracks) == len(tracks)
    peak_energies = [t.energy for t in peak.tracks]
    intro_avg = sum(peak_energies[:5]) / 5
    peak_region_avg = sum(peak_energies[12:20]) / 8
    outro_avg = sum(peak_energies[-4:]) / 4
    assert peak_region_avg > intro_avg
    assert peak_region_avg > outro_avg

    peak_early = pl.generate_playlist_result(
        tracks, "Peak-Time", bpm_tolerance=2.0, advanced_params={"peak_position": 40}
    )
    peak_late = pl.generate_playlist_result(
        tracks, "Peak-Time", bpm_tolerance=2.0, advanced_params={"peak_position": 80}
    )
    max_energy = max(t.energy for t in tracks)
    early_idx = next(i for i, t in enumerate(peak_early.tracks) if t.energy == max_energy)
    late_idx = next(i for i, t in enumerate(peak_late.tracks) if t.energy == max_energy)
    assert early_idx < late_idx

    # Energy Wave: startet am Energie-Zentrum, wechselt hoch/tief und weitet den Ausschlag aus
    wave_tracks = [
        _make_track(i, bpm=140.0, camelot="8A", energy=20 + i * 3)
        for i in range(21)
    ]
    wave = pl.generate_playlist_result(wave_tracks, "Energy Wave", bpm_tolerance=2.0)
    assert len(wave.tracks) == len(wave_tracks)
    wave_energies = [t.energy for t in wave.tracks]
    center_energy = sorted(t.energy for t in wave_tracks)[(len(wave_tracks) - 1) // 2]
    assert wave_energies[0] == center_energy
    for pos in range(1, len(wave_energies)):
        if pos % 2 == 1:
            assert wave_energies[pos] > center_energy
        else:
            assert wave_energies[pos] < center_energy
    first_half_amp = sum(abs(e - center_energy) for e in wave_energies[1:11]) / 10
    second_half_amp = sum(abs(e - center_energy) for e in wave_energies[11:]) / 10
    assert second_half_amp > first_half_amp


def test_pair_cache_distinguishes_none_from_empty_wahl_and_tolerances():
    assert pl._cached_fingerprint(None) is None
    assert pl._cached_fingerprint({}) == ()
    assert pl._cached_fingerprint([]) == ()
    assert pl._cached_fingerprint(None) != pl._cached_fingerprint({})
    assert pl._cached_fingerprint(None) != pl._cached_fingerprint([])

    pl.reset_pair_candidate_cache()
    a = _make_track(10, bpm=140.0, camelot="8A")
    b = _make_track(11, bpm=140.0, camelot="8A")
    # Aufruf ohne candidate_choice_snapshot (wahl=None) vs. mit leerem Snapshot (wahl={})
    # muessen getrennte Schluessel im dauerhaften Paarcache erzeugen.
    pl._kandidaten_fuer_paar(a, b, 2.0, None, {})
    assert len(pl._PAIR_CANDIDATE_CACHE) == 1
    pl._kandidaten_fuer_paar(a, b, 2.0, None, {"candidate_choice_snapshot": {}})
    assert len(pl._PAIR_CANDIDATE_CACHE) == 2


def test_compatible_active_indices_is_exact_superset_for_direct_half_double():
    from hpg_core.models import effective_bpm_diff
    from hpg_core.playlist_strategies import _build_bpm_index, _compatible_active_indices

    base_bpm = 140.0
    test_bpms = [
        68.0, 68.999999, 69.0, 69.000001, 70.0, 70.999999, 71.0, 71.000001, 72.0,
        137.0, 137.999999, 138.0, 138.000001, 140.0, 141.999999, 142.0, 142.000001, 143.0,
        275.0, 275.999999, 276.0, 276.000001, 280.0, 283.999999, 284.0, 284.000001, 285.0,
    ]
    tracks = [_make_track(i, bpm=b) for i, b in enumerate(test_bpms)]
    sorted_bpms, sorted_orig = _build_bpm_index(tracks)
    active = [True] * len(tracks)
    active[0] = False  # inaktiver Track darf nie erscheinen

    for tol in (0.0, 2.0, 5.0):
        got = _compatible_active_indices(base_bpm, tol, sorted_bpms, sorted_orig, active, excluded_idx=4)
        # Streng aufsteigende Eingabereihenfolge, keine Duplikate, kein inaktiver/ausgeschlossener Track
        assert got == sorted(set(got))
        assert 0 not in got and 4 not in got
        expected_required = [
            idx for idx, tr in enumerate(tracks)
            if active[idx] and idx != 4 and effective_bpm_diff(base_bpm, tr.bpm)[0] <= tol
        ]
        assert set(expected_required).issubset(set(got)), f"Fehlende Indizes bei tol={tol}"


def test_rank_fixed_boundaries_always_calls_rank_pair_candidates_fresh(monkeypatch):
    from hpg_core import pair_candidates as pc

    pl.reset_pair_candidate_cache()
    a = _make_track(20, bpm=140.0, camelot="8A", energy=70)
    b = _make_track(21, bpm=140.0, camelot="8A", energy=70)
    # Erster Lauf waermt den Cache
    pl.generate_playlist_result([a, b], "Warm-Up", bpm_tolerance=2.0)

    strict_calls = 0
    real_rank = pc.rank_pair_candidates

    def spy_rank(*args, **kwargs):
        nonlocal strict_calls
        if not pc.audio_validation_deferred():
            strict_calls += 1
        return real_rank(*args, **kwargs)

    monkeypatch.setattr(pc, "rank_pair_candidates", spy_rank)
    pl.generate_playlist_result([a, b], "Warm-Up", bpm_tolerance=2.0)
    # Strenge Endpruefung darf nicht aus dem globalen Paarcache bedient werden
    assert strict_calls >= 1


def test_pair_cache_is_thread_safe_under_concurrent_reset_and_put():
    import threading

    assert hasattr(pl, "_PAIR_CANDIDATE_CACHE_LOCK")
    pl.reset_pair_candidate_cache()
    a = _make_track(30, bpm=140.0, camelot="8A")
    b = _make_track(31, bpm=140.0, camelot="8A")
    key = pl._pair_candidate_cache_key(a, b, 2.0, None, 7, True, None, None, None)
    pl._pair_cache_put(key, a, b, [])

    errors: list[Exception] = []
    stop = threading.Event()

    def reader():
        try:
            for _ in range(2000):
                pl._pair_cache_get(key, a, b)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)
        finally:
            stop.set()

    def writer():
        try:
            i = 0
            while not stop.is_set():
                if i % 5 == 0:
                    pl.reset_pair_candidate_cache()
                else:
                    pl._pair_cache_put(key, a, b, [])
                i += 1
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    t1 = threading.Thread(target=reader)
    t2 = threading.Thread(target=writer)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert not errors


def test_callback_track_mutation_is_reflected_in_final_ranking():
    pl.reset_pair_candidate_cache()
    a = _make_track(40, bpm=140.0, camelot="8A", energy=70)
    b = _make_track(41, bpm=140.0, camelot="8A", energy=70)
    first = pl.generate_playlist_result([a, b], "Warm-Up", bpm_tolerance=2.0)

    mutated = False

    def mutate_in_progress(order):
        nonlocal mutated
        if not mutated and len(order) == 2:
            mutated = True
            a.keyNote = "F#"
            a.keyMode = "Major"
            a.camelotCode = "2B"
            a.mix_out_candidates[0]["camelot_lokal"] = "2B"
            a.mix_in_candidates[0]["camelot_lokal"] = "2B"

    second = pl.generate_playlist_result(
        [a, b], "Warm-Up", bpm_tolerance=2.0, order_progress=mutate_in_progress
    )
    assert mutated
    assert second.metrics[0].overall_score < first.metrics[0].overall_score

