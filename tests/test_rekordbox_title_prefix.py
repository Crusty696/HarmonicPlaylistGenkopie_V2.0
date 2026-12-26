"""Tonart und BPM im Titel ohne separates Artist-Feld."""
import pytest

from hpg_core.rekordbox_importer import RekordboxImporter, RekordboxTrackData


@pytest.mark.parametrize("tag,expected", [
    ("Fm - 136.00 - Twice - Deep Feelings (homemaster)", None),
    ("Fm - 136.00 - Twice - Other Song (homemaster)", False),
    ("Fm - 136.00 - Twice - Deep Feelings (Club Remix)", False),
    ("136.00 - Twice - Deep Feelings (homemaster)", False),
    ("Fm - 136.00 - Deep Feelings (homemaster)", False),
])
def test_title_prefix_without_artist(tag, expected):
    record = RekordboxTrackData(title="Twice - Deep Feelings (homemaster)")
    # Ohne Artist und ISRC bleibt der passende Titel offen, ein Konflikt sperrt.
    assert RekordboxImporter._identity_verdict(record, {"title": tag}) is expected


def test_key_and_bpm_are_not_stripped_from_artist():
    record = RekordboxTrackData(title="Deep Feelings", artist="Twice")
    tags = {"title": "Deep Feelings", "artist": "Fm - 136.00 - Twice"}
    assert RekordboxImporter._identity_verdict(record, tags) is False
