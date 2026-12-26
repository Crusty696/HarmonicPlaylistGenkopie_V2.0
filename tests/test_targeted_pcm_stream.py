"""Native Kanalfolge, EOF und Metadaten unabhängig vom LUFS-Blockformat."""
from unittest.mock import patch

import numpy as np
import pytest
import soundfile as sf

from hpg_core import analysis, caching
from hpg_core.pcm_identity import pcm_identity
from tests.test_cache_reuse_after_rewrite import titel, PRODUCER


@pytest.mark.parametrize(("extension", "seconds"), [("flac", 3), ("mp3", 3), ("mp3", 22)])
def test_source_tag_keeps_digest(tmp_path, extension, seconds):
    path = tmp_path / ("test." + extension)
    y = np.sin(np.arange(44100 * seconds) * 0.07) * 0.2
    sf.write(path, y, 44100)
    proof = {}
    assert analysis.calculate_file_lufs(str(path), proof)[1] == "complete"
    old_bytes = path.read_bytes()
    if extension == "mp3":
        from mutagen.id3 import ID3, TIT2
        tags = ID3()
        tags.add(TIT2(encoding=3, text=["Titel"]))
        tags.save(path, v1=2)
    else:
        from mutagen.flac import FLAC
        tags = FLAC(path)
        tags["title"] = "Titel"
        tags.save()
    assert path.read_bytes() != old_bytes
    assert pcm_identity(str(path)) == proof["_pcm_identity"]


@pytest.mark.parametrize("subtype", ["PCM_32", "DOUBLE"])
def test_fine_sample_difference(tmp_path, subtype):
    path = tmp_path / "a.wav"
    data = np.full(1000, 0.5)
    sf.write(path, data, 8000, subtype=subtype)
    original = pcm_identity(path)
    data[-1] += 2.0 ** -30
    assert data[-1].astype("float32") == 0.5
    sf.write(path, data, 8000, subtype=subtype)
    assert original and pcm_identity(path) != original


def test_no_unmeasured_proof_on_save(titel):
    path = str(titel.path)
    key = caching.generate_cache_key(path, "r" * 64 + "|neural:" + PRODUCER)
    track = caching.get_cached_track(key, file_path=path)
    del track._pcm_identity
    assert caching.cache_track(key, track)
    assert caching.get_cached_track(key, file_path=path)._pcm_identity is None


@pytest.mark.parametrize("padding", [0, 800, 801])
def test_mp3_decoded_end(padding):
    from types import SimpleNamespace
    from contextlib import nullcontext
    blocks = iter([np.ones((8000, 1), dtype=np.float32), np.empty((0, 1))])
    source = SimpleNamespace(samplerate=8000, channels=1, subtype="MPEG_LAYER_III",
                             format="MP3", frames=8000 + padding, read=lambda *a, **kw: next(blocks))
    with patch.object(sf, "SoundFile", return_value=nullcontext(source)):
        assert bool(pcm_identity("track.mp3")) == (padding <= 800)
