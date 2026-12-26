"""Gekürzte PSSI-Enden im RB-Schlüssel bei längerer WAV-Datei."""
import wave
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hpg_core import analysis, caching, track_metadata
from hpg_core.ai_models import cue_service
from hpg_core.models import Track
from hpg_core.rekordbox_importer import RekordboxImporter, RekordboxTrackData
from hpg_core.rekordbox_phrases import phrase_grid_from_phrases
from hpg_core.rekordbox_readonly import ReadOnlyRekordboxError
from tests.test_cache_reuse_after_rewrite import PRODUCER


class _Tags(dict):
    get_tag = dict.__getitem__


@pytest.fixture
def cached_pssi(tmp_path, monkeypatch):
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "isolated.db"))
    monkeypatch.setattr(caching, "LOCK_FILE", str(tmp_path / "isolated.lock"))
    monkeypatch.setattr(analysis, "read_collection_metadata", lambda _: {})
    monkeypatch.setattr(track_metadata, "read_collection_metadata", lambda _: {})
    monkeypatch.setattr(cue_service, "core_fingerprint", lambda: PRODUCER)
    monkeypatch.delenv("HPG_DISABLE_REKORDBOX", raising=False)
    caching.init_cache()
    path = str(tmp_path / "synthetic.wav")
    with wave.open(path, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", ""))
        wav.writeframes(bytes(3009 * 800 * 2))
    with wave.open(path, "rb") as wav:
        duration = wav.getnframes() / wav.getframerate()
    assert duration == 300.9

    record = RekordboxTrackData(content_id="1", duration=300, bpm=120., genre="Techno",
                               artist="A", title="B", camelot_code="8A")
    times = [.25 + i * .5 for i in range(602)]
    beats = [1 + i % 4 for i in range(len(times))]
    pqtz = SimpleNamespace(times=times, beats=beats, get=lambda: (beats, [120.] * len(times), times))
    pssi = SimpleNamespace(mood=1, end_beat=601, entries=[
        SimpleNamespace(beat=1, kind=1), SimpleNamespace(beat=577, kind=6)])
    tags = _Tags(PQTZ=pqtz, PSSI=SimpleNamespace(content=pssi))
    rb = object.__new__(RekordboxImporter)
    rb.db = object()
    rb._beatgrid_cache, rb._phrases_cache, rb._anlz_files_by_kind = {}, {}, {}
    rb.get_track_data = lambda _: record
    rb.is_available = lambda: True
    rb._read_anlz_files = lambda _: [tags]
    monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: rb)
    analyze = Mock(return_value=None)
    monkeypatch.setattr(analysis, "_analyze_rekordbox_path", analyze)
    monkeypatch.setattr(analysis, "_analyze_audio_path", Mock(side_effect=AssertionError("Audiofallback")))

    signature = rb.get_track_signature(path) + "|neural:" + PRODUCER
    assert rb.get_phrases(path)[-1]["end_s"] == 300.
    phrases = rb.get_phrases(path, duration=duration)
    assert phrases[-1]["end_s"] == 300.25
    old = Track(path, "synthetic.wav", artist="A", title="B", genre="Techno", bpm=120.,
                camelotCode="8A", duration=duration, analysis_mode="rekordbox_fast_tail",
                beatgrid_source="rekordbox", beatgrid_status="verified",
                beatgrid_windows_checked=3, beatgrid_max_phase_error_ms=1.,
                downbeat_confidence=1., bar_position_status="reference_candidate",
                phrases=phrases, phrase_grid=phrase_grid_from_phrases(phrases),
                rekordbox_signature=signature)
    key = caching.generate_cache_key(path, signature)
    assert caching.cache_track(key, old)
    return rb, path, pssi, duration, signature, key, phrases, analyze


@pytest.mark.parametrize("policy", ["only", "reuse"])
@pytest.mark.parametrize("changed", [False, True], ids=["unchanged", "end_beat_moved"])
def test_pssi_end_beyond_rekordbox_duration(cached_pssi, policy, changed):
    rb, path, pssi, duration, signature, key, phrases, analyze = cached_pssi

    if changed:
        pssi.end_beat = 602
    current = rb.get_track_signature(path) + "|neural:" + PRODUCER
    assert current == signature and caching.generate_cache_key(path, current) == key
    assert rb.get_track_read_status(path) == {"beatgrid": "ok", "phrases": "ok"}
    assert rb.get_phrases(path)[-1]["end_s"] == 300.
    expected = rb.get_phrases(path, duration=duration)[-1]["end_s"]
    assert expected == (300.75 if changed else 300.25)
    hit = analysis.analyze_track(path, cache_policy=policy)
    if changed:
        assert hit is None, (hit.phrases[-1]["end_s"], expected)
        assert analyze.call_count == int(policy == "reuse")
    else:
        assert hit.analysis_origin == "cache" and hit.phrases == phrases
        analyze.assert_not_called()


@pytest.mark.parametrize("policy", ["only", "reuse"])
@pytest.mark.parametrize("failure", ["readonly_error", "closed_empty"])
def test_pssi_reader_lost_after_signature(cached_pssi, monkeypatch, policy, failure):
    rb, path, _, duration, signature, _, phrases, analyze = cached_pssi
    rb.track_cache = {path: rb.get_track_data(path)}
    rb.basename_cache, rb._ambiguous_paths = {}, set()
    rb._downbeat_cache, rb._anlz_cache = {}, {}
    rb.is_available = RekordboxImporter.is_available.__get__(rb)
    rb.get_track_data = rb.track_cache.get
    read_phrases = rb.get_phrases
    read_signature = rb.get_track_signature
    events = []

    def signature_for_file(file_path):
        digest = read_signature(file_path)
        assert digest + "|neural:" + PRODUCER == signature
        assert rb.get_track_read_status(file_path) == {"beatgrid": "ok", "phrases": "ok"}
        events.append("signature")
        return digest

    def read_after_signature(file_path, *, duration=None):
        if duration is None:
            return read_phrases(file_path)
        events.append(duration)
        if failure == "readonly_error":
            # Der echte PSSI-Reader schließt beim Lesefehler selbst.
            rb._read_anlz_files = Mock(side_effect=ReadOnlyRekordboxError("Reader gesperrt"))
        else:
            rb.close()
        return read_phrases(file_path, duration=duration)

    monkeypatch.setattr(rb, "get_track_signature", signature_for_file)
    monkeypatch.setattr(rb, "get_phrases", read_after_signature)
    hit = analysis.analyze_track(path, cache_policy=policy)
    assert events[:2] == ["signature", duration] and not rb.is_available()
    assert hit is not None and hit.analysis_origin == "cache"
    assert hit.rekordbox_signature == signature and hit.phrases == phrases
    analyze.assert_not_called()
    analysis._analyze_audio_path.assert_not_called()
