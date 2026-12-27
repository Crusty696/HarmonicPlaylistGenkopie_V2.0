"""Live progress must follow real strategy choices and remain provisional."""
from types import SimpleNamespace

import pytest

from hpg_core import playlist
from hpg_core.models import Track
from hpg_core.playlist_results import OrderProgress


def tracks(count):
    return [Track(filePath=f"C:/live-{i}.wav", fileName=f"live-{i}.wav",
                  title=f"Track {i}", artist="Fixture", duration=300.,
                  bpm=126. + i * .1, energy=25. + i * 4,
                  keyNote="A", keyMode="Minor", camelotCode="8A", genre="Techno")
            for i in range(count)]


@pytest.mark.parametrize('mode', tuple(playlist.STRATEGIES))
@pytest.mark.parametrize('count', [0, 1, 3, 14])
def test_each_strategy_reports_actual_order_without_changing_result(mode, count):
    source = tracks(count)
    events = []
    visible = []

    def show(size, track):
        if track is None:
            del visible[size:]
        else:
            assert size == len(visible) + 1
            visible.append(track)
        events.append((size, track))

    progress = OrderProgress(show)
    live = playlist.generate_playlist_result(
        source, mode, candidate_choice_snapshot={}, order_progress=progress.update)
    baseline = playlist.generate_playlist_result(source, mode, candidate_choice_snapshot={})
    assert [id(t) for t in visible] == [id(t) for t in live.tracks]
    assert [id(t) for t in live.tracks] == [id(t) for t in baseline.tracks]
    assert live.quality_dict() == baseline.quality_dict()
    if count:
        assert any(size == 1 for size, _ in events)
        assert events[-1][0] == count


def test_progress_rewinds_changed_prefix_and_handles_duplicate_occurrences():
    a, b, c = tracks(3)
    events = []
    progress = OrderProgress(lambda *event: events.append(event))
    progress.update([a, b, a])
    progress.update([a, c])
    progress.update([])
    assert events == [(1, a), (2, b), (3, a), (1, None), (2, c), (0, None)]


def test_progress_cancellation_stops_before_next_track():
    source = tracks(3)
    events = []
    progress = OrderProgress(lambda *event: events.append(event), lambda: len(events) == 1)
    with pytest.raises(InterruptedError):
        progress.update(source)
    assert events == [(1, source[0])]


@pytest.mark.parametrize('mode', tuple(playlist.STRATEGIES))
@pytest.mark.parametrize('verify_audio', [False, True])
@pytest.mark.parametrize('length', [0, 2])
def test_worker_routes_live_order_and_audio_check_for_each_strategy(
        monkeypatch, mode, verify_audio, length):
    from hpg_core.app_workers import PlaylistGenerationWorker
    from hpg_core import playlist_selection, verified_playlist
    from hpg_core import pair_candidates
    monkeypatch.setattr('pathlib.Path.is_file', lambda path: True)
    monkeypatch.setattr(pair_candidates, '_phrase_points_usable', lambda track: True)
    seen = {}

    def select(source, count, history, **kwargs):
        pytest.fail("Die Suche muss den vollständigen Bestand erhalten")

    def generate(source, **kwargs):
        seen['strategy'] = kwargs['mode']
        if mode == 'Cool-Down':  # wird nie schneller
            source = source[::-1]
        kwargs['order_progress'](source[:1])
        kwargs['order_progress'](source)
        return SimpleNamespace(tracks=tuple(source), mode=kwargs['mode'],
                               recommendations=[SimpleNamespace(plan=True, compatibility_score=100)
                                                for _ in source[1:]])

    def verify(source, count, *args, **kwargs):
        seen['verified'] = kwargs
        seen['strategy'] = kwargs['mode']
        assert kwargs['mode'] == mode
        assert len(source) == len(kwargs['preferred']) == 3
        assert count == (length or 3)
        chosen = kwargs['preferred'][:count]
        # Same callback as the search uses, including an actual backtrack.
        emit = args[-1]
        emit(1, kwargs['preferred'][0])
        emit(0, None)
        for i, track in enumerate(chosen, 1):
            emit(i, track)
        return SimpleNamespace(tracks=chosen, mode=mode)

    monkeypatch.setattr(playlist_selection, 'select_tracks', select)
    monkeypatch.setattr(playlist, 'generate_playlist_result', generate)
    monkeypatch.setattr(verified_playlist, 'generate_verified_set', verify)
    worker = PlaylistGenerationWorker(tracks(3), mode=mode, bpm_tolerance=2.,
        advanced_params={}, scoring_context={}, candidate_choice_snapshot={},
        verify_audio=verify_audio, selection_length=length)
    events, results, errors = [], [], []
    worker.selection_progress.connect(lambda *event: events.append(event))
    worker.generation_done.connect(results.append)
    worker.generation_failed.connect(errors.append)
    worker.run()
    assert not errors
    assert len(results) == 1 and results[0].mode == mode
    assert seen['strategy'] == mode
    assert events[0][0] == 1
    assert events[-1][0] == (length or 3)
    # Auch „Alle“ braucht hier die Suche. Alle drei Titel haben dieselbe Tonart.
    assert seen['verified']['render_audio'] is verify_audio
    assert (0, None) in events


@pytest.mark.parametrize('mode', tuple(playlist.STRATEGIES))
@pytest.mark.parametrize('length', [0, 3])
@pytest.mark.parametrize('verify_audio', [False, True])
def test_gui_live_table_for_all_strategies_and_lengths(
        qtbot, monkeypatch, mode, length, verify_audio):
    import main
    from PyQt6.QtCore import QObject, pyqtSignal
    from tests.test_main_workers import _window

    class Worker(QObject):
        selection_progress = pyqtSignal(int, object)
        generation_done = pyqtSignal(object)
        generation_failed = pyqtSignal(str)
        finished = pyqtSignal()

        def __init__(self, selected, **kwargs):
            super().__init__(kwargs['parent'])
            self.kwargs = kwargs

        def start(self):
            pass

        def isRunning(self):
            return False

    monkeypatch.setattr(main, 'PlaylistGenerationWorker', Worker)
    window = _window(qtbot, monkeypatch)
    source = tracks(3)
    window.analyzed_raw_tracks = source
    window._run_settings = dict(strategy=mode, bpm_tolerance=2., advanced_params={},
        playlist_length=length, verify_audio=verify_audio, candidate_choice_snapshot={})
    window.on_ai_worker_finished(ai_completed=False, finalize=True)
    worker = window.playlist_worker
    panel = window.playlist_panel
    assert worker.kwargs['mode'] == mode
    assert worker.kwargs['verify_audio'] is verify_audio
    assert window.content_stack.currentWidget() is panel
    assert panel._table_stack.currentWidget() is panel.live_table

    worker.selection_progress.emit(1, source[0])
    assert panel.live_table.rowCount() == 1
    assert panel.live_table.item(0, 1).text() == source[0].title
    worker.selection_progress.emit(2, source[1])
    worker.selection_progress.emit(1, None)
    assert panel.live_table.rowCount() == 1
    worker.selection_progress.emit(2, source[2])
    assert panel.live_table.item(1, 1).text() == source[2].title

    window.playlist_worker = None
    worker.selection_progress.emit(3, source[1])
    assert panel.live_table.rowCount() == 2
    window.playlist_worker = worker
    window._finish_run(main.RunState.CANCELLED, 'Cancelled fixture')
    worker.selection_progress.emit(3, source[1])
    assert panel.live_table.rowCount() == 2
    assert panel._table_stack.currentWidget() is panel.empty_playlist_label


@pytest.mark.parametrize('mode', tuple(playlist.STRATEGIES))
def test_three_set_mode_keeps_selected_strategy(qtbot, monkeypatch, mode):
    import main
    from unittest.mock import Mock
    from tests.test_main_workers import _window

    window = _window(qtbot, monkeypatch)
    settings = dict(folder='C:/', strategy=mode, bpm_tolerance=2., advanced_params={},
                    playlist_length=10, verify_audio=False)
    monkeypatch.setattr(window.library_panel, 'get_current_settings', lambda: settings)
    window.library_panel.three_sets_box.setChecked(True)
    worker = main.AnalysisWorker('C:/')
    monkeypatch.setattr(worker, 'start', Mock())
    monkeypatch.setattr(main, 'AnalysisWorker', lambda **kwargs: worker)
    assert window.start_analysis()
    assert window._run_settings['strategy'] == mode
    assert window._run_settings['playlist_length'] == 15
    assert window._run_settings['verify_audio'] is True
    assert window._run_settings['scoring_context'] == main.resolve_run_scoring_context(mode, {})


def test_resort_loaded_playlist_skips_audio_worker_and_snapshots_selected_strategy(qtbot, monkeypatch):
    import main
    from unittest.mock import Mock
    from tests.test_main_workers import _window

    window = _window(qtbot, monkeypatch)
    assert window.regenerate_loaded_playlist() is False
    source = tracks(3)
    window.analyzed_raw_tracks = source
    window.playlist = source
    settings = dict(folder='C:/', strategy='Peak-Time', bpm_tolerance=2.,
                    advanced_params={}, playlist_length=10, verify_audio=False)
    monkeypatch.setattr(window.library_panel, 'get_current_settings', lambda: settings)
    monkeypatch.setattr(main, 'AnalysisWorker', Mock(side_effect=AssertionError('unwanted analysis')))
    worker = main.PlaylistGenerationWorker(source, mode='Peak-Time', bpm_tolerance=2.,
        advanced_params={}, scoring_context={}, candidate_choice_snapshot={}, parent=window)
    monkeypatch.setattr(worker, 'start', Mock())
    monkeypatch.setattr(main, 'PlaylistGenerationWorker', lambda *args, **kwargs: worker)
    assert window.regenerate_loaded_playlist()
    assert window._run_settings['strategy'] == 'Peak-Time'
    assert window._run_settings['preserve_playlist_membership']
    assert window._run_settings is not settings
    assert window.analyzed_raw_tracks is source
    assert window.regenerate_loaded_playlist() is False
    window._finish_run(main.RunState.CANCELLED, 'Fixture finished')


def test_live_progress_bar_never_moves_backwards(qtbot, monkeypatch):
    """Ein ersetzter Vorschau-Praefix meldet kleinere Zaehler; der Balken faellt nicht zurueck."""
    import main
    from PyQt6.QtCore import QObject, pyqtSignal
    from tests.test_main_workers import _window

    class Worker(QObject):
        selection_progress = pyqtSignal(int, object)
        generation_done = pyqtSignal(object)
        generation_failed = pyqtSignal(str)
        finished = pyqtSignal()

        def __init__(self, selected, **kwargs):
            super().__init__(kwargs['parent'])

        def start(self):
            pass

        def isRunning(self):
            return False

    monkeypatch.setattr(main, 'PlaylistGenerationWorker', Worker)
    window = _window(qtbot, monkeypatch)
    source = tracks(3)
    window.analyzed_raw_tracks = source
    window._run_settings = dict(strategy=next(iter(playlist.STRATEGIES)), bpm_tolerance=2.,
        advanced_params={}, playlist_length=3, verify_audio=False, candidate_choice_snapshot={})
    shown = []
    widget = window.library_panel.progress_widget
    original = widget.set_progress
    monkeypatch.setattr(widget, 'set_progress', lambda value: (shown.append(value), original(value)))

    window.on_ai_worker_finished(ai_completed=False, finalize=True)
    worker = window.playlist_worker
    worker.selection_progress.emit(1, source[0])
    worker.selection_progress.emit(2, source[1])
    worker.selection_progress.emit(1, None)
    worker.selection_progress.emit(2, source[2])
    worker.selection_progress.emit(3, source[2])

    assert shown[0] == 80
    assert all(b >= a for a, b in zip(shown, shown[1:])), shown
    assert shown[-1] == 99
