"""Status nach Ctrl+R mit getrennter Titel- und Übergangshistorie."""
from unittest.mock import Mock

import pytest

from hpg_core import playlist_selection as history
from tests.test_leitung10_t15m import series  # noqa: F401
from tests.test_transition_repair import make_set


@pytest.mark.parametrize("retry_fails", [False, True])
def test_ctrl_r_reports_current_rotation_and_unresolved_songs(series, monkeypatch, retry_fails):
    window, publish, pending = series
    publish(15)
    pending.pop()()
    publish(30)
    pending.pop()()
    songs = window._last_songs_file()
    rotation = window._transition_history_file()
    previous_songs = history.load_last_songs(songs)
    assert len(previous_songs) == 30
    previous_rotation = history.load_transition_rotation(rotation)
    with monkeypatch.context() as patch:
        patch.setattr(history, "record_last_songs", Mock(side_effect=TimeoutError("Titel-100")))
        patch.setattr(history, "record_generated_transitions", Mock(side_effect=TimeoutError("Rotation-100")))
        publish(100)
    status = window.status_bar.status_label.text()
    assert "Drei Sets gespeichert" in status and "Titel-100" in status and "Rotation-100" in status
    assert history.load_transition_rotation(rotation) == previous_rotation

    action, = [a for a in window.menuBar().actions() if a.shortcut().toString() == "Ctrl+R"]
    statuses = []
    for attempt in (1, 2):
        action.trigger()
        worker = window.playlist_worker
        assert worker.keep_all and not worker.selection_length
        result = make_set(*reversed(window.playlist))
        assert result.path_stats.planned == 99
        before, order = history.load_transition_rotation(rotation)
        with monkeypatch.context() as patch:
            if retry_fails:
                patch.setattr(history, "record_generated_transitions",
                              Mock(side_effect=TimeoutError(f"Neu-{attempt}")))
            worker.generation_done.emit(result)
            worker.finished.emit()
        assert window.current_generation_result is result and window.playlist_worker is None
        assert history.load_last_songs(songs) == previous_songs
        after, new_order = history.load_transition_rotation(rotation)
        status = window.status_bar.status_label.text()
        assert status.count("Titel-100") == 1
        if retry_fails:
            assert (after, new_order) == (before, order)
            assert status.count(f"Neu-{attempt}") == 1
        else:
            assert sum(after.values()) == sum(before.values()) + 99
            assert new_order != order
            assert [identity for _, identity in new_order] == [track.track_id for track in result.tracks]
        statuses.append(status)
    if not retry_fails:
        assert [s.count("Rotation-100") for s in statuses] == [0, 0]
