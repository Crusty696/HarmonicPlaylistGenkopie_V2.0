"""Qt-Inventartests ohne Benutzer-GUI oder Originalmusik."""

from threading import Event
import os

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import QDialog, QFileDialog, QWidget

from hpg_core.collection_index import save_collection_index, scan_collection
from hpg_core.collection_jobs import CollectionIndexWorker, LIVE_WORKERS
from hpg_core.collection_panel import CollectionDialog

pytestmark = pytest.mark.gui


@pytest.fixture(autouse=True)
def isolated_collection_state(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))


@pytest.fixture
def dialog(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    widget = CollectionDialog()
    qtbot.addWidget(widget)
    return widget


def test_add_multiple_roots_deduplicate_and_remove(dialog, tmp_path, monkeypatch):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    selected = iter([str(a), str(b), str(a), ""])
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **kw: next(selected))
    for _ in range(4):
        dialog.add_button.click()
    assert dialog.roots_list.count() == 2
    dialog.roots_list.setCurrentRow(0)
    dialog.remove_button.click()
    assert dialog.roots_list.count() == 1


def _mapping_index():
    from hpg_core.collection_index import CollectionIndex, CollectionEntry
    return CollectionIndex(("C:\\fixture",), (CollectionEntry("C:\\fixture\\a.mp3", 17, 123, "new"),))


def test_mapping_worker_closes_private_importer_before_result(qtbot, monkeypatch):
    from hpg_core import collection_jobs
    events = []

    class Importer:
        def close(self):
            events.append("close")

    def mapped(index, importer, **kwargs):
        from hpg_core.collection_rekordbox import map_collection_rekordbox
        importer.is_available = lambda: False
        return map_collection_rekordbox(index, importer)

    monkeypatch.setattr(collection_jobs, "map_collection_rekordbox", mapped, raising=False)
    worker = collection_jobs.CollectionRekordboxWorker(_mapping_index(), importer_factory=Importer)
    worker.mapping_done.connect(lambda result: events.append("result"))
    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()
    qtbot.waitUntil(lambda: "result" in events)
    assert events == ["close", "result"]


def test_mapping_unknown_counts_are_not_displayed_as_zero(dialog):
    from hpg_core.collection_rekordbox import CollectionRekordboxMap, CollectionRekordboxRow
    from hpg_core.caching import CACHE_VERSION
    index = _mapping_index()
    dialog.index = index
    dialog.roots_list.addItems(list(index.roots))
    worker = CollectionIndexWorker(previous=index)
    worker.index = index
    dialog.worker = worker
    row = CollectionRekordboxRow(index.entries[0].path, index.roots, 17, 123, "exact",
                                True, False, 2, None, None, ("detail_read_status_unverified",))
    result = CollectionRekordboxMap(index.roots, (row,), CACHE_VERSION, valid=True)
    dialog._on_mapping_done(result, source_worker=worker)
    assert dialog.table.item(0, 7).text() == "2"
    assert "unbekannt" in dialog.table.item(0, 8).text().lower()
    assert "BPM vorhanden" == dialog.table.horizontalHeaderItem(5).text()
    assert "Exact: 1" in dialog.mapping_label.text()
    dialog._invalidate_mapping()
    assert dialog.mapping is None
    assert "nicht geprüft" in dialog.mapping_label.text()
    assert dialog.table.item(0, 7).text() == ""
    dialog.worker = None


@pytest.mark.parametrize("moment", ["before", "close"])
def test_mapping_cancel_never_publishes_confirmed_result(qtbot, monkeypatch, moment):
    from hpg_core import collection_jobs
    from hpg_core.collection_rekordbox import CollectionRekordboxMap
    from hpg_core.caching import CACHE_VERSION
    calls, results = [], []

    class Importer:
        def __init__(self):
            calls.append("open")

        def close(self):
            calls.append("close")
            if moment == "close":
                worker.request_cancel()

    monkeypatch.setattr(collection_jobs, "map_collection_rekordbox",
                        lambda index, importer, **kw: CollectionRekordboxMap(
                            index.roots, (), CACHE_VERSION, valid=not bool(kw.get("cancel") and kw["cancel"].is_set()),
                            cancelled=bool(kw.get("cancel") and kw["cancel"].is_set())))
    worker = collection_jobs.CollectionRekordboxWorker(_mapping_index(), importer_factory=Importer)
    worker.mapping_done.connect(results.append)
    if moment == "before":
        worker.request_cancel()
    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()
    qtbot.waitUntil(lambda: bool(results))
    assert not results[0].valid and results[0].cancelled
    assert calls == ([] if moment == "before" else ["open", "close"])


def test_mapping_stale_result_and_root_change_cannot_confirm_old_map(dialog):
    from hpg_core.collection_rekordbox import CollectionRekordboxMap
    from hpg_core.caching import CACHE_VERSION
    index = _mapping_index()
    dialog.index = index
    dialog.roots_list.addItems(list(index.roots))
    stale = CollectionIndexWorker(previous=index)
    stale.index = index
    current = CollectionIndexWorker(previous=index)
    current.index = index
    dialog.worker = current
    dialog._on_mapping_done(CollectionRekordboxMap(index.roots, (), CACHE_VERSION, valid=True), source_worker=stale)
    assert dialog.mapping is None
    dialog.worker = None
    dialog.mapping = object()
    dialog.roots_list.setCurrentRow(0)
    dialog._remove_roots()
    assert dialog.mapping is None
    assert not dialog.mapping_button.isEnabled()


def test_mapping_cancel_after_emission_before_gui_slot_is_not_confirmed(dialog):
    from hpg_core.collection_rekordbox import CollectionRekordboxMap, CollectionRekordboxRow
    from hpg_core.caching import CACHE_VERSION
    index = _mapping_index()
    dialog.index = index
    worker = CollectionIndexWorker(previous=index)
    worker.index = index
    dialog.worker = worker
    row = CollectionRekordboxRow(index.entries[0].path, index.roots, 17, 123, "exact")
    result = CollectionRekordboxMap(index.roots, (row,), CACHE_VERSION, valid=True)
    worker.request_cancel()
    try:
        dialog._on_mapping_done(result, source_worker=worker)
        assert dialog.mapping is None
    finally:
        dialog.worker = None


def test_worker_inventory_signal_and_finished_are_distinct(qtbot, tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "track.mp3").write_text("TEXT FIXTURE", encoding="utf-8")
    worker = CollectionIndexWorker([root])
    assert worker.scan_done is not worker.finished
    results = []
    worker.scan_done.connect(results.append)
    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()
    if sip.isdeleted(worker):
        assert worker not in LIVE_WORKERS
    else:
        assert worker.wait(2000)
    qtbot.waitUntil(lambda: bool(results), timeout=2000)
    assert len(results[0].entries) == 1
    if not sip.isdeleted(worker):
        worker.deleteLater()


def test_worker_cancel_before_start_preserves_snapshot(qtbot, tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "track.mp3").write_text("TEXT FIXTURE", encoding="utf-8")
    previous = scan_collection([root])
    worker = CollectionIndexWorker([root], previous=previous)
    results = []
    worker.scan_done.connect(results.append)
    worker.request_cancel()
    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()
    if sip.isdeleted(worker):
        assert worker not in LIVE_WORKERS
    else:
        assert worker.wait(2000)
    qtbot.waitUntil(lambda: bool(results), timeout=2000)
    assert results[0].cancelled
    assert results[0].entries == previous.entries
    if not sip.isdeleted(worker):
        worker.deleteLater()


def test_native_dialog_scan_counts_and_cleanup(dialog, qtbot, tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    (root / "track.mp3").write_text("TEXT FIXTURE", encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **kw: str(root))
    dialog.add_button.click()
    dialog.start_button.click()
    qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)
    assert dialog.table.rowCount() == 1
    assert "1" in dialog.status_label.text()
    assert "Inventar" in dialog.status_label.text()
    assert dialog.start_button.isEnabled()
    assert not dialog.cancel_button.isEnabled()
    assert (tmp_path / "local" / "HPG" / "collection_index.json").is_file()


def test_stale_callbacks_cannot_update_dialog(dialog):
    current, stale = object(), object()
    dialog.worker = current
    before = dialog.status_label.text()
    dialog._on_progress(50, "stale path", source_worker=stale)
    dialog._on_scan_done(None, source_worker=stale)
    dialog._cleanup_worker(source_worker=stale)
    assert dialog.status_label.text() == before
    assert dialog.worker is current
    dialog.worker = None


def test_callbacks_without_current_worker_do_nothing(dialog):
    before = dialog.status_label.text()
    dialog._on_progress(1, "unowned")
    dialog._on_scan_done(None)
    dialog._cleanup_worker()
    assert dialog.worker is None
    assert dialog.status_label.text() == before


def test_saved_inventory_load_restores_roots_and_table_without_scan(dialog, qtbot, tmp_path, monkeypatch):
    from hpg_core import collection_jobs
    root = tmp_path / "source"
    root.mkdir()
    (root / "track.mp3").write_text("TEXT FIXTURE", encoding="utf-8")
    saved = scan_collection([root])
    save_collection_index(saved)
    original = os.lstat

    def forbid_source_stat(path, *args, **kwargs):
        normalized = os.path.normcase(os.path.abspath(path))
        if normalized == os.path.normcase(str(root)) or normalized.startswith(os.path.normcase(str(root)) + os.sep):
            pytest.fail("Laden darf keine Musikpfade statten")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", forbid_source_stat)
    monkeypatch.setattr(collection_jobs, "scan_collection",
                        lambda *args, **kwargs: pytest.fail("Laden darf keinen Scan starten"))
    dialog.load_button.click()
    qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)
    assert dialog.index == saved
    assert dialog.roots_list.count() == 1
    assert dialog.roots_list.item(0).text() == str(root)
    assert dialog.table.rowCount() == 1
    assert "Gespeichertes Inventar" in dialog.status_label.text()
    assert "nicht frisch geprüft" in dialog.status_label.text()


def test_next_scan_compares_against_restored_inventory(dialog, qtbot, tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "track.mp3").write_text("TEXT FIXTURE", encoding="utf-8")
    save_collection_index(scan_collection([root]))
    dialog.load_button.click()
    qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)
    dialog.start_button.click()
    qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)
    assert dialog.index.entries[0].status == "unchanged"


def test_unknown_saved_format_is_visible_and_never_overwritten(dialog, qtbot, tmp_path):
    destination = tmp_path / "local" / "HPG" / "collection_index.json"
    destination.parent.mkdir(parents=True)
    destination.write_text('{"user_data":"preserve"}', encoding="utf-8")
    before = destination.read_bytes()
    dialog.load_button.click()
    qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)
    assert "Unbekanntes Inventarformat" in dialog.status_label.text()
    assert dialog.index is None
    assert dialog.roots_list.count() == 0
    assert destination.read_bytes() == before


class _ControlledWorker(QThread):
    scan_done = pyqtSignal(object)
    progress_update = pyqtSignal(int, str)

    def __init__(self, roots, previous=None, parent=None):
        super().__init__(parent)
        self.roots = roots
        self.previous = previous
        self.cancel = Event()
        self.release = Event()

    def request_cancel(self):
        self.cancel.set()

    def run(self):
        self.scan_done.emit(scan_collection(self.roots, previous=self.previous,
                                             cancel=self.cancel.is_set))
        self.release.wait(3)


def test_result_does_not_cleanup_running_thread(dialog, qtbot, tmp_path, monkeypatch):
    from hpg_core import collection_panel
    root = tmp_path / "source"
    root.mkdir()
    monkeypatch.setattr(collection_panel, "CollectionIndexWorker", _ControlledWorker)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **kw: str(root))
    dialog.add_button.click()
    dialog.start_button.click()
    worker = dialog.worker
    try:
        qtbot.waitUntil(lambda: "Inventar" in dialog.status_label.text(), timeout=2000)
        assert dialog.worker is worker
        assert worker.isRunning()
        assert not dialog.start_button.isEnabled()
    finally:
        worker.release.set()
        qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)


@pytest.mark.parametrize("route, expected", [
    ("accept", QDialog.DialogCode.Accepted),
    ("reject", QDialog.DialogCode.Rejected),
    ("done_accept", QDialog.DialogCode.Accepted),
    ("done_reject", QDialog.DialogCode.Rejected),
    ("close", QDialog.DialogCode.Rejected),
])
def test_all_dialog_exit_routes_wait_for_thread_finished(
    dialog, qtbot, tmp_path, monkeypatch, route, expected
):
    from hpg_core import collection_panel
    root = tmp_path / "source"
    root.mkdir()
    monkeypatch.setattr(collection_panel, "CollectionIndexWorker", _ControlledWorker)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **kw: str(root))
    dialog.add_button.click()
    exits = []
    dialog.finished.connect(exits.append)
    dialog.show()
    dialog.start_button.click()
    worker = dialog.worker
    try:
        # Der Ergebnis-Callback ist absichtlich frueher als das Thread-Ende.
        qtbot.waitUntil(lambda: "Inventar" in dialog.status_label.text(), timeout=2000)
        if route.startswith("done_"):
            dialog.done(int(expected))
        else:
            getattr(dialog, route)()
        assert worker.cancel.is_set()
        assert worker.isRunning()
        assert dialog.worker is worker
        assert dialog.isVisible()
        assert exits == []
        assert not dialog.start_button.isEnabled()
        assert not dialog.add_button.isEnabled()
        assert not dialog.remove_button.isEnabled()
    finally:
        worker.release.set()
        qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)
    qtbot.waitUntil(lambda: bool(exits), timeout=2000)
    assert exits == [int(expected)]
    assert not dialog.isVisible()


def test_repeated_close_does_not_release_worker_early(dialog, qtbot, tmp_path, monkeypatch):
    from hpg_core import collection_panel
    root = tmp_path / "source"
    root.mkdir()
    monkeypatch.setattr(collection_panel, "CollectionIndexWorker", _ControlledWorker)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **kw: str(root))
    dialog.add_button.click()
    exits = []
    dialog.finished.connect(exits.append)
    dialog.show()
    dialog.start_button.click()
    worker = dialog.worker
    try:
        dialog.close()
        dialog.reject()
        dialog.done(int(QDialog.DialogCode.Rejected))
        assert worker.cancel.is_set()
        assert dialog.worker is worker
        assert dialog.isVisible()
        assert exits == []
    finally:
        worker.release.set()
        qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)
    qtbot.waitUntil(lambda: bool(exits), timeout=2000)
    assert exits == [int(QDialog.DialogCode.Rejected)]


def test_root_controls_remain_disabled_until_finished(dialog, qtbot, tmp_path, monkeypatch):
    from hpg_core import collection_panel
    root = tmp_path / "source"
    root.mkdir()
    monkeypatch.setattr(collection_panel, "CollectionIndexWorker", _ControlledWorker)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **kw: str(root))
    dialog.add_button.click()
    dialog.start_button.click()
    worker = dialog.worker
    try:
        qtbot.waitUntil(lambda: "Inventar" in dialog.status_label.text(), timeout=2000)
        assert not dialog.add_button.isEnabled()
        assert not dialog.remove_button.isEnabled()
        assert not dialog.start_button.isEnabled()
        dialog.cancel_button.click()
        assert worker.cancel.is_set()
        assert dialog.worker is worker
    finally:
        worker.release.set()
        qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)
    assert dialog.add_button.isEnabled()
    assert dialog.remove_button.isEnabled()
    assert dialog.start_button.isEnabled()


def test_close_requests_cooperative_cancel_without_destroying_worker(dialog, qtbot, tmp_path, monkeypatch):
    from hpg_core import collection_panel
    root = tmp_path / "source"
    root.mkdir()
    monkeypatch.setattr(collection_panel, "CollectionIndexWorker", _ControlledWorker)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **kw: str(root))
    dialog.add_button.click()
    dialog.start_button.click()
    worker = dialog.worker
    try:
        dialog.reject()
        assert worker.cancel.is_set()
        assert dialog.worker is worker
    finally:
        worker.release.set()
        qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)


def test_forced_parent_deletion_keeps_actual_worker_alive_until_finished(qtbot, tmp_path, monkeypatch):
    from hpg_core import collection_jobs
    root = tmp_path / "source"
    root.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    release, started = Event(), Event()
    workers = []

    def paused_run(worker):
        workers.append(worker)
        started.set()
        release.wait(5)
        # Spaetes Ergebnis darf kein geloeschtes Widget mehr beruehren.
        worker.progress_update.emit(1, "late")
        worker.scan_done.emit(scan_collection([root], cancel=worker.cancel))

    monkeypatch.setattr(CollectionIndexWorker, "run", paused_run)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **kw: str(root))
    parent = QWidget()
    widget = CollectionDialog(parent)
    widget.add_button.click()
    widget.start_button.click()
    worker = widget.worker
    assert worker.parent() is None
    try:
        qtbot.waitUntil(started.is_set, timeout=2000)
        parent.deleteLater()
        qtbot.waitUntil(lambda: sip.isdeleted(parent), timeout=2000)
        assert sip.isdeleted(widget)
        assert not sip.isdeleted(worker)
        assert worker.isRunning()
        assert worker.cancel.is_set()
        assert worker in collection_jobs.LIVE_WORKERS
    finally:
        release.set()
        qtbot.waitUntil(lambda: worker not in collection_jobs.LIVE_WORKERS, timeout=5000)
    qtbot.waitUntil(lambda: sip.isdeleted(worker), timeout=2000)


def _persist_sample(tmp_path):
    from hpg_core.collection_index import CollectionIndex, CollectionEntry
    from hpg_core.collection_rekordbox import CollectionRekordboxMap, CollectionRekordboxRow
    from hpg_core.caching import CACHE_VERSION
    root = str(tmp_path / "never-open-music")
    path = str(tmp_path / "never-open-music" / "track.aiff")
    index = CollectionIndex((root,), (CollectionEntry(path, 17, 123, "new"),))
    row = CollectionRekordboxRow(path, (root,), 17, 123, "exact", True, False, 0, None,
                                "opaque", ("detail_read_status_unverified",))
    return index, CollectionRekordboxMap((root,), (row,), CACHE_VERSION,
                                       str(tmp_path / "never-open.db"), True)


def _install_fresh(dialog, index, mapping):
    dialog.index = index
    dialog.roots_list.addItems(list(index.roots))
    worker = CollectionIndexWorker(previous=index)
    worker.index = index
    worker.observed_at_ns = 0
    dialog.worker = worker
    dialog._on_mapping_done(mapping, source_worker=worker)
    dialog.worker = None
    worker.deleteLater()
    dialog._set_busy(False)


def _run_state_worker(qtbot, index, *, action, mapping=None):
    from hpg_core.collection_jobs import CollectionMappingStateWorker
    from hpg_core.caching import CACHE_VERSION
    worker = CollectionMappingStateWorker(index, action=action, mapping=mapping,
                                          observed_at_ns=0, expected_cache_version=CACHE_VERSION)
    results = []
    worker.mapping_state_done.connect(results.append)
    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()
    qtbot.waitUntil(lambda: bool(results))
    return results[0]


def test_mapping_state_actual_workers_roundtrip_fixed_keys_detached(qtbot, tmp_path):
    from dataclasses import replace, FrozenInstanceError
    index, mapping = _persist_sample(tmp_path)
    mutable = replace(mapping, rows=list(mapping.rows))
    result = _run_state_worker(qtbot, index, action="save", mapping=mutable)
    assert set(result) == {"action", "indexSnapshot", "mapSnapshot", "provenance",
                           "committed", "cancelled", "opaqueerror"}
    assert result["action"] == "save" and result["committed"]
    mutable.rows.clear()
    assert len(result["mapSnapshot"].rows) == 1
    with pytest.raises(FrozenInstanceError):
        result["mapSnapshot"].rows[0].beatgrid_count = 1
    loaded = _run_state_worker(qtbot, index, action="load")
    assert loaded["mapSnapshot"] == mapping
    assert loaded["indexSnapshot"] == index
    assert loaded["provenance"] == "saved_not_fresh"
    assert not loaded["committed"] and not loaded["cancelled"]


def test_mapping_state_panel_save_load_real_json_no_gui_io(dialog, qtbot, tmp_path, monkeypatch):
    from hpg_core import collection_jobs
    from PyQt6.QtCore import QCoreApplication
    index, mapping = _persist_sample(tmp_path)
    _install_fresh(dialog, index, mapping)
    assert dialog.save_mapping_button.isEnabled()
    original_save, original_load = collection_jobs.save_collection_mapping_state, collection_jobs.load_collection_mapping_state
    threads = []

    def off_gui(function):
        def run(*args, **kwargs):
            threads.append(QThread.currentThread() is QCoreApplication.instance().thread())
            return function(*args, **kwargs)
        return run

    monkeypatch.setattr(collection_jobs, "save_collection_mapping_state", off_gui(original_save))
    monkeypatch.setattr(collection_jobs, "load_collection_mapping_state", off_gui(original_load))
    dialog.save_mapping_button.click()
    qtbot.waitUntil(lambda: dialog.worker is None)
    assert "gespeichert" in dialog.mapping_label.text()
    dialog._invalidate_mapping()
    dialog.load_mapping_button.click()
    qtbot.waitUntil(lambda: dialog.worker is None)
    assert threads == [False, False]
    assert dialog.mapping == mapping
    assert dialog.mapping_provenance == "saved_not_fresh"
    assert dialog.mapping_observed_at_ns == 0
    assert "nicht frisch geprüft" in dialog.mapping_label.text()
    assert "Gespeichert" in dialog.table.item(0, 10).text()
    assert "nicht frisch" in dialog.table.item(0, 7).toolTip()
    assert not dialog.save_mapping_button.isEnabled()


def test_mapping_state_save_unknown_format_is_visible_preserved(dialog, qtbot, tmp_path):
    index, mapping = _persist_sample(tmp_path)
    _install_fresh(dialog, index, mapping)
    destination = tmp_path / "local" / "HPG" / "collection_mapping.json"
    destination.parent.mkdir(parents=True)
    destination.write_text('{"private":"KEEP SECRET"}', encoding="utf-8")
    before = destination.read_bytes()
    dialog.save_mapping_button.click()
    qtbot.waitUntil(lambda: dialog.worker is None)
    assert "nicht gespeichert" in dialog.mapping_label.text()
    assert "KEEP SECRET" not in dialog.mapping_label.text()
    assert destination.read_bytes() == before


def test_mapping_state_load_missing_index_has_no_source_fallback(dialog, monkeypatch):
    from hpg_core import collection_panel
    monkeypatch.setattr(collection_panel, "CollectionMappingStateWorker",
                        lambda *args, **kw: pytest.fail("Kein Index, kein Worker"))
    dialog._load_mapping()
    assert dialog.worker is None
    assert not dialog.load_mapping_button.isEnabled()
    assert "Inventar" in dialog.mapping_label.text()


def test_mapping_state_load_never_accesses_originals(dialog, qtbot, tmp_path, monkeypatch):
    import io
    from hpg_core import collection_jobs
    from hpg_core.collection_mapping_state import make_mapping_state, save_collection_mapping_state
    index, mapping = _persist_sample(tmp_path)
    save_collection_mapping_state(make_mapping_state(index, mapping, observed_at_ns=0))
    dialog.index = index
    dialog.roots_list.addItems(list(index.roots))
    dialog._set_busy(False)
    forbidden = {index.roots[0], index.entries[0].path, mapping.source_db_path}

    def guarded(function):
        def call(path, *args, **kwargs):
            if isinstance(path, (str, os.PathLike)) and os.fspath(path) in forbidden:
                raise AssertionError("Originalzugriff beim Laden")
            return function(path, *args, **kwargs)
        return call

    monkeypatch.setattr(os, "stat", guarded(os.stat))
    monkeypatch.setattr(os, "lstat", guarded(os.lstat))
    monkeypatch.setattr(io, "open", guarded(io.open))
    monkeypatch.setattr(collection_jobs, "map_collection_rekordbox", lambda *a, **k: pytest.fail("Kein Mapper beim Laden"))
    dialog.load_mapping_button.click()
    qtbot.waitUntil(lambda: dialog.worker is None)
    assert dialog.mapping == mapping


@pytest.mark.parametrize("action", ["save", "load"])
def test_mapping_state_result_waits_actual_finished_and_parent_delete(qtbot, tmp_path, monkeypatch, action):
    from hpg_core import collection_jobs
    from hpg_core.collection_mapping_state import make_mapping_state, save_collection_mapping_state
    index, mapping = _persist_sample(tmp_path)
    save_collection_mapping_state(make_mapping_state(index, mapping, observed_at_ns=0))
    parent = QWidget()
    widget = CollectionDialog(parent)
    _install_fresh(widget, index, mapping)
    release, started = Event(), Event()
    original = collection_jobs.CollectionMappingStateWorker.run

    def delayed(worker):
        started.set()
        release.wait(5)
        original(worker)

    monkeypatch.setattr(collection_jobs.CollectionMappingStateWorker, "run", delayed)
    getattr(widget, "_save_mapping" if action == "save" else "_load_mapping")()
    worker = widget.worker
    try:
        qtbot.waitUntil(started.is_set)
        assert worker.parent() is None
        parent.deleteLater()
        qtbot.waitUntil(lambda: sip.isdeleted(widget))
        assert worker in LIVE_WORKERS and worker.isRunning()
        assert worker.cancel.is_set()
    finally:
        release.set()
        qtbot.waitUntil(lambda: worker not in LIVE_WORKERS, timeout=5000)
    qtbot.waitUntil(lambda: sip.isdeleted(worker))


@pytest.mark.parametrize("route", ["reject", "close", "done"])
def test_mapping_state_close_pending_never_revives_ui(dialog, qtbot, tmp_path, monkeypatch, route):
    from hpg_core import collection_jobs
    index, mapping = _persist_sample(tmp_path)
    _install_fresh(dialog, index, mapping)
    release, emitted = Event(), Event()
    original = collection_jobs.CollectionMappingStateWorker.run

    def emit_then_hold(worker):
        original(worker)
        emitted.set()
        release.wait(5)

    monkeypatch.setattr(collection_jobs.CollectionMappingStateWorker, "run", emit_then_hold)
    dialog._save_mapping()
    worker = dialog.worker
    try:
        # Ergebnis ist queued; Schließen geschieht deterministisch vor dem UI-Slot.
        assert emitted.wait(3)
        if route == "done":
            dialog.done(int(QDialog.DialogCode.Rejected))
        else:
            getattr(dialog, route)()
        before = dialog.mapping_label.text()
        qtbot.waitUntil(lambda: worker.isRunning())
        assert dialog.mapping_label.text() == before
        assert dialog.worker is worker and not dialog.save_mapping_button.isEnabled()
    finally:
        release.set()
        qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)
    assert dialog.mapping_label.text() == before
    assert not dialog.save_mapping_button.isEnabled()


@pytest.mark.parametrize("action", ["save", "load"])
def test_mapping_state_late_cancel_save_commit_load_reject(dialog, qtbot, tmp_path, monkeypatch, action):
    from hpg_core import collection_jobs
    from hpg_core.collection_mapping_state import make_mapping_state, save_collection_mapping_state
    index, mapping = _persist_sample(tmp_path)
    save_collection_mapping_state(make_mapping_state(index, mapping, observed_at_ns=0))
    _install_fresh(dialog, index, mapping)
    original = collection_jobs.CollectionMappingStateWorker.run

    def cancelled_after_emit(worker):
        original(worker)
        worker.request_cancel()

    monkeypatch.setattr(collection_jobs.CollectionMappingStateWorker, "run", cancelled_after_emit)
    getattr(dialog, "_save_mapping" if action == "save" else "_load_mapping")()
    qtbot.waitUntil(lambda: dialog.worker is None)
    if action == "save":
        assert "gespeichert" in dialog.mapping_label.text()
        assert "Quellen nicht erneut geprüft" in dialog.mapping_label.text()
    else:
        assert dialog.mapping is None
        assert "abgebrochen" in dialog.mapping_label.text()


@pytest.mark.parametrize("change", ["index", "roots", "mapping", "mapping_identity", "mapping_values", "cache", "source"])
def test_mapping_state_stale_context_is_rejected(dialog, qtbot, tmp_path, monkeypatch, change):
    from dataclasses import replace
    from hpg_core import collection_jobs, collection_panel
    index, mapping = _persist_sample(tmp_path)
    if change == "mapping_values":
        mapping = replace(mapping, rows=list(mapping.rows))
    _install_fresh(dialog, index, mapping)
    release, emitted = Event(), Event()
    original = collection_jobs.CollectionMappingStateWorker.run

    def emit_hold(worker):
        original(worker)
        emitted.set()
        release.wait(5)

    monkeypatch.setattr(collection_jobs.CollectionMappingStateWorker, "run", emit_hold)
    dialog._save_mapping()
    worker = dialog.worker
    try:
        # Keine Qt-Pumps zwischen Emission und Kontextwechsel.
        assert emitted.wait(3)
        if change == "index":
            dialog.index = replace(index, entries=(replace(index.entries[0], status="changed"),))
        elif change == "roots":
            dialog.roots_list.clear()
        elif change == "mapping":
            dialog._invalidate_mapping()
        elif change == "mapping_identity":
            dialog.mapping = replace(mapping, source_db_path=None)
        elif change == "mapping_values":
            mapping.rows[0] = replace(mapping.rows[0], source_signature="changed-in-ram")
        elif change == "cache":
            monkeypatch.setattr(collection_panel.caching, "CACHE_VERSION", mapping.cache_version + 1)
        else:
            dialog.worker = object()
        before = dialog.mapping_label.text()
        dialog._on_mapping_state_done({"action": "save", "indexSnapshot": index,
            "mapSnapshot": mapping, "provenance": "observed_in_session", "committed": True,
            "cancelled": False, "opaqueerror": None}, source_worker=worker)
        assert dialog.mapping_label.text() == before
        if change == "roots":
            assert dialog.mapping is None
    finally:
        dialog.worker = worker
        release.set()
        qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)


@pytest.mark.parametrize("action", ["save", "load"])
def test_mapping_state_cancel_before_start_performs_no_json_io(qtbot, tmp_path, monkeypatch, action):
    from hpg_core import collection_jobs
    from hpg_core.caching import CACHE_VERSION
    index, mapping = _persist_sample(tmp_path)
    worker = collection_jobs.CollectionMappingStateWorker(index, action=action, mapping=mapping,
        observed_at_ns=0, expected_cache_version=CACHE_VERSION)
    monkeypatch.setattr(collection_jobs, "save_collection_mapping_state", lambda *a, **k: pytest.fail("Save trotz Cancel"))
    monkeypatch.setattr(collection_jobs, "load_collection_mapping_state", lambda *a, **k: pytest.fail("Load trotz Cancel"))
    results = []
    worker.mapping_state_done.connect(results.append)
    worker.request_cancel()
    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()
    qtbot.waitUntil(lambda: bool(results))
    assert results[0]["cancelled"] and not results[0]["committed"]
    assert results[0]["mapSnapshot"] is None


def test_mapping_state_saved_invalid_report_is_never_fresh_or_saveable(dialog, qtbot, tmp_path):
    from dataclasses import replace
    from hpg_core.collection_mapping_state import make_mapping_state, save_collection_mapping_state
    index, mapping = _persist_sample(tmp_path)
    row = replace(mapping.rows[0], match_status="unavailable", bpm_present=None, key_present=None,
                  beatgrid_count=None, phrases_count=None, source_signature=None, errors=("unknown",))
    failed = replace(mapping, rows=(row,), valid=False, errors=("mapping_operation_failed",))
    save_collection_mapping_state(make_mapping_state(index, failed, observed_at_ns=0))
    dialog.index = index
    dialog.roots_list.addItems(list(index.roots))
    dialog._set_busy(False)
    dialog.load_mapping_button.click()
    qtbot.waitUntil(lambda: dialog.worker is None)
    assert dialog.mapping == failed
    assert dialog.mapping_provenance == "saved_not_fresh"
    assert not dialog.save_mapping_button.isEnabled()
    assert "nicht frisch geprüft" in dialog.mapping_label.text()


def test_mapping_state_save_rejects_changed_snapshot_before_launch(dialog, tmp_path, monkeypatch):
    from dataclasses import replace
    from hpg_core import collection_panel
    index, mapping = _persist_sample(tmp_path)
    _install_fresh(dialog, index, mapping)
    dialog.index = replace(index, entries=(replace(index.entries[0], mtime_ns=124),))
    monkeypatch.setattr(collection_panel, "CollectionMappingStateWorker",
                        lambda *a, **k: pytest.fail("Stale Mapping darf nicht gespeichert werden"))
    dialog._save_mapping()
    assert dialog.worker is None
    assert "Keine gültige" in dialog.mapping_label.text()


def _fake_reanalysis_types():
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class RekordboxChange:
        path: str
        title: str
        reasons: tuple[str, ...]
        selectable: bool

    @dataclass(frozen=True)
    class RekordboxCheck:
        available: bool
        changes: tuple[RekordboxChange, ...]
        unchanged: int
        not_analyzed: int
        errors: tuple[str, ...]
        cancelled: bool

    @dataclass(frozen=True)
    class ReanalysisResult:
        path: str
        title: str
        status: str
        before: dict | None
        after: dict | None
        message: str

    return RekordboxChange, RekordboxCheck, ReanalysisResult


def _populate_dialog_with_two_tracks(dialog, tmp_path):
    from hpg_core.collection_index import CollectionEntry, CollectionIndex

    root = tmp_path / "music"
    root.mkdir(exist_ok=True)
    p1 = str(root / "track_a.mp3")
    p2 = str(root / "track_b.mp3")
    index = CollectionIndex(
        (str(root),),
        (
            CollectionEntry(p1, 100, 1000, "unchanged"),
            CollectionEntry(p2, 200, 2000, "unchanged"),
        ),
    )
    dialog.roots_list.clear()
    dialog.roots_list.addItem(str(root))
    worker = CollectionIndexWorker(previous=index)
    dialog.worker = worker
    dialog._on_scan_done(index, source_worker=worker)
    dialog.worker = None
    dialog._set_busy(False)
    return p1, p2


def test_reanalysis_buttons_on_own_row_without_widening_dialog(dialog, tmp_path):
    assert dialog.width() <= 900
    assert dialog.rb_sync_button.text() == "Mit Rekordbox abgleichen"
    assert dialog.reanalyze_button.text() == "Neu analysieren"
    assert not dialog.rb_sync_button.isEnabled()
    assert not dialog.reanalyze_button.isEnabled()

    _populate_dialog_with_two_tracks(dialog, tmp_path)
    assert dialog.rb_sync_button.isEnabled()
    assert not dialog.reanalyze_button.isEnabled()

    dialog.table.selectRow(0)
    assert dialog.reanalyze_button.isEnabled()
    dialog.table.clearSelection()
    assert not dialog.reanalyze_button.isEnabled()


def test_rb_sync_reports_locked_rekordbox_without_empty_success(dialog, qtbot, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QMessageBox

    _, RekordboxCheck, _ = _fake_reanalysis_types()
    _populate_dialog_with_two_tracks(dialog, tmp_path)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warnings.append(a[2]) or QMessageBox.StandardButton.Ok)

    api = SimpleNamespace(
        find_rekordbox_changes=lambda paths, *, cancel, progress=None: RekordboxCheck(
            available=False, changes=(), unchanged=0, not_analyzed=0, errors=(), cancelled=False,
        ),
        rekordbox_readable=lambda: False,
        reanalyze=lambda *a, **k: pytest.fail("reanalyze darf bei gesperrter Rekordbox nicht starten"),
    )
    dialog.configure_app_hooks(reanalysis_api=api)
    dialog.rb_sync_button.click()
    qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)

    assert any("Rekordbox schließen" in text for text in warnings)
    assert "Rekordbox schließen" in dialog.status_label.text()


def test_rb_sync_selection_respects_unselectable_and_shows_before_after(dialog, qtbot, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QMessageBox

    RekordboxChange, RekordboxCheck, ReanalysisResult = _fake_reanalysis_types()
    p1, p2 = _populate_dialog_with_two_tracks(dialog, tmp_path)
    seen_reanalyze = []
    seen_results = []
    completed_signals = []
    dialog.reanalysis_completed.connect(completed_signals.append)

    def fake_check(paths, *, cancel, progress=None):
        if progress:
            progress(1, 2, p1)
            progress(2, 2, p2)
        return RekordboxCheck(
            available=True,
            changes=(
                RekordboxChange(p1, "Track A", ("Cues", "Raster/Phrasen"), selectable=True),
                RekordboxChange(p2, "Track B", ("In Rekordbox gelöscht",), selectable=False),
            ),
            unchanged=0,
            not_analyzed=0,
            errors=(),
            cancelled=False,
        )

    def fake_reanalyze(paths, *, cancel, progress=None, use_rekordbox=True):
        seen_reanalyze.append(tuple(paths))
        if progress:
            progress(1, len(paths), paths[0])
        return (
            ReanalysisResult(
                path=p1,
                title="Track A",
                status="replaced",
                before={"bpm": 128.0, "key": "8A", "genre": "Techno", "usable": True, "reason": "", "grid_source": "rekordbox"},
                after={"bpm": 128.0, "key": "8A", "genre": "Techno", "usable": False, "reason": "Takt unsicher", "grid_source": "audio"},
                message="Neu gespeichert",
            ),
        )

    def fake_choose(check):
        from PyQt6.QtCore import Qt
        # Prueft, dass der echte Auswahldialog unselectable Eintraege sperrt.
        dlg = dialog._build_rb_changes_dialog(check)
        assert dlg.table.rowCount() == 2
        item0 = dlg.table.item(0, 0)
        item1 = dlg.table.item(1, 0)
        assert bool(item0.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        assert not bool(item1.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        assert item1.checkState() == Qt.CheckState.Unchecked
        item0.setCheckState(Qt.CheckState.Checked)
        chosen = dlg.selected_paths()
        dlg.deleteLater()
        return chosen

    monkeypatch.setattr(dialog, "_choose_rb_changes", fake_choose)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(dialog, "_show_reanalysis_results_dialog", lambda results: seen_results.append(results))

    api = SimpleNamespace(
        find_rekordbox_changes=fake_check,
        rekordbox_readable=lambda: True,
        reanalyze=fake_reanalyze,
    )
    dialog.configure_app_hooks(reanalysis_api=api, has_open_playlist_provider=lambda: True)
    dialog.rb_sync_button.click()
    qtbot.waitUntil(lambda: bool(seen_results) and dialog.worker is None, timeout=5000)

    assert seen_reanalyze == [(p1,)]
    assert len(completed_signals) == 1
    assert "Playlist generieren" in dialog.status_label.text()

    # Ergebnisdialog-Aufbau direkt pruefen (Alt vs. Neu + neue Sperre + offene Playlist)
    res_dlg = dialog._build_reanalysis_results_dialog(seen_results[0])
    assert res_dlg.table.rowCount() == 1
    assert "Neu gespeichert" in res_dlg.table.item(0, 1).text()
    assert "gesperrt" in res_dlg.table.item(0, 4).text().lower()
    assert "Playlist generieren" in res_dlg.playlist_hint.text()
    res_dlg.deleteLater()


def test_reanalyze_selected_warns_without_rekordbox_and_keeps_old_on_failure(dialog, qtbot, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QMessageBox

    _, _, ReanalysisResult = _fake_reanalysis_types()
    p1, _ = _populate_dialog_with_two_tracks(dialog, tmp_path)
    dialog.table.selectRow(0)

    warnings = []
    answers = iter([QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
    monkeypatch.setattr(
        QMessageBox, "warning",
        lambda *a, **k: (warnings.append(a[2]), next(answers))[1],
    )
    seen_results = []
    monkeypatch.setattr(dialog, "_show_reanalysis_results_dialog", lambda results: seen_results.append(results))
    completed = []
    dialog.reanalysis_completed.connect(completed.append)

    api = SimpleNamespace(
        find_rekordbox_changes=lambda *a, **k: None,
        rekordbox_readable=lambda: False,
        reanalyze=lambda paths, *, cancel, progress=None, use_rekordbox=False: (
            ReanalysisResult(
                path=paths[0],
                title="Track A",
                status="kept",
                before={"bpm": 128.0, "key": "8A", "genre": "Techno", "usable": True, "reason": "", "grid_source": "rekordbox"},
                after=None,
                message="Analyse abgebrochen",
            ),
        ),
    )
    dialog.configure_app_hooks(reanalysis_api=api)

    # Erster Klick: Warnung, Nutzer waehlt Nein -> nichts startet
    dialog.reanalyze_button.click()
    assert dialog.worker is None
    assert warnings and "ohne Rekordbox" in warnings[0]

    # Zweiter Klick: Warnung, Nutzer waehlt Ja -> startet, Ergebnis "kept" -> kein completed-Signal
    dialog.reanalyze_button.click()
    qtbot.waitUntil(lambda: bool(seen_results) and dialog.worker is None, timeout=5000)
    assert not completed
    res_dlg = dialog._build_reanalysis_results_dialog(seen_results[0])
    assert "Alte Analyse behalten" in res_dlg.table.item(0, 1).text()
    assert "Analyse abgebrochen" in res_dlg.table.item(0, 4).text()
    res_dlg.deleteLater()


def test_reanalysis_blocked_when_app_busy(dialog, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QMessageBox

    _populate_dialog_with_two_tracks(dialog, tmp_path)
    dialog.table.selectRow(0)
    infos = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: infos.append(a[2]) or QMessageBox.StandardButton.Ok)
    api = SimpleNamespace(
        find_rekordbox_changes=lambda *a, **k: pytest.fail("darf bei beschaeftigter App nicht starten"),
        rekordbox_readable=lambda: True,
        reanalyze=lambda *a, **k: pytest.fail("darf bei beschaeftigter App nicht starten"),
    )
    dialog.configure_app_hooks(
        busy_reason_provider=lambda: "Analyse läuft gerade.",
        reanalysis_api=api,
    )
    dialog.rb_sync_button.click()
    dialog.reanalyze_button.click()
    assert dialog.worker is None
    assert len(infos) == 2
    assert all("Analyse läuft gerade." in text for text in infos)


def test_reanalysis_cancel_and_close_waits_for_worker(dialog, qtbot, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QMessageBox

    _, _, ReanalysisResult = _fake_reanalysis_types()
    p1, _ = _populate_dialog_with_two_tracks(dialog, tmp_path)
    dialog.table.selectRow(0)
    started = Event()
    saw_cancel = Event()

    def slow_reanalyze(paths, *, cancel, progress=None, use_rekordbox=True):
        started.set()
        if cancel.wait(5.0):
            saw_cancel.set()
        return (ReanalysisResult(paths[0], "Track A", "cancelled", None, None, "Abgebrochen"),)

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    api = SimpleNamespace(
        find_rekordbox_changes=lambda *a, **k: None,
        rekordbox_readable=lambda: True,
        reanalyze=slow_reanalyze,
    )
    dialog.configure_app_hooks(reanalysis_api=api)
    dialog.reanalyze_button.click()
    qtbot.waitUntil(started.is_set, timeout=5000)
    assert dialog.worker is not None

    # Schliessen waehrend laufendem Worker fordert Abbruch an und wartet
    dialog.reject()
    qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)
    assert saw_cancel.is_set()


def test_rb_changes_dialog_starts_unchecked_and_updates_button_count(dialog, tmp_path):
    """Punkt 1: Start mit nichts angehakt, OK-Knopf erst ab 1 Auswahl mit Anzahl aktiv."""
    from PyQt6.QtCore import Qt

    RekordboxChange, RekordboxCheck, _ = _fake_reanalysis_types()
    p1, p2 = _populate_dialog_with_two_tracks(dialog, tmp_path)
    check = RekordboxCheck(
        available=True,
        changes=(
            RekordboxChange(p1, "Track A", ("Cues",), selectable=True),
            RekordboxChange(p2, "Track B", ("In Rekordbox gelöscht",), selectable=False),
        ),
        unchanged=0,
        not_analyzed=0,
        errors=(),
        cancelled=False,
    )
    dlg = dialog._build_rb_changes_dialog(check)
    try:
        assert dlg.selected_paths() == []
        assert dlg.table.item(0, 0).checkState() == Qt.CheckState.Unchecked
        assert dlg.table.item(1, 0).checkState() == Qt.CheckState.Unchecked
        assert not dlg.ok_button.isEnabled()

        dlg.all_button.click()
        assert dlg.selected_paths() == [p1]
        assert dlg.ok_button.isEnabled()
        assert "(1)" in dlg.ok_button.text()

        dlg.none_button.click()
        assert dlg.selected_paths() == []
        assert not dlg.ok_button.isEnabled()
    finally:
        dlg.deleteLater()


def test_reanalysis_emits_completed_even_when_dialog_closing(dialog, qtbot, tmp_path, monkeypatch):
    """Punkt 2: Schliessen waehrend Lauf unterdrueckt reanalysis_completed nicht."""
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QMessageBox

    _, _, ReanalysisResult = _fake_reanalysis_types()
    p1, _ = _populate_dialog_with_two_tracks(dialog, tmp_path)
    dialog.table.selectRow(0)
    started = Event()
    release = Event()
    completed = []
    dialog.reanalysis_completed.connect(completed.append)

    def slow_reanalyze(paths, *, cancel, progress=None, use_rekordbox=True):
        started.set()
        release.wait(5.0)
        return (
            ReanalysisResult(
                paths[0], "Track A", "replaced",
                {"bpm": 128.0, "key": "8A", "genre": "Techno", "usable": True, "reason": "", "grid_source": "audio"},
                {"bpm": 128.0, "key": "8A", "genre": "Techno", "usable": True, "reason": "", "grid_source": "rekordbox"},
                "Neu gespeichert",
            ),
        )

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(dialog, "_show_reanalysis_results_dialog", lambda *a, **k: pytest.fail("Kein Modaldialog beim Schliessen"))
    api = SimpleNamespace(
        find_rekordbox_changes=lambda *a, **k: None,
        rekordbox_readable=lambda: True,
        reanalyze=slow_reanalyze,
    )
    dialog.configure_app_hooks(reanalysis_api=api)
    dialog.reanalyze_button.click()
    qtbot.waitUntil(started.is_set, timeout=5000)

    # Fenster schliessen waehrend Lauf, danach liefert Worker noch einen ersetzten Titel
    dialog.reject()
    release.set()
    qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)
    assert len(completed) == 1
    assert completed[0][0].status == "replaced"


def test_modal_question_aborts_start_if_dialog_closed_in_between(dialog, tmp_path, monkeypatch):
    """Punkt 3: Nach modaler Rueckfrage kein Start, wenn Dialog geschlossen/versteckt wurde."""
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QMessageBox

    _populate_dialog_with_two_tracks(dialog, tmp_path)
    dialog.show()
    dialog.table.selectRow(0)

    def hide_during_question(*a, **k):
        dialog.hide()
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", hide_during_question)
    api = SimpleNamespace(
        find_rekordbox_changes=lambda *a, **k: None,
        rekordbox_readable=lambda: True,
        reanalyze=lambda *a, **k: pytest.fail("Darf nach verstecktem Dialog nicht starten"),
    )
    dialog.configure_app_hooks(reanalysis_api=api)
    dialog.reanalyze_button.click()
    assert dialog.worker is None


def test_cancel_message_matches_running_operation(dialog, qtbot, tmp_path, monkeypatch):
    """Punkt 4: Abbruch-Text nennt laufenden Vorgang und Verhalten bei Neuanalyse."""
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QMessageBox

    _, _, ReanalysisResult = _fake_reanalysis_types()
    _populate_dialog_with_two_tracks(dialog, tmp_path)
    dialog.table.selectRow(0)
    started = Event()

    def slow_reanalyze(paths, *, cancel, progress=None, use_rekordbox=True):
        started.set()
        cancel.wait(5.0)
        return (ReanalysisResult(paths[0], "Track A", "cancelled", None, None, "Abgebrochen"),)

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(dialog, "_show_reanalysis_results_dialog", lambda *a, **k: None)
    api = SimpleNamespace(
        find_rekordbox_changes=lambda *a, **k: None,
        rekordbox_readable=lambda: True,
        reanalyze=slow_reanalyze,
    )
    dialog.configure_app_hooks(reanalysis_api=api)
    dialog.reanalyze_button.click()
    qtbot.waitUntil(started.is_set, timeout=5000)

    dialog._cancel_scan()
    cancel_text = dialog.status_label.text()
    assert "Neuanalyse" in cancel_text
    assert "Inventar" not in cancel_text
    assert "bleiben" in cancel_text and "unverändert" in cancel_text
    qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)


def test_reanalysis_worker_exception_reports_unconfirmed_not_kept(dialog, qtbot, tmp_path):
    """Punkt 5: Ausnahme im Worker behauptet kein 'kept', sondern 'Nicht bestaetigt'."""
    from hpg_core.collection_jobs import CollectionReanalysisWorker

    p1 = str(tmp_path / "boom.mp3")
    seen = []

    def boom(*a, **k):
        raise RuntimeError("Platte voll")

    worker = CollectionReanalysisWorker((p1,), reanalyze_fn=boom, use_rekordbox=True)
    worker.reanalysis_done.connect(seen.append)
    with qtbot.waitSignal(worker.finished, timeout=5000):
        worker.start()
    qtbot.waitUntil(lambda: bool(seen), timeout=5000)
    res = seen[0][0]
    assert res.status != "kept"
    assert "Nicht bestätigt" in res.message
    assert "Platte voll" in res.message
    assert "bitte prüfen" in res.message

    res_dlg = dialog._build_reanalysis_results_dialog(seen[0])
    try:
        assert "Nicht bestätigt" in res_dlg.table.item(0, 1).text()
        assert "Alte Analyse behalten" not in res_dlg.table.item(0, 1).text()
    finally:
        res_dlg.deleteLater()


def test_disabled_reanalysis_buttons_explain_required_action_in_tooltip(dialog, tmp_path):
    """Punkt 6: Graue Knoepfe erklaeren per Tooltip, was zuerst zu tun ist."""
    assert not dialog.rb_sync_button.isEnabled()
    assert not dialog.reanalyze_button.isEnabled()
    assert "Inventar" in dialog.rb_sync_button.toolTip()
    assert "Tabelle markieren" in dialog.reanalyze_button.toolTip()

    _populate_dialog_with_two_tracks(dialog, tmp_path)
    assert dialog.rb_sync_button.isEnabled()
    assert not dialog.reanalyze_button.isEnabled()
    assert "Tabelle markieren" in dialog.reanalyze_button.toolTip()


def _setup_real_sqlite_e2e(dialog, tmp_path, monkeypatch):
    """Baut 2 echte WAV-Dateien und einen isolierten SQLite-Cache ohne Attrappe fuer reanalysis.py."""
    import wave
    import numpy as np
    from hpg_core import caching
    from hpg_core.ai_models import cue_service
    from hpg_core.collection_index import CollectionEntry, CollectionIndex
    from hpg_core.models import Track

    producer = "a" * 64
    monkeypatch.setattr(caching, "CACHE_FILE", str(tmp_path / "cache.db"))
    monkeypatch.setattr(caching, "LOCK_FILE", str(tmp_path / "cache.lock"))
    monkeypatch.setenv("HPG_MIX_ANALYSER_DB", str(tmp_path / "no_mix.db"))
    monkeypatch.setenv("HPG_DISABLE_REKORDBOX", "1")
    monkeypatch.setattr(cue_service, "core_fingerprint", lambda: producer)
    caching.init_cache()

    music_dir = tmp_path / "music"
    music_dir.mkdir(exist_ok=True)
    sig = f"|neural:{producer}"

    def write_wav(path, freq):
        samples = (np.sin(np.arange(8000) * 2 * np.pi * freq / 8000) * 4000).astype("<i2")
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(8000)
            handle.writeframes(samples.tobytes())

    def make_cached_track(path, title, bpm, *, fresh=False):
        tr = Track(
            filePath=str(path),
            fileName=path.name,
            title=title,
            artist="Artist",
            bpm=bpm,
            keyNote="A",
            keyMode="Minor",
            camelotCode="8A",
            genre="Techno",
            detected_genre="Techno",
            duration=240.0,
            analysis_mode="librosa_full_or_tail",
            rekordbox_signature=sig,
        )
        if fresh:
            tr.analysis_origin = "fresh"
            tr._analysis_cacheable = True
            tr._analysis_cache_key = caching.generate_cache_key(str(path), sig)
        return tr

    p_a = music_dir / "track_a.wav"
    p_b = music_dir / "track_b.wav"
    write_wav(p_a, 440)
    write_wav(p_b, 550)

    old_a = make_cached_track(p_a, "Track A", 124.0)
    old_b = make_cached_track(p_b, "Track B", 125.0)
    key_a = caching.generate_cache_key(str(p_a), sig)
    key_b = caching.generate_cache_key(str(p_b), sig)
    assert caching.cache_track(key_a, old_a)
    assert caching.cache_track(key_b, old_b)

    st_a, st_b = p_a.stat(), p_b.stat()
    index = CollectionIndex(
        (str(music_dir),),
        (
            CollectionEntry(str(p_a), st_a.st_size, st_a.st_mtime_ns, "unchanged"),
            CollectionEntry(str(p_b), st_b.st_size, st_b.st_mtime_ns, "unchanged"),
        ),
    )
    dialog.roots_list.clear()
    dialog.roots_list.addItem(str(music_dir))
    worker = CollectionIndexWorker(previous=index)
    dialog.worker = worker
    dialog._on_scan_done(index, source_worker=worker)
    dialog.worker = None
    dialog._set_busy(False)
    return music_dir, p_a, p_b, key_a, key_b, make_cached_track


def test_e2e_reanalyze_click_to_sqlite_and_folder_preview(dialog, qtbot, tmp_path, monkeypatch):
    """Punkt 8: Durchstich ohne Attrappe (Klick -> Worker -> echtes reanalysis.py -> SQLite -> Anzeige)."""
    import sqlite3
    from contextlib import closing
    from PyQt6.QtWidgets import QMessageBox
    from hpg_core import analysis, caching, reanalysis

    music_dir, p_a, p_b, _key_a, key_b, make_track = _setup_real_sqlite_e2e(dialog, tmp_path, monkeypatch)
    with closing(sqlite3.connect(caching.CACHE_FILE)) as db:
        raw_b_before = db.execute("SELECT data FROM cache WHERE key = ?", (key_b,)).fetchone()[0]

    def fake_analyze_files(self, paths, *, cache_policy="reuse", use_rekordbox=True,
                           result_callback=None, cancel_callback=None, **_kwargs):
        assert cache_policy == "fresh"
        assert use_rekordbox is False
        out = []
        for path in paths:
            new_tr = make_track(tmp_path / "music" / os.path.basename(path), "Track A Neu", 130.0, fresh=True)
            out.append(new_tr)
            if result_callback:
                result_callback(path, new_tr, "[OK]")
        return out

    monkeypatch.setattr(reanalysis.ParallelAnalyzer, "analyze_files", fake_analyze_files)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Yes)
    seen_results = []
    monkeypatch.setattr(dialog, "_show_reanalysis_results_dialog", lambda res: seen_results.append(res))
    completed = []
    dialog.reanalysis_completed.connect(completed.append)

    # Nur Track A markieren und klicken -> keine Attrappe der reanalysis-Schnittstelle!
    dialog.table.selectRow(0)
    dialog.reanalyze_button.click()
    qtbot.waitUntil(lambda: bool(seen_results) and dialog.worker is None, timeout=5000)

    assert len(seen_results[0]) == 1
    assert seen_results[0][0].status == "replaced"
    assert seen_results[0][0].before["bpm"] == 124.0
    assert seen_results[0][0].after["bpm"] == 130.0
    assert len(completed) == 1

    # Nach Erfolg liefern analyze_track (reuse, only) und cached_folder_tracks die NEUE Analyse.
    assert analysis.analyze_track(str(p_a), cache_policy="reuse").bpm == 130.0
    assert analysis.analyze_track(str(p_a), cache_policy="only").bpm == 130.0
    preview = {os.path.basename(t.filePath): t.bpm for t in caching.cached_folder_tracks(str(music_dir))}
    assert preview == {"track_a.wav": 130.0, "track_b.wav": 125.0}

    # Nicht gewaehlter Titel bleibt bytegleich in SQLite.
    with closing(sqlite3.connect(caching.CACHE_FILE)) as db:
        raw_b_after = db.execute("SELECT data FROM cache WHERE key = ?", (key_b,)).fetchone()[0]
    assert raw_b_after == raw_b_before


def test_e2e_reanalyze_cancel_mid_run_keeps_second_track(dialog, qtbot, tmp_path, monkeypatch):
    """Punkt 8: Abbruch mitten im Lauf behaelt ersten ersetzten Titel und laesst zweiten unveraendert."""
    from PyQt6.QtWidgets import QMessageBox
    from hpg_core import analysis, reanalysis

    _music_dir, p_a, p_b, _key_a, _key_b, make_track = _setup_real_sqlite_e2e(dialog, tmp_path, monkeypatch)
    first_done = Event()
    allow_second = Event()

    def fake_analyze_files(self, paths, *, result_callback=None, cancel_callback=None, **_kwargs):
        out = []
        for idx, path in enumerate(paths):
            if idx == 1:
                allow_second.wait(5.0)
                if cancel_callback and cancel_callback():
                    break
            new_tr = make_track(tmp_path / "music" / os.path.basename(path), f"Neu {idx}", 130.0 + idx, fresh=True)
            out.append(new_tr)
            if result_callback:
                result_callback(path, new_tr, "[OK]")
            if idx == 0:
                first_done.set()
        return out

    monkeypatch.setattr(reanalysis.ParallelAnalyzer, "analyze_files", fake_analyze_files)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Yes)
    seen_results = []
    monkeypatch.setattr(dialog, "_show_reanalysis_results_dialog", lambda res: seen_results.append(res))

    dialog.table.selectAll()
    dialog.reanalyze_button.click()
    qtbot.waitUntil(first_done.is_set, timeout=5000)

    # Abbruch mitten im Lauf
    dialog._cancel_scan()
    allow_second.set()
    qtbot.waitUntil(lambda: bool(seen_results) and dialog.worker is None, timeout=5000)

    by_path = {r.path: r for r in seen_results[0]}
    assert by_path[str(p_a)].status == "replaced"
    assert by_path[str(p_b)].status == "cancelled"
    assert analysis.analyze_track(str(p_a), cache_policy="only").bpm == 130.0
    assert analysis.analyze_track(str(p_b), cache_policy="only").bpm == 125.0


def test_e2e_reanalyze_close_dialog_mid_run_saves_and_emits(dialog, qtbot, tmp_path, monkeypatch):
    """Punkt 8: Fensterschliessen mitten im Lauf wartet auf Worker, speichert fertigen Titel und emittiert Signal."""
    from PyQt6.QtWidgets import QMessageBox
    from hpg_core import analysis, reanalysis

    _music_dir, p_a, p_b, _key_a, _key_b, make_track = _setup_real_sqlite_e2e(dialog, tmp_path, monkeypatch)
    first_done = Event()
    allow_second = Event()

    def fake_analyze_files(self, paths, *, result_callback=None, cancel_callback=None, **_kwargs):
        out = []
        for idx, path in enumerate(paths):
            if idx == 1:
                allow_second.wait(5.0)
                if cancel_callback and cancel_callback():
                    break
            new_tr = make_track(tmp_path / "music" / os.path.basename(path), f"Neu {idx}", 132.0 + idx, fresh=True)
            out.append(new_tr)
            if result_callback:
                result_callback(path, new_tr, "[OK]")
            if idx == 0:
                first_done.set()
        return out

    monkeypatch.setattr(reanalysis.ParallelAnalyzer, "analyze_files", fake_analyze_files)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(dialog, "_show_reanalysis_results_dialog", lambda *a, **k: pytest.fail("Kein Modaldialog beim Schliessen"))
    completed = []
    dialog.reanalysis_completed.connect(completed.append)

    dialog.table.selectAll()
    dialog.reanalyze_button.click()
    qtbot.waitUntil(first_done.is_set, timeout=5000)

    # Fenster mitten im Lauf schliessen
    dialog.reject()
    allow_second.set()
    qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)

    assert len(completed) == 1
    assert any(r.path == str(p_a) and r.status == "replaced" for r in completed[0])
    assert analysis.analyze_track(str(p_a), cache_policy="only").bpm == 132.0
    assert analysis.analyze_track(str(p_b), cache_policy="only").bpm == 125.0


def test_inventory_reload_clears_row_selection_to_prevent_wrong_track(dialog, tmp_path):
    """Punkt 5: Nach neuem Inventar darf alte Zeilennummer nicht auf anderen Titel uebergehen."""
    from hpg_core.collection_index import CollectionEntry, CollectionIndex

    root = tmp_path / "music"
    root.mkdir(exist_ok=True)
    p_a = str(root / "a_first.mp3")
    p_b = str(root / "b_second.mp3")

    idx1 = CollectionIndex((str(root),), (CollectionEntry(p_b, 100, 1000, "unchanged"),))
    dialog.roots_list.addItem(str(root))
    w1 = CollectionIndexWorker(previous=idx1)
    dialog.worker = w1
    dialog._on_scan_done(idx1, source_worker=w1)
    dialog.worker = None
    dialog._set_busy(False)

    dialog.table.selectRow(0)
    assert dialog._selected_table_paths() == [p_b]

    # Neues Inventar sortiert p_a vor p_b -> Zeile 0 waere sonst ploetzlich p_a!
    idx2 = CollectionIndex(
        (str(root),),
        (
            CollectionEntry(p_a, 100, 1000, "new"),
            CollectionEntry(p_b, 100, 1000, "unchanged"),
        ),
    )
    w2 = CollectionIndexWorker(previous=idx2)
    dialog.worker = w2
    dialog._on_scan_done(idx2, source_worker=w2)
    dialog.worker = None
    dialog._set_busy(False)

    assert p_a not in dialog._selected_table_paths()
    assert dialog._selected_table_paths() == []
    assert not dialog.reanalyze_button.isEnabled()


def test_rb_sync_shows_changes_even_with_individual_errors(dialog, qtbot, tmp_path, monkeypatch):
    """Punkt 6: Einzelne Fehlertitel verwerfen gefundene Aenderungen nicht."""
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QMessageBox

    RekordboxChange, RekordboxCheck, _ = _fake_reanalysis_types()
    p1, _ = _populate_dialog_with_two_tracks(dialog, tmp_path)
    shown_checks = []

    def inspect_choose(check):
        dlg = dialog._build_rb_changes_dialog(check)
        shown_checks.append((dlg.table.rowCount(), dlg.info_label.text()))
        dlg.deleteLater()
        return []

    monkeypatch.setattr(dialog, "_choose_rb_changes", inspect_choose)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: pytest.fail("Darf Aenderungen nicht wegen Einzelfehlern verwerfen"))
    api = SimpleNamespace(
        find_rekordbox_changes=lambda paths, *, cancel, progress=None: RekordboxCheck(
            available=True,
            changes=(RekordboxChange(p1, "Track A", ("Cues",), selectable=True),),
            unchanged=0,
            not_analyzed=0,
            errors=("kaputt1.mp3 konnte nicht verglichen werden.", "kaputt2.mp3 konnte nicht verglichen werden."),
            cancelled=False,
        ),
        rekordbox_readable=lambda: True,
        reanalyze=lambda *a, **k: (),
    )
    dialog.configure_app_hooks(reanalysis_api=api)
    dialog.rb_sync_button.click()
    qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)

    assert len(shown_checks) == 1
    assert shown_checks[0][0] == 1
    assert "2" in shown_checks[0][1]
    assert "kaputt1.mp3" in shown_checks[0][1]


def test_reanalysis_passes_confirmed_use_rekordbox_flag(dialog, qtbot, tmp_path, monkeypatch):
    """Punkt 7: Bestaetigte Quelle (mit/ohne Rekordbox) wird als use_rekordbox weitergereicht."""
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QMessageBox

    _, _, ReanalysisResult = _fake_reanalysis_types()
    p1, _ = _populate_dialog_with_two_tracks(dialog, tmp_path)
    dialog.table.selectRow(0)
    seen_flags = []

    def fake_reanalyze(paths, *, cancel, progress=None, use_rekordbox):
        seen_flags.append(use_rekordbox)
        return (ReanalysisResult(paths[0], "Track A", "kept", None, None, "Test"),)

    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(dialog, "_show_reanalysis_results_dialog", lambda *a, **k: None)

    for readable in (True, False):
        api = SimpleNamespace(
            find_rekordbox_changes=lambda *a, **k: None,
            rekordbox_readable=lambda r=readable: r,
            reanalyze=fake_reanalyze,
        )
        dialog.configure_app_hooks(reanalysis_api=api)
        dialog.reanalyze_button.click()
        qtbot.waitUntil(lambda: dialog.worker is None and len(seen_flags) == (1 if readable else 2), timeout=5000)

    assert seen_flags == [True, False]


def test_busy_follow_up_reanalysis_reenables_dialog_buttons(dialog, qtbot, tmp_path, monkeypatch):
    """Punkt 8: Scheitert Folgestart an beschaeftigter App, werden Knoepfe wieder frei."""
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QMessageBox

    RekordboxChange, RekordboxCheck, _ = _fake_reanalysis_types()
    p1, _ = _populate_dialog_with_two_tracks(dialog, tmp_path)
    busy_state = {"reason": None}

    def choose_and_become_busy(check):
        busy_state["reason"] = "Playlist-Suche läuft gerade."
        return [p1]

    monkeypatch.setattr(dialog, "_choose_rb_changes", choose_and_become_busy)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: QMessageBox.StandardButton.Ok)

    api = SimpleNamespace(
        find_rekordbox_changes=lambda paths, *, cancel, progress=None: RekordboxCheck(
            available=True,
            changes=(RekordboxChange(p1, "Track A", ("Cues",), selectable=True),),
            unchanged=0,
            not_analyzed=0,
            errors=(),
            cancelled=False,
        ),
        rekordbox_readable=lambda: True,
        reanalyze=lambda *a, **k: pytest.fail("Darf bei beschaeftigter App nicht starten"),
    )
    dialog.configure_app_hooks(
        busy_reason_provider=lambda: busy_state["reason"],
        reanalysis_api=api,
    )
    dialog.rb_sync_button.click()
    qtbot.waitUntil(lambda: dialog.worker is None, timeout=5000)

    assert dialog.rb_sync_button.isEnabled()
    assert dialog.start_button.isEnabled()
    assert not dialog.cancel_button.isEnabled()


def test_rb_changes_select_all_counts_once_not_quadratic(dialog, tmp_path):
    """Punkt 9: Alle waehlbaren mit vielen Zeilen zaehlt einmal statt je Zeile O(N^2)."""
    RekordboxChange, RekordboxCheck, _ = _fake_reanalysis_types()
    changes = tuple(
        RekordboxChange(str(tmp_path / f"t_{i:04d}.mp3"), f"Track {i}", ("Cues",), selectable=True)
        for i in range(400)
    )
    check = RekordboxCheck(True, changes, 0, 0, (), False)
    dlg = dialog._build_rb_changes_dialog(check)
    try:
        item_changed_hits = []
        dlg.table.itemChanged.connect(lambda _item: item_changed_hits.append(1))
        dlg.all_button.click()
        assert len(dlg.selected_paths()) == 400
        assert "(400)" in dlg.ok_button.text()
        assert len(item_changed_hits) == 0

        dlg.none_button.click()
        assert len(dlg.selected_paths()) == 0
        assert not dlg.ok_button.isEnabled()
        assert len(item_changed_hits) == 0
    finally:
        dlg.deleteLater()


def test_reanalysis_results_dialog_sets_tooltips_and_names_playlist_generieren(dialog):
    """Punkte 10 & 11: Alle Zellen haben Volltext-Tooltip und Hinweis nennt 'Playlist generieren'."""
    _, _, ReanalysisResult = _fake_reanalysis_types()
    dialog.configure_app_hooks(has_open_playlist_provider=lambda: True)
    res = ReanalysisResult(
        path="D:/Musik/lang.mp3",
        title="Sehr langer Titelname",
        status="replaced",
        before={"bpm": 128.0, "key": "8A", "genre": "Techno", "usable": True, "reason": None, "grid_source": "rekordbox"},
        after={"bpm": 128.0, "key": "8A", "genre": "Techno", "usable": False, "reason": "Takt sehr unsicher", "grid_source": "audio"},
        message="Neue Analyse gespeichert.",
    )
    dlg = dialog._build_reanalysis_results_dialog((res,))
    try:
        for col in range(1, 5):
            item = dlg.table.item(0, col)
            assert item.toolTip() == item.text()
        assert "Playlist generieren" in dlg.playlist_hint.text()
    finally:
        dlg.deleteLater()


def test_reanalysis_without_prior_analysis_never_says_alte_analyse_behalten(dialog):
    """Nachtrag Punkt 3: Bei before=None neutral 'Nicht gespeichert' statt 'Alte Analyse behalten'."""
    _, _, ReanalysisResult = _fake_reanalysis_types()
    res_kept = ReanalysisResult(
        path="D:/Musik/neu.mp3",
        title="Neuer Titel",
        status="kept",
        before=None,
        after=None,
        message="Analyse fehlgeschlagen.",
    )
    res_cancel = ReanalysisResult(
        path="D:/Musik/neu2.mp3",
        title="Neuer Titel 2",
        status="cancelled",
        before=None,
        after=None,
        message="Abgebrochen.",
    )
    dlg = dialog._build_reanalysis_results_dialog((res_kept, res_cancel))
    try:
        assert "alte analyse behalten" not in dlg.summary_label.text().lower()
        assert "1 nicht gespeichert" in dlg.summary_label.text().lower()
        assert dlg.table.item(0, 1).text() == "Nicht gespeichert"
        assert "alt" not in dlg.table.item(0, 3).text().lower()
        assert dlg.table.item(1, 1).text() == "Abgebrochen"
        assert "alt" not in dlg.table.item(1, 3).text().lower()
    finally:
        dlg.deleteLater()
