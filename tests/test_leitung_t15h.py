"""Nichtendliche Zusatzzeiten dürfen keine gültigen XML-Marken verdrängen."""
from xml.etree import ElementTree

import pytest

from tests.test_rekordbox_xml_exporter import _kand, _rec, make_exportable_track, make_exporter


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), "invalid"])
def test_nonfinite_candidate_keeps_warning_and_six_xml_cues(tmp_path, bad):
    tracks = []
    for name in ("a.mp3", "b.mp3"):
        path = tmp_path / name
        path.write_bytes(b"fixture")
        tracks.append(make_exportable_track(
            filePath=str(path), fileName=name, bpm=192., duration=300.,
            first_downbeat=2., mix_in_point=62., mix_out_point=202., outro_covered=True,
        ))
    candidates = [_kand(1, bad, 10., "bad_out", "B"), _kand(2, 10., bad, "A", "bad_in")]
    candidates.extend(_kand(i, time, time, "A", "B")
                      for i, time in enumerate((10., 20., 30., 40., 50., 60., 70.), 3))
    output = tmp_path / "set.xml"
    report = make_exporter().export(tracks, str(output), transitions=[_rec(202., 62., candidates)])
    assert report.status == "partial" and report.tracks_written == 2
    assert any("HPG K1 OUT bad_out" in message for message in report.errors)
    assert any("HPG K2 IN bad_in" in message for message in report.errors)
    exported = ElementTree.parse(output).findall("./COLLECTION/TRACK")
    assert len(exported) == 2
    for track, side, schema, plan in ((exported[0], "OUT", "A", 202.), (exported[1], "IN", "B", 62.)):
        marks = [(mark.get("Name"), float(mark.get("Start"))) for mark in track.findall("POSITION_MARK")]
        assert (f"MIX {side}", plan) in marks
        assert [mark for mark in marks if mark[0].startswith("HPG K")] == [
            (f"HPG K{i} {side} {schema}", 10. * i) for i in range(1, 7)
        ]
