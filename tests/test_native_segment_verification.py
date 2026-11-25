"""Long-track model windows keep independent phase and coverage checks."""
from types import SimpleNamespace

import pytest

from hpg_core.ai_models import native_beat_boundaries as boundaries
from hpg_core.ai_models import native_beat_pipeline_worker as worker
from hpg_core.ai_models.native_beat_selection import select_model, stable_full_window_start
from hpg_core.ai_models.native_phrase_worker import NativeContractError


def test_verification_ignores_only_identical_model7_chunk_seam_duplicates():
    selected = [[58. + index * .5, index % 4 + 1] for index in range(10)]
    reference = [list(row) for row in selected]
    reference.insert(5, list(reference[4]))  # model7 repeats the 60-second edge
    worker._verify_model8_window(selected, reference, 58., 63.)
    reference[5][1] = 4
    with pytest.raises(NativeContractError):
        worker._verify_model8_window(selected, reference, 58., 63.)


def test_stable_segment_window_excludes_conflicting_bar_phase_at_model7_seam():
    rows = [[index * .5, index % 4 + 1] for index in range(360)]
    rows.insert(121, [60., 4])
    start = stable_full_window_start(rows, 180 * 44100, require_bar_sequence=True)
    assert start is not None and start >= 61 * 44100


@pytest.mark.parametrize("mode, replacement_matches", [(2, True), (2, False), (3, True)])
def test_segmented_automatic_window_retry_keeps_model7_gates(
    monkeypatch, mode, replacement_matches,
):
    rate = 44100
    reader = SimpleNamespace(frames=180 * rate, path="fixture.mp3", owner=None, channels=2)
    calls = []
    monkeypatch.setattr(worker, "_window_ranges", lambda frames: [(0, 100 * rate), (80 * rate, 180 * rate)])
    monkeypatch.setattr(worker, "_hashes", lambda *args: {})

    class Processor:
        def __init__(self, image, window):
            self.window_start = 20 * rate if window.start_frame else 0

        def refine(self, grid, bpm, chunked):
            return grid, bpm

    monkeypatch.setattr(worker, "NativeGridProcessor", Processor)
    monkeypatch.setattr(worker, "stable_full_window_start", lambda rows, frames, **kwargs: 40 * rate)

    def correct(image, window, selection, start):
        calls.append((window.start_frame, selection["model_id"], start))
        rows = [[.1 + index * .5, index % 4 + 1] for index in range(200)]
        grid = [dict(pos=int(row[0] * rate), numBar=row[1], bpm=12000) for row in rows]
        if selection["chunked"]:
            return grid, 12000, rows, dict(start_s=0., end_s=100.)
        offset = start / rate
        selected = [list(row) for row in rows if offset <= row[0] <= offset + 60]
        if window.start_frame == 0 and (start == 0 or not replacement_matches):
            selected[0][1] = selected[0][1] % 4 + 1
        return grid, 12000, selected, dict(start_s=offset, end_s=offset + 60)

    monkeypatch.setattr(boundaries, "run", correct)
    selection = select_model(mode, False if mode == 2 else None)
    first = Processor(None, worker._ReaderWindow(reader, 0, 100 * rate))
    if mode == 2 and replacement_matches:
        result = worker._segmented_pipeline(None, reader, selection, first)
        assert result["model_coverage_segments"][0] == dict(start_s=40., end_s=100.)
        assert result["grid"][-1]["pos"] == int(179.6 * rate)
        assert result["verification"]["model_id"] == "model7"
        assert calls[:3] == [(0, "model8", 0), (0, "model7", 0), (0, "model8", 40 * rate)]
    else:
        with pytest.raises(NativeContractError, match="Model8/model7 window phase mismatch"):
            worker._segmented_pipeline(None, reader, selection, first)
        assert len(calls) == (3 if mode == 2 else 2)
