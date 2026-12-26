"""Quellton in Decoder-Reihenfolge prüfen, unabhängig von Container-Tags."""
import hashlib
import logging

import numpy as np
import soundfile as sf


def source_blocks(path, block_frames, decoded=None):
    """Bis zum echten EOF lesen. Niemals einen Teilhash als Beleg ausgeben."""
    with sf.SoundFile(path) as source:
        # Der LUFS-Pfad verwendet float32. Für int32 und double müssen auch
        # Änderungen unterhalb der float32-Auflösung den Beleg entwerten.
        wide = source.subtype in {"PCM_32", "DOUBLE"}
        dtype = "float64" if wide else "float32"
        digest = hashlib.sha256(
            f"pcm-v1/{source.samplerate}/{source.channels}/{dtype}/".encode("ascii")
        )
        # Die MP3-Ausgabe von libsndfile kann von der Lesegröße abhängen.
        # Daher auch beim Nachvergleich dieselben 10 Sekunden wie bei LUFS.
        if block_frames is None:
            block_frames = source.samplerate * 10
        frames = 0
        while True:
            block = source.read(block_frames, dtype=dtype, always_2d=True)
            if not len(block):
                break
            if decoded is not None:
                digest.update(np.ascontiguousarray(block, dtype="<f8" if wide else "<f4"))
            frames += len(block)
            yield block.astype(np.float32, copy=False)
        # MP3-Header können die Länge geringfügig überschätzen (LUFS-Grenze).
        tolerance = source.samplerate // 10 if source.format == "MP3" else 0
        if decoded is not None and frames and frames + tolerance >= source.frames:
            digest.update(frames.to_bytes(8, "little"))
            decoded["_pcm_identity"] = digest.hexdigest()


def pcm_identity(path):
    """Kein Vergleichsbeleg bei unvollständigem oder nicht nativ lesbarem Ton."""
    decoded = {}
    try:
        for _ in source_blocks(path, None, decoded):
            pass
    except (OSError, RuntimeError, ValueError, TypeError) as error:
        logging.getLogger(__name__).debug("Kein PCM-Beleg: %s", error)
        return None
    return decoded.get("_pcm_identity")
