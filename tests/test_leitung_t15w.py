"""Rekordbox-Zuordnung am gleichen Pfad, ohne echte Datenbank oder Audio."""
import os
from types import SimpleNamespace

import pytest

from hpg_core import rekordbox_importer as rb


@pytest.mark.parametrize("changed", [False, True], ids=["erstkontakt", "dateitausch"])
@pytest.mark.parametrize("field,old,new", [
    ("TIT2", "Sun", "Sunday"),
    ("TIT2", "Sunday", "Sun"),
    ("TIT2", "Love", "Love Story"),
    ("TIT2", "One Two", "Two One"),
    ("TIT2", "One Two", "One More Two"),
    ("TIT2", "One", "One One"),
    ("TIT2", "Sunday", "!!!"),
    ("TPE1", "Art", "Arthur"),
    ("TPE1", "Radio", "Radio Band"),
])
def test_exact_path_rejects_foreign_tags(tmp_path, monkeypatch, changed, field, old, new):
    path = tmp_path / "fixture.wav"
    tags = {"TIT2": "Track", "TPE1": "Artist", field: old}
    record = rb.RekordboxTrackData(
        title=tags["TIT2"], artist=tags["TPE1"], duration=300, file_size=100, bpm=128,
    )
    importer = rb.RekordboxImporter.__new__(rb.RekordboxImporter)
    importer.db = object()
    importer.track_cache = {os.path.normcase(str(path)): record}
    importer._ambiguous_paths = set()
    monkeypatch.setattr(rb.mutagen, "File", lambda *a, **kw: SimpleNamespace(
        info=SimpleNamespace(length=300), tags=tags))
    if changed:
        path.write_bytes(b"a" * 100)
        assert importer.get_track_data(str(path)) is record
    tags[field] = new
    path.write_bytes(b"b" * (120 if changed else 100_000))
    assert importer.get_track_data(str(path)) is None


@pytest.mark.parametrize("title,artist", [
    ("Öld_Song (Original Mix)", "OldArtist"),
    ("Cm - 136.00 - Old Artist - Old Song", "Old Artist feat. Guest"),
    ("Old Artist - Old Song", "OLD_ARTIST"),
])
def test_supported_name_formats(title, artist):
    record = rb.RekordboxTrackData(title="Old Song", artist="Old Artist")
    assert rb.RekordboxImporter._identity_verdict(record, {"title": title, "artist": artist}) is True


@pytest.mark.parametrize("title,tag,expected", [
    ("Old Song - Part II", "Cm - 136.00 - Old Artist - Old Song - Part II", True),
    ("Old Song (Original Mix)", "Old Artist - Old Song (Original Mix)", True),
    ("Old Song", "Cm - 136.00 - Other Artist - Old Song", False),
    ("Old Song", "Cm - 136.00 - Old Artist - Old Song Two", False),
    ("Sun", "Sunday (Original Mix)", False),
])
def test_filename_prefix_preserves_the_whole_title(title, tag, expected):
    record = rb.RekordboxTrackData(title=title, artist="Old Artist")
    evidence = {"title": tag, "artist": "Old Artist"}
    assert rb.RekordboxImporter._identity_verdict(record, evidence) is expected


@pytest.mark.parametrize("title,tag,expected", [
    ("Old Song feat. Guest", "Old Song feat. Guest (Original Mix)", True),
    ("Sun", "Sun feat. Guest (Club Remix)", False),
    ("Sun", "Sun (feat. Guest) [Club Remix]", False),
    ("Sun", "Sun (feat. Guest) (Club Remix)", False),
    ("Sun", "Sun feat. Guest - Radio Edit", False),
    ("Sun", "Sun (feat. Guest)", True),
    ("Sun", "Sun feat. Guest (Original Mix)", True),
])
def test_feature_credit_preserves_mix_identity(title, tag, expected):
    record = rb.RekordboxTrackData(title=title, artist="Artist")
    evidence = {"title": tag, "artist": "Artist"}
    assert rb.RekordboxImporter._identity_verdict(record, evidence) is expected
