"""Fruehere Analysen bleiben gueltig, wenn sich am Ton nichts geaendert hat."""
import os
import wave
from types import SimpleNamespace

import numpy as np
import pytest

from hpg_core import analysis, caching
from hpg_core import rekordbox_importer as rb
from hpg_core.ai_models import cue_service
from hpg_core.models import Track

PRODUCER = "a" * 64


def _write_wave(path, level, shift=0):
    tone = np.sin(np.arange(8000 * 4) * 2 * np.pi * 440 / 8000)
    tone[np.arange(8000 * 4) % 4000 > 900] *= 0.05
    tone = np.roll(tone, shift)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes((tone * level).astype("<i2").tobytes())


@pytest.fixture
def titel(tmp_path, monkeypatch, request):
    """Gespeicherte Analyse einer echten WAV-Datei in einem isolierten Cache."""
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "cache.db"))
    monkeypatch.setattr(caching, "LOCK_FILE", str(tmp_path / "cache.lock"))
    monkeypatch.setenv("HPG_MIX_ANALYSER_DB", str(tmp_path / "fehlt.db"))
    monkeypatch.setattr(cue_service, "core_fingerprint", lambda: PRODUCER)
    tempo = getattr(request, "param", 128.0)
    mode = "rekordbox_fast_tail" if tempo else "librosa_full_or_tail"
    record = rb.RekordboxTrackData(bpm=tempo, artist="A", title="B", genre="Techno")
    monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: SimpleNamespace(
        get_track_data=lambda _: record, get_track_signature=lambda _: "r" * 64))
    # Jede echte Neuanalyse liefert hier None statt eines Titels.
    monkeypatch.setattr(analysis, "_analyze_rekordbox_path", lambda **_: None)
    monkeypatch.setattr(analysis, "_analyze_audio_path", lambda **_: None)
    caching.init_cache()
    path = tmp_path / "titel.wav"
    _write_wave(path, 9000)
    signature = "r" * 64 + "|neural:" + PRODUCER
    proof = {}
    lufs, status, coverage, channels, rate = analysis.calculate_file_lufs(str(path), proof)
    assert status == "complete"
    y, sr = analysis._load_analysis_audio(str(path), duration=360)
    track = Track(filePath=str(path), fileName=path.name, artist="A", title="B", genre="Techno",
                  bpm=127.5, duration=4.0, analysis_mode=mode,
                  timbre_fingerprint=analysis.generate_timbre_fingerprint(y, sr),
                  rekordbox_signature=signature, lufs=lufs, lufs_status=status,
                  lufs_coverage_seconds=coverage, lufs_channels=channels, lufs_sample_rate=rate)
    track._pcm_identity = proof["_pcm_identity"]
    if not tempo:
        track._audio_tempo_inputs = {"bpm": 127.5, "genre": "Unknown"}
    assert caching.cache_track(caching.generate_cache_key(str(path), signature), track)
    return SimpleNamespace(path=path, record=record)


def _touch(path):
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))


def test_new_write_time_with_same_audio_reuses_the_analysis(titel):
    _touch(titel.path)
    assert analysis.analyze_track(str(titel.path), cache_policy="only") is None
    titel.record.title = "Neuer Titel"
    reused = analysis.analyze_track(str(titel.path))
    assert (reused.bpm, reused.title, reused.analysis_origin) == (127.5, "Neuer Titel", "cache")
    # Danach gilt die Zeile ohne weitere Tonpruefung.
    assert analysis.analyze_track(str(titel.path), cache_policy="only").bpm == 127.5


def test_longer_file_with_same_audio_reuses_the_analysis(titel):
    # Neue Tags verlaengern die Datei, der Ton bleibt gleich.
    data = bytearray(titel.path.read_bytes() + b"JUNK" + (4).to_bytes(4, "little") + b"tags")
    data[4:8] = (len(data) - 8).to_bytes(4, "little")
    titel.path.write_bytes(data)
    assert analysis.analyze_track(str(titel.path)).bpm == 127.5


def test_same_size_with_other_audio_is_analyzed_again(titel):
    size = titel.path.stat().st_size
    _write_wave(titel.path, 3000)
    _touch(titel.path)
    assert titel.path.stat().st_size == size
    assert analysis.analyze_track(str(titel.path)) is None


def test_same_loudness_with_moved_kicks_is_analyzed_again(titel, monkeypatch):
    before = analysis.calculate_file_lufs(str(titel.path))
    _write_wave(titel.path, 9000, shift=1600)
    _touch(titel.path)
    # Die gerundete Lautheit kann gleich bleiben; dann entscheidet der Klang.
    monkeypatch.setattr(analysis, "calculate_file_lufs", lambda _: before)
    assert analysis.analyze_track(str(titel.path)) is None


@pytest.mark.parametrize("titel", [None], indirect=True)
@pytest.mark.parametrize("tag,reused", [(127.5, True), (140.0, False), (None, False)])
def test_without_rekordbox_tempo_the_bpm_tag_must_still_match(titel, monkeypatch, tag, reused):
    monkeypatch.setattr(analysis, "extract_bpm_from_tags", lambda _: tag)
    _touch(titel.path)
    assert (analysis.analyze_track(str(titel.path)) is not None) is reused


def test_other_spelling_of_the_path_reuses_the_analysis(titel):
    _touch(titel.path)
    assert analysis.analyze_track(str(titel.path).replace("\\", "/")).bpm == 127.5


def test_changed_rekordbox_genre_does_not_replace_measured_genre(titel):
    _touch(titel.path)
    titel.record.genre = "Psytrance"
    assert analysis.analyze_track(str(titel.path)).genre == "Techno"


def test_only_named_cues_change_the_rekordbox_signature():
    def signature(*cues):
        importer = rb.RekordboxImporter.__new__(rb.RekordboxImporter)
        importer.get_track_data = lambda _: rb.RekordboxTrackData(bpm=128.0, cue_points=[
            {"position": position, "name": name, "type": 0, "hot_cue_number": None, "color": color}
            for position, name, color in cues])
        importer.get_beatgrid = importer.get_phrases = lambda _: []
        return importer.get_track_signature("titel.wav")

    named = (10.0, "MIX IN", None)
    before = signature(named, (20.0, "CUE(Auto)", None), (30.0, "", None))
    assert before == signature((31.0, None, 4), named) == signature((10.0, "MIX IN", 7))
    assert before != signature((11.0, "MIX IN", None))
    assert before != signature((10.0, "MIX OUT", None))
    assert before != signature()


_PHRASE = {"mood": 1, "kind": 1, "fill": 0}
GRID = ({"start_s": 0.0, "end_s": 2.0, "label": "Intro", **_PHRASE},
        {"start_s": 2.0, "end_s": 4.0, "label": "Down", **_PHRASE})


@pytest.fixture
def in_rekordbox(titel, monkeypatch):
    """Dieselbe gespeicherte Analyse mit Phrasen und Tonart aus Rekordbox."""
    signature = "r" * 64 + "|neural:" + PRODUCER
    key = caching.generate_cache_key(str(titel.path), signature)
    track = caching.get_cached_track(key, file_path=str(titel.path))
    track.phrases, track.camelotCode = [dict(item) for item in GRID], "8A"
    track.phrase_grid = [0.0, 2.0, 4.0]
    track.beatgrid_source, track.beatgrid_status = "rekordbox", "verified"
    track.beatgrid_windows_checked, track.beatgrid_max_phase_error_ms = 3, 1.0
    track.downbeat_confidence, track.bar_position_status = 1.0, "reference_candidate"
    track.bpm = titel.record.bpm
    assert caching.cache_track(key, track)
    titel.record.camelot_code = "8A"
    state = SimpleNamespace(path=titel.path, record=titel.record, signature="r" * 64,
                            phrases=[dict(item) for item in GRID], available=True, analyses=[])
    monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: SimpleNamespace(
        is_available=lambda: state.available,
        get_track_data=lambda _: state.record if state.available else None,
        get_track_signature=lambda _: state.signature if state.available else "",
        get_phrases=lambda _path, duration=None: state.phrases))
    for name in ("_analyze_rekordbox_path", "_analyze_audio_path"):
        monkeypatch.setattr(analysis, name, lambda **_: state.analyses.append(1))
    monkeypatch.delenv("HPG_DISABLE_REKORDBOX", raising=False)
    return state


@pytest.mark.parametrize("policy", ["reuse", "only"])
def test_locked_rekordbox_does_not_start_a_new_analysis(in_rekordbox, policy):
    in_rekordbox.available = False
    reused = analysis.analyze_track(str(in_rekordbox.path), cache_policy=policy)
    assert (reused.bpm, reused.camelotCode, reused.analysis_origin) == (128.0, "8A", "cache")
    assert not in_rekordbox.analyses


@pytest.mark.parametrize("policy", ["only", "reuse"])
def test_switched_off_rekordbox_keeps_its_own_analysis(in_rekordbox, monkeypatch, policy):
    in_rekordbox.available = False
    monkeypatch.setenv("HPG_DISABLE_REKORDBOX", "1")
    hit = analysis.analyze_track(str(in_rekordbox.path), cache_policy=policy)
    assert hit.analysis_origin == "cache" and hit.phrases == list(GRID)
    assert not in_rekordbox.analyses


@pytest.mark.parametrize("attribute,value", [("rating", 4), ("color", "Blue")])
def test_rating_or_colour_change_in_rekordbox_keeps_the_analysis(in_rekordbox, monkeypatch, attribute, value):
    # Ein frei erfundener zweiter Hash belegt keinen kosmetischen Wechsel.
    state = in_rekordbox
    importer = object.__new__(rb.RekordboxImporter)
    importer.is_available = lambda: True
    importer.get_track_data = lambda _: state.record
    importer.get_beatgrid = lambda _: [dict(time=i / 2, beat=i % 4 + 1) for i in range(9)]
    importer.get_phrases = lambda _, duration=None: state.phrases
    monkeypatch.setattr(analysis, "get_rekordbox_importer", lambda: importer)
    path = str(state.path)
    old = caching.get_cached_track(caching.generate_cache_key(path, state.signature + "|neural:" + PRODUCER))
    old.rekordbox_signature = importer.get_track_signature(path) + "|neural:" + PRODUCER
    assert caching.cache_track(caching.generate_cache_key(path, old.rekordbox_signature), old)
    setattr(state.record, attribute, value)
    assert importer.get_track_signature(path) != old.rekordbox_signature.split("|")[0]
    assert analysis.analyze_track(path, cache_policy="only").rekordbox_signature == old.rekordbox_signature
    assert analysis.analyze_track(str(in_rekordbox.path)).analysis_origin == "cache"
    assert not in_rekordbox.analyses
    # Danach gilt die Zeile direkt.
    assert analysis.analyze_track(str(in_rekordbox.path), cache_policy="only").bpm == 128.0


def _moved_grid(state):
    state.phrases = [{**item, "start_s": item["start_s"] + 0.1} for item in GRID]


@pytest.mark.parametrize("change", [
    _moved_grid,
    lambda state: setattr(state.record, "bpm", 129.0),
    lambda state: setattr(state.record, "camelot_code", "9A"),
    lambda state: setattr(state.record, "genre", "Psytrance"),
    lambda state: setattr(state.record, "cue_points", [{"position": 1.0, "name": "Drop"}]),
])
@pytest.mark.parametrize("policy", ["only", "reuse"])
def test_changed_rekordbox_measurement_keeps_analysis(in_rekordbox, change, policy):
    path = str(in_rekordbox.path)
    previous = caching.track_to_dict(analysis.analyze_track(path, cache_policy=policy))
    in_rekordbox.signature = "s" * 64
    change(in_rekordbox)
    assert caching.track_to_dict(analysis.analyze_track(path, cache_policy=policy)) == previous
    assert not in_rekordbox.analyses


@pytest.mark.parametrize("titel", [None], indirect=True)
@pytest.mark.parametrize("tag, reused", [(63.75, True), (60.0, False)])
def test_half_tempo_tag_corrected_by_the_analysis_still_matches(titel, monkeypatch, tag, reused):
    # Die Analyse hatte das halbe Tag-Tempo bereits auf 127,5 korrigiert.
    key = caching.generate_cache_key(str(titel.path), "r" * 64 + "|neural:" + PRODUCER)
    track = caching.get_cached_track(key, file_path=str(titel.path))
    track.genre = titel.record.genre = "Tech House"
    track._audio_tempo_inputs = {"bpm": 63.75, "genre": "Tech House"}
    monkeypatch.setattr(analysis, "extract_metadata", lambda _: ("A", "B", "Tech House"))
    assert caching.cache_track(key, track)
    monkeypatch.setattr(analysis, "extract_bpm_from_tags", lambda _: tag)
    _touch(titel.path)
    assert (analysis.analyze_track(str(titel.path)) is not None) is reused
