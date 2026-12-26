"""Die Übergangsübersicht darf gesperrte Paare nicht als Nullwertung zeigen."""
from types import SimpleNamespace
from unittest.mock import Mock

import main
from tests.test_main_workers import _window, _rec_mit_kandidaten


class Counted(list):
    passes = 0

    def __iter__(self):
        self.passes += 1
        return super().__iter__()


def details(qtbot, monkeypatch, size):
    window = _window(qtbot, monkeypatch)
    rec = _rec_mit_kandidaten(index=0)
    window.playlist = [rec.from_track, rec.to_track] * (size // 2)
    recs = Counted([SimpleNamespace(index="1", plan=None), rec,
                    _rec_mit_kandidaten(index=1), _rec_mit_kandidaten(index=2)])
    window.playlist_panel.transition_recommendations = recs
    dialog = Mock()
    monkeypatch.setattr(main, "QMessageBox", Mock(return_value=dialog))
    window.preview_transitions()
    return recs.passes, dialog.setDetailedText.call_args.args[0]


def test_one_index_for_all_boundaries(qtbot, monkeypatch):
    passes, report = details(qtbot, monkeypatch, 1000)
    assert passes == 1
    assert report.count("Kandidatenrang") == 2
    assert report.count("NICHT GEPLANT") == 997


def test_unplanned_is_not_rated_zero(qtbot, monkeypatch):
    _, report = details(qtbot, monkeypatch, 4)
    assert "Bewertung: 71%" in report
    assert "NICHT GEPLANT" in report
    assert "Bewertung: 0%" not in report
