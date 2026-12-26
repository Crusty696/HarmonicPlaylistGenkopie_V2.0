"""Regressionen für ungespeicherte Zuordnungen und beschädigte Fehlerprotokolle."""
import main
from hpg_core.collection_panel import CollectionDialog
from hpg_core.error_reporter import ErrorReporter
from tests.test_collection_panel import _install_fresh, _persist_sample
from tests.test_main_workers import _window


def test_remove_without_selection_keeps_fresh_mapping(qtbot, tmp_path):
    dialog = CollectionDialog()
    qtbot.addWidget(dialog)
    index, mapping = _persist_sample(tmp_path)
    _install_fresh(dialog, index, mapping)
    dialog.roots_list.setCurrentRow(0)
    dialog.roots_list.clearSelection()
    assert not dialog.roots_list.selectedItems()
    assert dialog.save_mapping_button.isEnabled()
    version = dialog._mapping_version
    label = dialog.mapping_label.text()

    dialog.remove_button.click()
    assert dialog.roots_list.count() == 1
    assert dialog.mapping is mapping
    assert dialog._mapping_version == version
    assert dialog.mapping_label.text() == label
    assert dialog._fresh_mapping_ready()
    assert dialog.save_mapping_button.isEnabled()

    dialog.roots_list.item(0).setSelected(True)
    dialog.remove_button.click()
    assert dialog.roots_list.count() == 0
    assert dialog.mapping is None
    assert not dialog.save_mapping_button.isEnabled()


def test_invalid_utf8_does_not_block_playlist_failure(qtbot, monkeypatch, tmp_path):
    window = _window(qtbot, monkeypatch)
    reporter = ErrorReporter(tmp_path)
    original = b'[{"message":"alt"},\xff]'
    reporter.error_log_file.write_bytes(original)
    monkeypatch.setattr(main, "get_error_reporter", lambda: reporter)
    window._set_run_state(main.RunState.PLAYLIST)
    window._on_playlist_generation_failed("Testfehler")
    assert window.run_state == main.RunState.ERROR
    assert "Testfehler" in window.status_bar.status_label.text()
    assert reporter.error_log_file.read_bytes() == original


def test_invalid_utf8_read_preserves_log(tmp_path):
    reporter = ErrorReporter(tmp_path)
    reporter.error_log_file.write_bytes(b"\xff")
    assert reporter.get_recent_errors() == []
    assert reporter.error_log_file.read_bytes() == b"\xff"
