"""Genre-Angaben aus einer tatsächlich geschriebenen Rekordbox-XML lesen."""
from xml.etree import ElementTree

import pytest

from hpg_core.exporters.rekordbox_xml_exporter import RekordboxXMLExporter
from hpg_core.models import Track


@pytest.mark.parametrize("raw,detected,source,expected", [
    ("Progressive Psytrance", "Progressive", "id3_tag", "Psytrance"),
    ("Progressive Psy-Trance", "Progressive", "id3_tag", "Psytrance"),
    ("  PROGRESSIVE PSY TRANCE  ", " Progressive ", "id3_tag", "Psytrance"),
    ("Progressive Psytrance", "Progressive", "manual", "Progressive"),
    ("Progressive Psytrance", "Techno", "manual", "Techno"),
    ("Progressive Psytrance", "Progressive", "audio_analysis", "Progressive"),
    ("Progressive Psytrance", "Progressive", "", "Progressive"),
    ("Progressive House", "Progressive", "id3_tag", "Progressive"),
    (" Progressive Psytrance ", " unknown ", "", "Progressive Psytrance"),
    (" Drum & Bass ", "", "", "Drum & Bass"),
    ("", "Unknown", "", ""),
])
def test_xml_genre_for_existing_tracks(tmp_path, raw, detected, source, expected):
    path = tmp_path / "fixture.wav"
    path.touch()
    track = Track(filePath=str(path), fileName=path.name, title="Fixture",
                  duration=240.0, bpm=138.0, genre=raw, detected_genre=detected,
                  genre_source=source)
    output = tmp_path / "playlist.xml"
    report = RekordboxXMLExporter().export([track], str(output))
    assert report.tracks_written == 1
    entries = ElementTree.parse(output).findall("./COLLECTION/TRACK")
    assert [item.get("Genre") for item in entries] == [expected]
    assert (track.genre, track.detected_genre, track.genre_source) == (raw, detected, source)
