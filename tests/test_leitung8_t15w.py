"""Exakter Rekordbox-Pfad mit synthetischer Stille und echten ID3-Frames."""
import ntpath
import wave

import pytest
from mutagen.id3 import TIT2, TPE1, TSRC
from mutagen.wave import WAVE

from hpg_core.rekordbox_importer import RekordboxImporter, RekordboxTrackData


def _write_fixture(path, title, artist="Artist", isrc=None, *, padding=0, seconds=1):
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        stream.writeframes(bytes(16000 * seconds))
    audio = WAVE(path)
    audio.add_tags()
    for frame, text in ((TIT2, title), (TPE1, artist), (TSRC, isrc)):
        if text:
            audio.tags.add(frame(encoding=3, text=[text]))
    audio.save(padding=lambda _: padding)


def _lookup(path, size):
    record = RekordboxTrackData(title="Sun (Original Mix)", artist="Artist",
                                isrc="GBKQU1572232", duration=1, file_size=size)
    importer = RekordboxImporter.__new__(RekordboxImporter)
    importer.db = object()
    importer._ambiguous_paths = set()
    importer.track_cache = {ntpath.normcase(ntpath.normpath(str(path))): record}
    return importer, record


@pytest.mark.parametrize("db_id,tag", [("---", "..."), ("___", "___"), ("--", "--")])
def test_punctuation_only_isrc_cannot_override_contradictory_tags(tmp_path, db_id, tag):
    path = tmp_path / "fixture.wav"
    _write_fixture(path, "Other Track", artist="Other Artist", isrc=tag)
    importer, record = _lookup(path, path.stat().st_size)
    record.isrc = db_id
    assert importer.get_track_data(str(path)) is None
    assert importer._identity_verdict(record, {"isrc": tag}) is None
    assert importer._identity_verdict(
        record, {"isrc": tag, "artist": record.artist, "title": record.title}
    ) is True
    source = dict(file_size=record.file_size, duration=record.duration, isrc=db_id,
                  artist=record.artist, title=record.title)
    assert not importer._identity_matches(record, source)


@pytest.mark.parametrize("title,isrc,seconds,accepted", [
    ("Sun feat. Anne-Marie (Original Mix)", None, 1, True),
    ("Sun feat. Guest—Club Remix", None, 1, False),
    ("Sun feat. Guest -Radio Edit", None, 1, False),
    ("Sun feat. Anne-Marie (Original Mix)", "GBKQU1572233", 1, False),
    ("Retitled", "gb-kqu-15-72232", 1, True),
    ("Sun (Original Mix)", "GBKQU1572232", 5, False),
])
def test_rewritten_exact_path_with_large_tag_change(tmp_path, title, isrc, seconds, accepted):
    path = tmp_path / "fixture.wav"
    _write_fixture(path, "Sun (Original Mix)", isrc="GBKQU1572232")
    importer, record = _lookup(path, path.stat().st_size)
    assert importer.get_track_data(str(path)) is record

    _write_fixture(path, title, isrc=isrc, padding=70000, seconds=seconds)
    assert path.stat().st_size - record.file_size > 65536
    assert importer.get_track_data(str(path)) is (record if accepted else None)


@pytest.mark.parametrize("difference,accepted", [(65536, True), (65537, False)])
def test_first_lookup_size_boundary_with_title_only(tmp_path, difference, accepted):
    path = tmp_path / "fixture.wav"
    _write_fixture(path, "Sun (Original Mix)", artist=None)
    importer, record = _lookup(path, path.stat().st_size + difference)
    assert importer.get_track_data(str(path)) is (record if accepted else None)
