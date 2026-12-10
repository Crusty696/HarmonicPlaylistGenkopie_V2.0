"""Fortschritt der Analyse: Nachkommastellen statt ganzer Prozent."""
from types import SimpleNamespace

import main
from hpg_core.run_state import RunState


def test_analysis_progress_signal_keeps_fractions(qtbot):
    worker = main.AnalysisWorker("C:/nichts")
    seen = []
    worker.progress.connect(seen.append)

    worker.progress.emit(12.34)

    assert seen == [12.34]


def test_audio_progress_moves_in_hundredths_of_a_percent():
    shown = []
    window = SimpleNamespace(
        run_state=RunState.AUDIO,
        status_bar=SimpleNamespace(set_progress=lambda value: None),
        library_panel=SimpleNamespace(
            progress_widget=SimpleNamespace(set_progress=shown.append)
        ),
    )

    main.MainWindow._on_audio_progress(window, 12.5)
    main.MainWindow._on_audio_progress(window, 12.51)

    assert shown == [10.0, 12.51 * 0.8]
    assert round(shown[1] - shown[0], 4) == 0.008


def test_analysis_worker_run_emits_fractional_percent(tmp_path):
    """Der Worker meldet 1 von 3 Titeln als 33,33 %, nicht als 33 %."""
    from unittest.mock import Mock

    sources = [tmp_path / f"{name}.wav" for name in "abc"]
    for source in sources:
        source.write_bytes(b"synthetic fixture; analyzer is replaced")
    tracks = [SimpleNamespace(filePath=str(source), analysis_mode="librosa_full_or_tail")
              for source in sources]

    class FakeAnalyzer:
        def analyze_files(self, _paths, progress_callback=None, **_kwargs):
            progress_callback(1, 3, "erster Titel")
            progress_callback(3, 3, "letzter Titel")
            return tracks

    worker = main.AnalysisWorker(str(tmp_path))
    worker._create_analyzer = lambda: FakeAnalyzer()
    worker._report_rekordbox_coverage = Mock()
    seen = []
    worker.progress.connect(seen.append)

    worker.run()

    assert abs(seen[0] - 100.0 / 3) < 1e-9
    assert seen[-1] == 100.0
