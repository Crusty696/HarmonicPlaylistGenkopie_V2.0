from types import SimpleNamespace
import pytest
from hpg_core.models import Track
from hpg_core.exporters.m3u8_exporter import M3U8Exporter
from hpg_core import saved_set

def test_export_missing_source_is_partial(tmp_path):
    good = tmp_path / "good.mp3"
    good.write_bytes(b"fixture")
    missing = tmp_path / "missing.mp3"
    output = tmp_path / "playlist.m3u8"
    tracks = [Track(str(good), good.name), Track(str(missing), missing.name)]
    report = M3U8Exporter().export(tracks, str(output))
    assert report.status == "partial"
    assert report.tracks_written == 1
    assert str(missing).replace("\\", "/") not in output.read_text(encoding="utf8")
    assert any("missing.mp3" in error for error in report.errors)

def test_export_all_missing_preserves_existing_destination(tmp_path):
    missing = tmp_path / "missing.mp3"
    output = tmp_path / "playlist.m3u8"
    output.write_text("existing", encoding="utf8")
    with pytest.raises(IOError):
        M3U8Exporter().export([Track(str(missing), missing.name)], str(output))
    assert output.read_text(encoding="utf8") == "existing"

def test_saved_set_source_availability_reports_missing_and_directories(tmp_path):
    good = tmp_path / "good.mp3"
    good.write_bytes(b"fixture")
    missing = tmp_path / "missing.mp3"
    directory = tmp_path / "not-a-file"
    directory.mkdir()
    result = SimpleNamespace(tracks=[Track(str(good), good.name),
                                     Track(str(missing), missing.name),
                                     Track(str(directory), directory.name)])
    assert saved_set.missing_source_paths(result) == (str(missing), str(directory))
