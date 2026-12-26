"""Nur sichere Treffer nach einer umgeschriebenen WAV übernehmen."""
import sqlite3
import wave
from contextlib import closing
from unittest.mock import Mock

import numpy as np
import pytest

from hpg_core import analysis, caching
from hpg_core.models import Track
from tests.test_caching import _ai_metadata
from tests.test_cache_reuse_after_rewrite import (
    PRODUCER, _touch, _write_wave, in_rekordbox, titel,
)


def _write_samples(path, samples):
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(samples.shape[1] if samples.ndim == 2 else 1)
        stream.setsampwidth(2)
        stream.setframerate(8000)
        stream.writeframes(samples.astype("<i2").tobytes())


def _seed(path, samples):
    _write_samples(path, samples)
    source = str(path)
    proof = {}
    measurements = analysis.calculate_file_lufs(source, proof)
    lufs, status, coverage, channels, rate = measurements
    assert status == "complete"
    y, sr = analysis._load_analysis_audio(source, duration=360)
    signature = "r" * 64 + "|neural:" + PRODUCER
    track = Track(
        filePath=source, fileName=path.name, artist="A", title="B", genre="Techno",
        bpm=127.5, duration=len(samples) / 8000, analysis_mode="rekordbox_fast_tail",
        rekordbox_signature=signature, lufs=lufs, lufs_status=status,
        lufs_coverage_seconds=coverage, lufs_channels=channels, lufs_sample_rate=rate,
        timbre_fingerprint=analysis.generate_timbre_fingerprint(y, sr),
    )
    assert track.timbre_fingerprint
    track._pcm_identity = proof["_pcm_identity"]
    assert caching.cache_track(caching.generate_cache_key(source, signature), track)
    assert analysis.analyze_track(source, cache_policy="only").bpm == 127.5
    return measurements


def _expect_reanalysis(path, monkeypatch):
    analyze = Mock(return_value=None)
    monkeypatch.setattr(analysis, "_analyze_rekordbox_path", analyze)
    _touch(path)
    source = str(path)
    assert analysis.analyze_track(source, cache_policy="only") is None
    analyze.assert_not_called()
    result = analysis.analyze_track(source, cache_policy="reuse")
    following = analysis.analyze_track(source, cache_policy="only")
    assert (result is None, following is None, analyze.call_count) == (True, True, 1)


def test_inverted_polarity_requires_reanalysis(titel, monkeypatch):
    before = analysis.calculate_file_lufs(str(titel.path))
    _write_wave(titel.path, -9000)
    assert analysis.calculate_file_lufs(str(titel.path)) == before
    _expect_reanalysis(titel.path, monkeypatch)


@pytest.mark.parametrize("change", ["stereo", "tail_after_360s"])
def test_same_loudness_and_mono_window_do_not_prove_identity(titel, monkeypatch, change):
    with wave.open(str(titel.path), "rb") as stream:
        tone = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2")
    if change == "stereo":
        original = np.column_stack((tone, np.zeros_like(tone)))
        changed = original[:, ::-1]
        assert np.array_equal(original.mean(axis=1), changed.mean(axis=1))
    else:
        original = np.concatenate((np.tile(tone, 90), np.zeros(8 * 8000, dtype="<i2")))
        original[361 * 8000:362 * 8000] = tone[:8000]
        changed = original.copy()
        changed[361 * 8000:362 * 8000] = 0
        changed[365 * 8000:366 * 8000] = tone[:8000]
        assert np.array_equal(original[:360 * 8000], changed[:360 * 8000])
    assert not np.array_equal(original, changed)
    before = _seed(titel.path, original)
    _write_samples(titel.path, changed)
    assert analysis.calculate_file_lufs(str(titel.path)) == before
    _expect_reanalysis(titel.path, monkeypatch)


def test_legacy_row_needs_proof_only_after_rewrite(titel, monkeypatch):
    source = str(titel.path)
    key = caching.generate_cache_key(source, "r" * 64 + "|neural:" + PRODUCER)
    with closing(sqlite3.connect(titel.path.parent / "cache.db")) as db:
        with db:
            assert db.execute(
                "UPDATE cache SET data=json_remove(data, '$._pcm_identity') WHERE key=?",
                (key,),
            ).rowcount == 1
    for policy in ("only", "reuse"):
        assert analysis.analyze_track(source, cache_policy=policy).bpm == 127.5
    _expect_reanalysis(titel.path, monkeypatch)


@pytest.mark.parametrize("with_proof", [False, True])
def test_ai_merge_preserves_only_original_pcm_proof(titel, monkeypatch, with_proof):
    source = str(titel.path)
    key = caching.generate_cache_key(source, "r" * 64 + "|neural:" + PRODUCER)
    track = caching.get_cached_track(key, file_path=source)
    original = track._pcm_identity
    assert original
    if not with_proof:
        # Vollständige LUFS-Werte allein belegen den früher analysierten Ton nicht.
        del track._pcm_identity
        assert caching.cache_track(key, track)
    expected = original if with_proof else None
    assert caching.get_cached_track(key, file_path=source)._pcm_identity == expected
    metadata = dict(_ai_metadata(), mix_in_time=0.5, mix_out_time=3.5)
    assert caching.merge_cached_ai_metadata(key, source, metadata, expected_source_key=key)
    merged = caching.get_cached_track(key, file_path=source)
    assert merged.ai_metadata == metadata
    assert merged._pcm_identity == expected
    if with_proof:
        _touch(titel.path)
        assert analysis.analyze_track(source, cache_policy="reuse").analysis_origin == "cache"
    else:
        _expect_reanalysis(titel.path, monkeypatch)


@pytest.mark.parametrize("inverted", [True, False])
def test_locked_rekordbox_requires_matching_pcm_after_rewrite(in_rekordbox, inverted):
    state = in_rekordbox
    state.available = False
    source = str(state.path)
    assert analysis.analyze_track(source, cache_policy="only").camelotCode == "8A"
    if inverted:
        _write_wave(state.path, -9000)
    _touch(state.path)
    assert analysis.analyze_track(source, cache_policy="only") is None
    assert not state.analyses
    result = analysis.analyze_track(source, cache_policy="reuse")
    if inverted:
        assert result is None
        assert analysis.analyze_track(source, cache_policy="only") is None
    else:
        assert (result.camelotCode, result.analysis_origin) == ("8A", "cache")
        assert not state.analyses
