"""
Tests fuer GUI-Anzeigeformate.
Prueft die Produktionsformatierer und die Zellen der Playlist-Tabelle.
"""
import pytest

import main
from hpg_core.ui.playlist_columns import PlaylistColumn
from hpg_core.ui.transition_display import (
  format_mix_point_display,
  format_seconds_centiseconds,
)
from tests.fixtures.track_factories import make_track


def _spaltentexte(qtbot, tracks, spalte):
  """Fuellt die echte Playlist-Tabelle und liest eine Spalte aus."""
  panel = main.PlaylistPanel()
  qtbot.addWidget(panel)
  panel.set_playlist_data(tracks, {}, transition_recommendations=[])
  return [panel.table.item(zeile, spalte).text() for zeile in range(len(tracks))]


class TestTimeFormatting:
  """Zeitformat MM:SS.ss."""

  @pytest.mark.parametrize("seconds,expected", [
    (0, "00:00.00"),
    (30, "00:30.00"),
    (60, "01:00.00"),
    (93, "01:33.00"),
    (270, "04:30.00"),
    (367.25, "06:07.25"),
    (3600, "60:00.00"),
    (-5, "-00:05.00"),
  ])
  def test_seconds(self, seconds, expected):
    assert format_seconds_centiseconds(seconds) == expected

  @pytest.mark.parametrize("seconds", [float("nan"), float("inf"), float("-inf")])
  def test_non_finite_seconds_are_rejected(self, seconds):
    with pytest.raises(ValueError, match="endlich"):
      format_seconds_centiseconds(seconds)


class TestMixPointFormatting:
  """Mix-Point Anzeigeformat."""

  @pytest.mark.parametrize("seconds,bars,expected", [
    (93.0, 50, "01:33.00 (50 bars)"),
    (270.0, 144, "04:30.00 (144 bars)"),
    (0.0, 0, "00:00.00 (0 bars)"),
    (-1.0, 0, "--:-- (- bars)"),
  ])
  def test_mix_point(self, seconds, bars, expected):
    assert format_mix_point_display(seconds, bars) == expected

  def test_table_items_derive_bars_from_time_and_bpm(self, qtbot):
    """Taktzahl folgt Zeit und BPM, nicht den gespeicherten Taktwerten."""
    track = make_track(
      bpm=128.0, mix_in_point=93.0, mix_out_point=270.0,
      mix_in_bars=1, mix_out_bars=2,
    )
    mix_in, mix_out = main._mixpunkt_items(0, track, [])
    assert mix_in.text() == "01:33.00 (50 bars)"
    assert mix_out.text().startswith("04:30.00 (144 bars)")


class TestPlaylistTableFormatting:
  """BPM und Dauer in der Playlist-Tabelle."""

  def test_bpm_column_has_one_decimal(self, qtbot):
    werte = {128.0: "128.0", 128.5: "128.5", 174.0: "174.0",
             127.96: "128.0", 128.44: "128.4", 0.0: "0.0"}
    tracks = [make_track(filePath=f"/test/{bpm}.mp3", bpm=bpm) for bpm in werte]
    assert _spaltentexte(qtbot, tracks, PlaylistColumn.BPM) == list(werte.values())

  def test_duration_column_truncates_to_whole_seconds(self, qtbot):
    werte = {300.0: "5:00", 367.0: "6:07", 210.0: "3:30",
             59.9: "0:59", 3600.0: "60:00"}
    tracks = [make_track(filePath=f"/test/{dauer}.mp3", duration=dauer) for dauer in werte]
    assert _spaltentexte(qtbot, tracks, PlaylistColumn.DURATION) == list(werte.values())
