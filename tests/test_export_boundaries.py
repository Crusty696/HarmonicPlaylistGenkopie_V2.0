"""Export mit Textplatzhaltern und einem XML-Testdouble."""

from pathlib import Path

import pytest

from hpg_core.exporters.m3u8_exporter import M3U8Exporter
from hpg_core.models import Track
from tests.test_rekordbox_xml_exporter import (
    FakeRekordboxXml, _MarkRb, _kand, _rec, make_export, make_exportable_track, make_exporter,
)


@pytest.mark.parametrize("name", ["#Intro.mp3", "#Set/song.mp3", "normal.mp3"])
def test_relative_path_is_not_a_comment(tmp_path, name):
    output = tmp_path / "set.m3u8"
    source = tmp_path / name
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"fixture")
    track = Track(str(source), name)
    report = M3U8Exporter(relative_paths=True).export([track], str(output))
    paths = [line for line in output.read_text(encoding="utf-8").splitlines()
             if line and not line.startswith("#")]
    assert report.tracks_written == len(paths) == 1
    assert tmp_path / paths[0] == tmp_path / name


@pytest.mark.parametrize("export", [M3U8Exporter().export, make_export])
@pytest.mark.parametrize("alias", [False, True])
def test_export_preserves_source(tmp_path, export, alias):
    source = tmp_path / "source.mp3"
    source.write_text("sentinel", encoding="utf-8")
    output = source
    if alias:
        (tmp_path / "sub").mkdir()
        output = tmp_path / "sub" / ".." / source.name
    with pytest.raises(ValueError, match="Quelldatei"):
        export([Track(str(source), source.name)], str(output))
    assert source.read_text(encoding="utf-8") == "sentinel"


@pytest.mark.parametrize("export", [M3U8Exporter().export, make_export])
def test_directory_alias_cannot_replace_source(tmp_path, export):
    import os

    folder = tmp_path / "original"
    folder.mkdir()
    alias = tmp_path / "alias"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(folder), str(alias))
    else:
        alias.symlink_to(folder, target_is_directory=True)
    source = folder / "source.mp3"
    source.write_text("sentinel", encoding="utf-8")
    with pytest.raises(ValueError, match="Quelldatei"):
        export([Track(str(source), source.name)], str(alias / source.name))
    assert source.read_text(encoding="utf-8") == "sentinel"


@pytest.mark.parametrize("bad", [301.0, float("nan"), float("inf"), -1, "invalid"])
def test_invalid_optional_cues_leave_plan_intact(bad):
    track = make_exportable_track(bpm=192., duration=300., first_downbeat=2.,
                                  mix_in_point=62., mix_out_point=202., outro_covered=True)
    track.sections = [{"label": "drop", "start_time": bad}]
    rb = _MarkRb()
    count, errors = make_exporter()._add_cue_points(
        None, rb, track, extra=[("bad", bad), ("valid", 164.6)]
    )
    assert count == len(rb.marks) == 5
    assert ("valid", 164.6, -1) in rb.marks
    assert len(errors) == 2


def test_export_reports_invalid_candidate_and_keeps_plan(tmp_path, monkeypatch):
    from hpg_core.exporters import rekordbox_xml_exporter as xml

    backend = FakeRekordboxXml()
    monkeypatch.setattr(xml, "RekordboxXml", lambda: backend, raising=False)
    tracks = [make_exportable_track(
        filePath=str(tmp_path / name), bpm=192., duration=300., first_downbeat=2.,
        mix_in_point=62., mix_out_point=202., outro_covered=True,
    ) for name in ("a.mp3", "b.mp3")]
    for track in tracks:
        Path(track.filePath).write_bytes(b"fixture")
    transition = _rec(202., 62., [_kand(1, "invalid", 64., "A", "B")])
    report = make_exporter().export(tracks, str(tmp_path / "out.xml"), transitions=[transition])
    assert report.status == "partial" and report.tracks_written == 2
    assert any("HPG K1 OUT" in message for message in report.errors)
    assert any(cue["name"] == "MIX OUT" and cue["time"] == 202. for cue in backend.cues)
    assert any(cue["name"] == "HPG K1 IN B" for cue in backend.cues)
