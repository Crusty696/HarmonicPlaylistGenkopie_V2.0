"""Titelabgleich ohne ISRC, mit synthetischen Tags in beiden Richtungen."""
import pytest

from hpg_core.rekordbox_importer import RekordboxImporter, RekordboxTrackData


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("left,right,expected", [
    ("Sun", "Sun feat. Guest—Club Remix", False),
    ("Sun", "Sun feat. Guest -Radio Edit", False),
    ("Sun", "Sun ft. Guest– Radio Edit", False),
    ("Sun", "Sun featuring Guest-Remix", False),
    ("Sun", "Sun feat. Anne-Marie Club Remix", False),
    ("Sun (Original Mix)", "Sun feat. Guest—Club Remix (Original Mix)", False),
    ("Sun", "Sun feat. Anne-Marie", True),
    ("Sun (Original Mix)", "Sun feat. Anne-Marie (Original Mix)", True),
    ("Sun [Original Mix]", "Artist - Sun (feat. Guest) (Original Mix)", True),
    ("Sun Original Mix", "Artist - Sun (Original Mix)", True),
    ("Sun feat. Guest", "Sun feat. Guest (Original Mix)", True),
    ("Sun feat. Anne-Marie (Original Mix)", "Sun feat. Other (Original Mix)", False),
    ("Sun (Original Mix)", "Sunday feat. Guest (Original Mix)", False),
    ("Sun (Original Mix)", "Sun Rise feat. Guest (Original Mix)", False),
])
def test_guest_and_version(left, right, expected, reverse):
    if reverse:
        left, right = right, left
    record = RekordboxTrackData(title=left, artist="Artist")
    tags = {"title": right, "artist": "Artist"}
    assert RekordboxImporter._identity_verdict(record, tags) is expected
