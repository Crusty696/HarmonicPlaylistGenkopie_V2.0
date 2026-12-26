"""Ordnergrenze der Hörtest-Vorbereitung ohne Audioanalyse."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hpg_core import app_workers
from hpg_core.config import LIBRARY_EXTRA_LIST_NAME


@pytest.mark.parametrize("mode", ["hearing", "playlist", "library"])
def test_extra_list_scope(tmp_path, monkeypatch, mode):
    folder = tmp_path / "selected"
    nested = folder / "nested"
    nested.mkdir(parents=True)
    direct, child, extra = folder / "a.wav", nested / "b.mp3", tmp_path / "c.wav"
    for path in (direct, child, extra):
        path.touch()
    (folder / LIBRARY_EXTRA_LIST_NAME).write_text(
        f"{extra}\n{direct}\n{extra}\n", encoding="utf-8-sig")
    read_list = Mock(wraps=app_workers.listed_audio_files)
    monkeypatch.setattr(app_workers, "listed_audio_files", read_list)
    worker = app_workers.AnalysisWorker(str(folder))
    if mode == "hearing":
        worker.hearing_folder_only = True
    elif mode == "library":
        worker.prepare_only = True
        worker.hearing_folder_only = False
    requested = []

    def analyze(paths, **kwargs):
        requested.extend(paths)
        return [SimpleNamespace(filePath=path, analysis_mode="librosa_full_or_tail",
                                analysis_origin="cache") for path in paths]

    worker._create_analyzer = lambda: SimpleNamespace(analyze_files=analyze)
    worker._filter_tracks = lambda tracks: tracks
    worker.run()
    expected = [direct, child] if mode == "hearing" else [direct, child, extra]
    assert sorted(requested) == sorted(map(str, expected))
    assert worker.scan_count == worker.cache_hits == len(expected)
    if mode == "hearing":
        read_list.assert_not_called()
    else:
        read_list.assert_called_once_with(str(folder), worker.supported_formats)


def test_hearing_ignores_unreadable_list_even_without_local_tracks(tmp_path, monkeypatch):
    (tmp_path / LIBRARY_EXTRA_LIST_NAME).write_bytes(b"\xff\xfe")
    read_list = Mock(wraps=app_workers.listed_audio_files)
    monkeypatch.setattr(app_workers, "listed_audio_files", read_list)
    worker = app_workers.AnalysisWorker(str(tmp_path))
    worker.hearing_folder_only = True
    worker._create_analyzer = Mock()
    statuses = []
    worker.status_update.connect(statuses.append)
    worker.run()
    read_list.assert_not_called()
    worker._create_analyzer.assert_not_called()
    assert worker.scan_count == 0
    assert statuses[-1] == "Keine Audiodateien im ausgewählten Ordner gefunden."
