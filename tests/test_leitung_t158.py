"""Rollback des gemeinsamen Bibliothekswidgets beim Austausch der Ergebnisansicht."""

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent

from tests.test_main_workers import _window


@pytest.mark.parametrize("failure", ["selection", "after_move"])
def test_publication_rollback_preserves_library(qtbot, monkeypatch, failure):
    window = _window(qtbot, monkeypatch)
    window.sidebar.set_active(1)
    stack = window.content_stack
    pages = tuple(stack.widget(i) for i in range(stack.count()))
    active = stack.currentIndex()
    toolbar = window.toolbar
    toolbar_index = window._right_layout.indexOf(toolbar)
    library = window.library_panel
    old_playlist = window.playlist_panel
    old_index = old_playlist.layout().indexOf(library)
    old_result = window.current_generation_result = object()
    prepared = window._prepare_uebergangs_views([], {}, [], 2.0, None)
    new_playlist, new_mix = prepared[:2]

    if failure == "selection":
        def fail_selection(index):
            raise RuntimeError("selection")

        new_mix.select_transition = fail_selection
    else:
        layout = new_playlist.layout()
        insert = layout.insertWidget

        def fail_after_move(index, widget):
            insert(index, widget)
            assert widget is library and widget.parentWidget() is new_playlist
            raise RuntimeError("after_move")

        layout.insertWidget = fail_after_move

    with pytest.raises(RuntimeError, match=failure):
        window._commit_uebergangs_views(prepared, [], {}, object())

    assert library.parentWidget() is old_playlist
    assert old_playlist.layout().indexOf(library) == old_index
    assert tuple(stack.widget(i) for i in range(stack.count())) == pages
    assert stack.currentIndex() == active
    assert window.toolbar is toolbar
    assert window._right_layout.indexOf(toolbar) == toolbar_index
    assert window.current_generation_result is old_result
    assert (window.playlist_panel, window.mix_tips_panel,
            window.timeline_panel, window.analytics_panel) == pages[1:]
    for widget in prepared:
        QCoreApplication.sendPostedEvents(widget, QEvent.Type.DeferredDelete)
        assert sip.isdeleted(widget)
    assert not sip.isdeleted(library)
    assert window.library_panel is library
    assert library.parentWidget() is old_playlist
    assert old_playlist.layout().itemAt(old_index).widget() is library
