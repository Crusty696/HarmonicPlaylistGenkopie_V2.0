"""Punkt 6: Der Klang wird mit dem Genre aus der Datei verglichen, ersetzt es aber nie."""
from types import SimpleNamespace

import pytest

from hpg_core import genre_sound
from hpg_core.genre_sound import genre_contradiction, sound_world


def _track(bpm, genre, **changes):
    values = dict(
        fileName="a.mp3", filePath="C:/a.mp3", genre=genre, detected_genre=genre, genre_source="id3_tag",
        beatgrid_status="verified", energy=80, bass_intensity=80, brightness=22, danceability=94, avg_bass=90.0, avg_mids=8.0,
        avg_highs=2.0, percussive_ratio=0.33, spectral_flatness=0.03, bpm=bpm,
        mfcc_fingerprint=[0.0] * 13, timbre_fingerprint=[0.0] * 13)
    return SimpleNamespace(**{**values, **changes})


@pytest.fixture
def tempo_only(monkeypatch):
    """Nur das Tempo zaehlt: 132 BPM ist die Mitte, 10 BPM Abstand sind sicher."""
    monkeypatch.setattr(genre_sound, "_WEIGHTS", (0.0,) * 9 + (1.0,) + (0.0,) * 26)
    monkeypatch.setattr(genre_sound, "_BIAS", -132.0)


def test_clear_contradiction_names_the_world_of_the_sound(tempo_only):
    assert genre_contradiction(_track(122.0, "Psytrance")) == "Techno"
    assert genre_contradiction(_track(142.0, "Techno")) == "Psytrance"


@pytest.mark.parametrize("track", [
    _track(142.0, "Psytrance"),
    _track(71.0, "Psytrance"),
    _track(131.0, "Psytrance"),
    _track(122.0, "Psytrance", genre_source="audio_analysis"),
    _track(122.0, "Drum & Bass"),
    _track(122.0, "Psytrance", timbre_fingerprint=[]),
    _track(122.0, "Psytrance", energy=float("nan")),
    _track(122.0, "Psytrance", energy=None),
    _track(0.0, "Psytrance"),
    _track(122.0, "Psytrance", beatgrid_status="mismatch"),
], ids=["gleich", "halbes-tempo", "unsicher", "nicht-aus-datei", "andere-welt", "ohne-klang", "nan", "none", "ohne-tempo", "takt-unbestaetigt"])
def test_no_warning_without_a_certain_contradiction(tempo_only, track):
    assert genre_contradiction(track) is None


def test_weights_match_the_fields():
    assert len(genre_sound._WEIGHTS) == len(genre_sound.FIELDS) + 26
    assert 0.5 <= sound_world(_track(140.0, "Psytrance"))[1] <= 1.0
