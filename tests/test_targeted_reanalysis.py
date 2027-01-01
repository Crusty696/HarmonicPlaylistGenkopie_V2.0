"""Vom echten Decoder bis zur zweiten Abfrage desselben SQLite-Bestands."""
from unittest.mock import Mock

import pytest
from mutagen.id3 import TIT2
from mutagen.wave import WAVE

from hpg_core import analysis, caching
from hpg_core.pcm_identity import pcm_identity
from tests.test_analyze_track import _create_click_wav
from tests.test_cache_reuse_after_rewrite import PRODUCER, _touch, titel


def test_name_rewrite_without_tempo_preserves_measured_track(tmp_path, monkeypatch):
    monkeypatch.setenv("HPG_DISABLE_REKORDBOX", "1")
    monkeypatch.setenv("HPG_MIX_ANALYSER_DB", str(tmp_path / "absent.db"))
    for key in ("HPG_BEAT_MODEL_DIR", "HPG_CUE_MODEL_DIR"):
        monkeypatch.setenv(key, str(tmp_path / "absent-models"))
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "cache.db"))
    monkeypatch.setattr(caching, "LOCK_FILE", str(tmp_path / "lock"))
    caching.init_cache()
    path = str(tmp_path / "test.wav")
    _create_click_wav(path, bpm=128., duration=30.)
    track = analysis.analyze_track(path)
    assert track is not None
    actual = pcm_identity(path)
    assert actual and analysis.analyze_track(path, cache_policy="only")._pcm_identity == actual
    tags = WAVE(path)
    tags.add_tags()
    tags.tags.add(TIT2(encoding=3, text=["Titelname"]))
    tags.save()
    assert pcm_identity(path) == actual
    assert analysis.analyze_track(path, cache_policy="only") is None
    fresh = Mock(wraps=analysis._analyze_audio_path)
    monkeypatch.setattr(analysis, "_analyze_audio_path", fresh)
    current = analysis.analyze_track(path)
    fresh.assert_not_called()
    assert current.title == "Titelname" and current.bpm == track.bpm
    assert analysis.analyze_track(path, cache_policy="only")._pcm_identity == actual

    # Nur bei geändertem Ton einmal erneut vollständig durch die DSP-Pipeline.
    _create_click_wav(path, bpm=142., duration=30.)
    changed = pcm_identity(path)
    assert changed and changed != actual
    assert analysis.analyze_track(path, cache_policy="only") is None
    fresh.assert_not_called()
    rebuilt = analysis.analyze_track(path)
    assert rebuilt.analysis_origin == "fresh" and rebuilt._pcm_identity == changed
    for policy in ("only", "reuse"):
        result = analysis.analyze_track(path, cache_policy=policy)
        assert result.analysis_origin == "cache" and result._pcm_identity == changed
    fresh.assert_called_once()


@pytest.mark.parametrize("titel", [None], indirect=True)
@pytest.mark.parametrize("locked", [False, True])
def test_changed_bpm_tag_must_not_be_proved_by_old_result(titel, monkeypatch, locked):
    path = str(titel.path)
    key = caching.generate_cache_key(path, "r" * 64 + "|neural:" + PRODUCER)
    old = caching.get_cached_track(key, file_path=path)
    old.genre = titel.record.genre = "Psytrance"
    old.bpm = 138.
    old._audio_tempo_inputs = {"bpm": 138., "genre": "Psytrance"}
    assert caching.cache_track(key, old)
    if locked:
        monkeypatch.delenv("HPG_DISABLE_REKORDBOX", raising=False)
        monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: Mock(
            is_available=lambda: False, get_track_data=lambda _: None, get_track_signature=lambda _: ""))
    _touch(titel.path)
    monkeypatch.setattr(analysis, "extract_metadata", lambda _: ("A", "B", "Psytrance"))
    monkeypatch.setattr(analysis, "extract_bpm_from_tags", lambda _: 69.)
    fresh = Mock(return_value=None)
    monkeypatch.setattr(analysis, "_analyze_audio_path", fresh)
    assert analysis.analyze_track(path) is None
    fresh.assert_called_once()
    assert analysis.analyze_track(path, cache_policy="only") is None


@pytest.mark.parametrize("titel", [None, 128.], indirect=True)
def test_first_external_tempo_only_invalidates_audio_tempo(titel, monkeypatch):
    from hpg_core import mix_analyser_metadata

    path = str(titel.path)
    monkeypatch.delenv("HPG_DISABLE_REKORDBOX", raising=False)
    monkeypatch.setattr(analysis, "read_collection_metadata", lambda _: {"bpm": 141.})
    monkeypatch.setattr(mix_analyser_metadata, "read_collection_metadata", analysis.read_collection_metadata)
    fresh = Mock(return_value=None)
    monkeypatch.setattr(analysis, "_analyze_audio_path", fresh)
    only = analysis.analyze_track(path, cache_policy="only")
    fresh.assert_not_called()
    preview = caching.cached_folder_tracks(str(titel.path.parent))
    reused = analysis.analyze_track(path)
    if titel.record.bpm:
        assert only.bpm == reused.bpm == 127.5
        assert [t.bpm for t in preview] == [127.5]
        fresh.assert_not_called()
    else:
        assert only is None and reused is None
        assert preview == []
        fresh.assert_called_once()


@pytest.mark.parametrize("titel", [None], indirect=True)
@pytest.mark.parametrize("new_bpm", [128., 140., None])
def test_offline_external_tempo_is_still_bound(titel, monkeypatch, new_bpm):
    from hpg_core.mix_analyser_metadata import metadata_signature

    path = str(titel.path)
    old_sig = "r" * 64 + "|neural:" + PRODUCER
    saved = caching.get_cached_track(caching.generate_cache_key(path, old_sig), file_path=path)
    # Schon vor dem externen Eintrag existierte ein älterer Stand ohne mixdb.
    # Die reguläre Archivierung entfernt diesen beim Schreiben der Bindung.
    saved.rekordbox_signature = "r" * 64 + metadata_signature({"bpm": 128.}) + "|neural:" + PRODUCER
    saved._audio_tempo_inputs = {"bpm": 128., "genre": "Unknown"}
    saved.bpm = 128.
    assert caching.cache_track(caching.generate_cache_key(path, saved.rekordbox_signature), saved)
    monkeypatch.delenv("HPG_DISABLE_REKORDBOX", raising=False)
    monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: Mock(
        is_available=lambda: False, get_track_data=lambda _: None, get_track_signature=lambda _: ""))
    monkeypatch.setattr(analysis, "read_collection_metadata", lambda _: {"bpm": new_bpm})
    fresh = Mock(return_value=None)
    monkeypatch.setattr(analysis, "_analyze_audio_path", fresh)
    only = analysis.analyze_track(path, cache_policy="only")
    fresh.assert_not_called()
    reuse = analysis.analyze_track(path)
    if new_bpm == 128.:
        assert only.bpm == reuse.bpm == 128.
        fresh.assert_not_called()
    else:
        assert only is None and reuse is None
        fresh.assert_called_once()
