"""Quellwechsel beim portablen Blindtest, ausschließlich synthetische WAVs."""

import os

import numpy as np
import pytest
import soundfile as sf

from tools.prepare_dj_blind_test import prepare


@pytest.mark.parametrize("field", ["hpg", "baseline"])
@pytest.mark.parametrize("phase", ["before_conversion", "after_read"])
def test_source_change_blocks_publication(tmp_path, monkeypatch, field, phase):
    for name, level in [("hpg", 0.1), ("baseline", 0.2), ("replacement", 0.3)]:
        sf.write(tmp_path / f"{name}.wav", np.full(800, level), 8000)
    manifest = tmp_path / "manifest.csv"
    manifest.write_text("pair_id,hpg_clip,baseline_clip\np1,hpg.wav,baseline.wav\n", encoding="utf-8")
    output, key = tmp_path / "session", tmp_path / "private" / "key.csv"
    source = tmp_path / f"{field}.wav"
    replacement = (tmp_path / "replacement.wav").read_bytes()
    before = source.stat()
    changed = False

    def change():
        nonlocal changed
        assert len(replacement) == before.st_size
        source.write_bytes(replacement)
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
        changed = True

    def progress(*_):
        if phase == "before_conversion":
            change()
        else:
            # Nach Schließen der Quelle, vor dem Eintrag in den Schlüssel.
            original = sf.SoundFile.__exit__

            def close(audio, *args):
                result = original(audio, *args)
                if not changed and audio.mode == "r" and os.path.samefile(audio.name, source):
                    change()
                return result

            monkeypatch.setattr(sf.SoundFile, "__exit__", close)

    with pytest.raises(ValueError, match="Quellclip.*p1"):
        prepare(manifest, output, key, progress=progress)
    assert changed and source.read_bytes() == replacement
    assert not output.exists() and not key.exists()
    assert not list(tmp_path.glob("hpg_blind_*"))
