"""Vorschau darf in audiogeprüften Sets nur den angeforderten Plan ersetzen."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from PyQt6.QtWidgets import QWidget

from hpg_core import render_selection, render_selection_worker
from hpg_core.transition_renderer import TransitionLoudnessError
from tests.test_reparatur_auswahl import _reserve_set


@pytest.mark.parametrize("checked,published", [(True, False), (False, True), (False, False)])
def test_preview_respects_verification_of_current_and_published_set(
    qtbot, monkeypatch, tmp_path, checked, published
):
    from main import MainWindow

    base, wanted = _reserve_set(True)
    original = tuple(item.plan for item in base.recommendations)
    window = QWidget()
    qtbot.addWidget(window)
    panel = QWidget(window)
    window.library_panel = SimpleNamespace(verify_audio_box=Mock(isChecked=lambda: checked))
    window._published_settings = {"verify_audio": published}
    window._requires_audio_verification = lambda: MainWindow._requires_audio_verification(window)
    monkeypatch.chdir(tmp_path)
    for track in base.tracks:
        (tmp_path / track.filePath).write_bytes(b"fixture")

    # Beide Betriebsarten verwenden die gewichtete Vorschau. Nur B→C wird gerendert.
    attempted = []
    reserve = render_selection.render_with_reserve

    def render(spec, sources, **kwargs):
        attempted.append(spec["mix_out_sec"])
        if spec["mix_out_sec"] != wanted:
            raise TransitionLoudnessError("Pegel")
        return b"RAM", {}

    def preview(*args, **kwargs):
        return reserve(*args, **kwargs, render=render)

    monkeypatch.setattr(render_selection, "render_with_reserve", preview)
    monkeypatch.setattr("soundfile.read", lambda *a, **kw: (np.ones((512, 2)), 8000))
    # Kindaufruf samt echten Übergabeparametern, ohne Betriebssystemprozess.
    ctx, receiver, sender, process = Mock(), Mock(), Mock(), Mock()
    ctx.Pipe.return_value = receiver, sender
    ctx.Process.return_value = process
    process.is_alive.return_value = False
    process.exitcode = 0

    def start():
        job = ctx.Process.call_args.kwargs
        job["target"](*job["args"])
        receiver.recv.return_value = sender.send.call_args.args[0]

    process.start.side_effect = start
    monkeypatch.setattr(render_selection_worker.multiprocessing, "get_context", lambda _: ctx)
    worker = render_selection_worker.RenderSelectionWorker(base, 1, panel, weighted_preview=True)
    errors = []
    worker.clip_error.connect(lambda i, message: errors.append((i, message)))
    worker.run()
    assert tuple(item.plan for item in base.recommendations) == original
    assert attempted
    if checked or published:
        assert worker.selection is None
        assert wanted not in attempted
        assert len(errors) == 1 and errors[0][0] == 1 and "Pegel" in errors[0][1]
    else:
        assert not errors
        assert worker.selection.playlist.recommendations[0].plan != original[0]
        assert worker.selection.playlist.recommendations[1].plan.mix_out_a == wanted


def test_verified_reserve_can_replace_requested_plan_without_moving_neighbors():
    base, _ = _reserve_set(True)
    original = tuple(item.plan for item in base.recommendations)
    render = Mock(side_effect=[TransitionLoudnessError("Pegel"), b"RAM"])
    selected = render_selection.render_with_reserve(
        base, 1, [], lambda: None, render=render, preserve_neighbors=True
    )
    plans = tuple(item.plan for item in selected.playlist.recommendations)
    assert plans[1] != original[1]
    assert plans[::2] == original[::2]
    assert selected.audio == b"RAM"


@pytest.mark.parametrize("missing", [True, False])
def test_rebuilt_chain_cannot_restore_stale_neighbor_from_boundary(missing):
    # Ein geladenes Set kann abweichende Empfehlungen und Boundary-Kopien enthalten.
    base, _ = _reserve_set(True)
    first = base.recommendations[0]
    visible = None if missing else replace(first.plan, mix_in_b=first.plan.mix_in_b + 1)
    base = replace(base, recommendations=(replace(first, plan=visible), *base.recommendations[1:]))

    def render(spec, sources):
        if spec["crossfade_sec"] == base.recommendations[1].plan.overlap:
            raise TransitionLoudnessError("Pegel")
        return b"RAM"

    with pytest.raises(TransitionLoudnessError, match="Pegel"):
        render_selection.render_with_reserve(
            base, 1, [], lambda: None, render=render, preserve_neighbors=True
        )
