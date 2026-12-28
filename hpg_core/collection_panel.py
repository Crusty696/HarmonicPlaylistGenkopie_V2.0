"""Inventardialog ohne Audioanalyse; Rekordbox nur im geschuetzten Worker lesen."""

import os

from PyQt6 import sip
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFileDialog, QHBoxLayout, QLabel,
    QListWidget, QMessageBox, QPushButton, QSpinBox, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)

from . import caching
from .collection_jobs import (
    CollectionIndexWorker, CollectionRekordboxWorker, CollectionMappingStateWorker,
    CollectionRekordboxCheckWorker, CollectionReanalysisWorker,
    cancel_worker, mapping_index_binding,
)


_STATUS_LABELS = {"new": "Neu", "unchanged": "Unverändert",
                  "changed": "Geändert", "missing": "Fehlend"}


class CollectionDialog(QDialog):
    training_requested = pyqtSignal(object)
    reanalysis_completed = pyqtSignal(object)

    def __init__(self, parent=None, *, busy_reason_provider=None,
                 has_open_playlist_provider=None, reanalysis_api=None):
        super().__init__(parent)
        self.worker = None
        self.index = None
        self.mapping = None
        self.mapping_provenance = None
        self.mapping_observed_at_ns = None
        self._mapping_binding = None
        self._mapping_version = 0
        self._updating_roots = False
        self._pending_exit = None
        self._busy_reason_provider = busy_reason_provider
        self._has_open_playlist_provider = has_open_playlist_provider
        self._reanalysis_api = reanalysis_api
        self.setWindowTitle("Sammlungsinventar")
        self.resize(900, 600)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Musikordner – Inventar prüft nur Pfad, Größe und Änderungszeit. Keine Audioanalyse."))
        self.roots_list = QListWidget()
        self.roots_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        layout.addWidget(self.roots_list)
        controls = QHBoxLayout()
        self.add_button = QPushButton("Ordner hinzufügen")
        self.remove_button = QPushButton("Auswahl entfernen")
        self.start_button = QPushButton("Inventar prüfen")
        self.load_button = QPushButton("Letztes Inventar laden")
        self.mapping_button = QPushButton("Rekordbox zuordnen")
        self.mapping_button.setEnabled(False)
        self.mapping_button.setToolTip(
            "Konfigurierte Rekordbox-Quelle geschützt lesen und dem Inventar zuordnen. "
            "Keine Audioanalyse und keine Änderung an Musik oder Rekordbox."
        )
        self.save_mapping_button = QPushButton("Zuordnung speichern")
        self.load_mapping_button = QPushButton("Gespeicherte Zuordnung laden")
        self.save_mapping_button.setEnabled(False)
        self.load_mapping_button.setEnabled(False)
        self.cancel_button = QPushButton("Abbrechen")
        self.cancel_button.setEnabled(False)
        for button in (self.add_button, self.remove_button, self.load_button, self.start_button,
                       self.mapping_button, self.save_mapping_button, self.load_mapping_button, self.cancel_button):
            controls.addWidget(button)
        layout.addLayout(controls)
        reanalysis_row = QHBoxLayout()
        self.rb_sync_button = QPushButton("Mit Rekordbox abgleichen")
        self.rb_sync_button.setEnabled(False)
        self.rb_sync_button.setToolTip(
            "Prüft gespeicherte Titel auf Änderungen in Rekordbox. "
            "Du wählst danach aus, welche Titel neu analysiert werden."
        )
        self.reanalyze_button = QPushButton("Neu analysieren")
        self.reanalyze_button.setEnabled(False)
        self.reanalyze_button.setToolTip(
            "Analysiert die in der Tabelle markierten Titel neu, auch ohne Rekordbox. "
            "Nicht markierte Titel bleiben unverändert."
        )
        reanalysis_row.addWidget(self.rb_sync_button)
        reanalysis_row.addWidget(self.reanalyze_button)
        reanalysis_row.addStretch()
        layout.addLayout(reanalysis_row)
        training = QHBoxLayout()
        self.track_count_box = QSpinBox()
        self.track_count_box.setRange(2, 1000)
        self.track_count_box.setValue(20)
        self.track_count_box.setToolTip("Anzahl Originaltracks für die Analyse-Kohorte; höchstens 1000 pro Durchgang.")
        self.pair_count_box = QSpinBox()
        self.pair_count_box.setRange(1, 1000)
        self.pair_count_box.setValue(10)
        self.pair_count_box.setToolTip("Gewünschte Obergrenze für Hörtestpaare, unabhängig von der Trackanzahl.")
        self.seed_box = QSpinBox()
        self.seed_box.setRange(-2147483647, 2147483647)
        self.seed_box.setValue(20260820)
        self.seed_box.setToolTip("Gleicher Seed mit gleichem Inventar wählt dieselbe Kohorte.")
        self.training_mode_box = QComboBox()
        self.training_mode_box.addItem("Kandidaten vergleichen", "kandidaten")
        self.training_mode_box.addItem("Einzelne Übergänge", "einzel")
        self.training_button = QPushButton("Hörtest aus Sammlung erstellen")
        self.training_button.setEnabled(False)
        self.training_button.setToolTip("Aus dem geprüften Inventar Tracks auswählen, analysieren und danach einen privaten Hörtest-Satz vorbereiten. Originalmusik bleibt am Quellort.")
        for label, widget in (("Tracks", self.track_count_box), ("Paare", self.pair_count_box),
                              ("Seed", self.seed_box), ("Satztyp", self.training_mode_box)):
            training.addWidget(QLabel(label))
            training.addWidget(widget)
        training.addWidget(self.training_button)
        layout.addLayout(training)
        self.table = QTableWidget(0, 11)
        self.table.setHorizontalHeaderLabels([
            "Dateipfad", "Größe (Bytes)", "Änderungszeit (ns)", "Inventarstatus",
            "Rekordbox-Zuordnung", "BPM vorhanden", "Key vorhanden", "Beatgrid-Punkte",
            "Phrasen", "Quellsignatur", "Detailstatus",
        ])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setColumnWidth(0, 500)
        layout.addWidget(self.table)
        self.status_label = QLabel("Inventar noch nicht geprüft. Keine Aussage über Analysequalität.")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.mapping_label = QLabel("Rekordbox-Zuordnung nicht geprüft. Keine Audioanalyse.")
        self.mapping_label.setWordWrap(True)
        layout.addWidget(self.mapping_label)
        close_button = QPushButton("Schließen")
        close_button.clicked.connect(self.reject)
        layout.addWidget(close_button)
        self.add_button.clicked.connect(self._add_root)
        self.remove_button.clicked.connect(self._remove_roots)
        self.start_button.clicked.connect(self._start_scan)
        self.load_button.clicked.connect(self._load_saved)
        self.mapping_button.clicked.connect(self._start_mapping)
        self.save_mapping_button.clicked.connect(self._save_mapping)
        self.load_mapping_button.clicked.connect(self._load_mapping)
        self.cancel_button.clicked.connect(self._cancel_scan)
        self.training_button.clicked.connect(self._request_training)
        self.rb_sync_button.clicked.connect(self._start_rb_sync)
        self.reanalyze_button.clicked.connect(self._start_selected_reanalysis)
        self.table.itemSelectionChanged.connect(self._update_reanalysis_buttons)
        self._update_reanalysis_buttons()
        model = self.roots_list.model()
        for signal in (model.rowsInserted, model.rowsRemoved, model.rowsMoved, model.dataChanged, model.modelReset):
            signal.connect(self._on_roots_changed)

    def _add_root(self):
        if self.worker is not None:
            return
        selected = QFileDialog.getExistingDirectory(self, "Musikordner hinzufügen")
        if not selected:
            return
        root = os.path.abspath(os.path.normpath(selected))
        existing = {os.path.normcase(self.roots_list.item(i).text())
                    for i in range(self.roots_list.count())}
        if os.path.normcase(root) not in existing:
            self.roots_list.addItem(root)
            self._invalidate_mapping()

    def _remove_roots(self):
        if self.worker is not None:
            return
        for item in self.roots_list.selectedItems():
            self.roots_list.takeItem(self.roots_list.row(item))

    def _mapping_ready(self):
        roots = {os.path.normcase(self.roots_list.item(i).text()) for i in range(self.roots_list.count())}
        return bool(self.index is not None and not self.index.errors and not self.index.cancelled
                    and roots == {os.path.normcase(root) for root in self.index.roots})

    def _current_mapping_binding(self):
        if not self._mapping_ready():
            return None
        return mapping_index_binding(self.index, caching.CACHE_VERSION)

    def _map_matches_index(self, mapping):
        return bool(self._mapping_ready() and mapping is not None
                    and mapping.cache_version == caching.CACHE_VERSION
                    and tuple(mapping.roots) == tuple(self.index.roots)
                    and tuple((row.path, row.inventory_size, row.inventory_mtime_ns, tuple(row.source_roots))
                              for row in mapping.rows) ==
                    tuple((entry.path, entry.size, entry.mtime_ns,
                           tuple(root for root in self.index.roots if self._contains(root, entry.path)))
                          for entry in self.index.entries))

    @staticmethod
    def _contains(root, path):
        try:
            return os.path.commonpath((os.path.normcase(root), os.path.normcase(path))) == os.path.normcase(root)
        except ValueError:
            return False

    def _fresh_mapping_ready(self):
        return bool(self.mapping_provenance == "observed_in_session"
                    and self.mapping is not None and self.mapping.valid
                    and not self.mapping.cancelled and not self.mapping.errors
                    and type(self.mapping_observed_at_ns) is int and self.mapping_observed_at_ns >= 0
                    and self._mapping_binding == self._current_mapping_binding()
                    and self._map_matches_index(self.mapping))

    def _mapping_value_binding(self):
        # Listen in manuell konstruierten Dataclasses nur als RAM-Werte binden.
        mapping = self.mapping
        if mapping is None:
            return None
        return (tuple(mapping.roots), mapping.cache_version, mapping.source_db_path,
                mapping.valid, mapping.cancelled, tuple(mapping.errors),
                tuple((row.path, tuple(row.source_roots), row.inventory_size, row.inventory_mtime_ns,
                       row.match_status, row.bpm_present, row.key_present, row.beatgrid_count,
                       row.phrases_count, row.source_signature, tuple(row.errors)) for row in mapping.rows))

    def _on_roots_changed(self, *_):
        if not self._updating_roots:
            self._invalidate_mapping()

    def _invalidate_mapping(self):
        self._mapping_version += 1
        self.mapping = None
        self.mapping_provenance = None
        self.mapping_observed_at_ns = None
        self._mapping_binding = None
        if getattr(self.worker, "mode", None) in ("mapping", "mapping_save", "mapping_load"):
            cancel_worker(self.worker)
        self.mapping_label.setText("Rekordbox-Zuordnung nicht geprüft. Vorheriger Stand nicht aktuell bestätigt.")
        for row in range(self.table.rowCount()):
            for column in range(4, self.table.columnCount()):
                self.table.setItem(row, column, QTableWidgetItem(""))
        self.mapping_button.setEnabled(self.worker is None and self._mapping_ready())
        self.save_mapping_button.setEnabled(False)
        self.load_mapping_button.setEnabled(self.worker is None and self._mapping_ready())
        self.training_button.setEnabled(self.worker is None and self._mapping_ready())
        self._update_reanalysis_buttons()

    def _request_training(self):
        if self.worker is not None or not self._mapping_ready():
            self.status_label.setText("Zuerst ein vollständiges passendes Inventar prüfen oder laden.")
            return
        # Der Empfänger puffert nur den unveränderlichen Auftrag. Analyse erst nach exec().
        from .hearing_jobs import frozen_cohort_index

        try:
            index = frozen_cohort_index(self.index)
        except (ValueError, TypeError, AttributeError) as exc:
            self.status_label.setText(f"Inventar für Hörtest ungeeignet: {exc}")
            return
        request = (index, self.track_count_box.value(), self.pair_count_box.value(),
                   self.seed_box.value(), self.training_mode_box.currentData())
        self.training_requested.emit(request)
        self.accept()

    def _set_busy(self, busy):
        for button in (self.add_button, self.remove_button, self.load_button, self.start_button):
            button.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)
        self.mapping_button.setEnabled(not busy and self._mapping_ready())
        self.save_mapping_button.setEnabled(not busy and self._fresh_mapping_ready())
        self.load_mapping_button.setEnabled(not busy and self._mapping_ready())
        self.training_button.setEnabled(not busy and self._mapping_ready())
        self._update_reanalysis_buttons()

    def configure_app_hooks(self, *, busy_reason_provider=None,
                            has_open_playlist_provider=None, reanalysis_api=None):
        """Verbindet Hauptfenster-Pruefungen und optionale Schnittstellen-Attrappe."""
        if busy_reason_provider is not None:
            self._busy_reason_provider = busy_reason_provider
        if has_open_playlist_provider is not None:
            self._has_open_playlist_provider = has_open_playlist_provider
        if reanalysis_api is not None:
            self._reanalysis_api = reanalysis_api

    def _get_reanalysis_api(self):
        if self._reanalysis_api is not None:
            return self._reanalysis_api
        from . import reanalysis
        return reanalysis

    def _selected_table_paths(self) -> list[str]:
        seen = set()
        paths = []
        selection = self.table.selectionModel()
        if selection is None:
            return paths
        for model_index in sorted(selection.selectedRows(), key=lambda idx: idx.row()):
            item = self.table.item(model_index.row(), 0)
            path = item.text().strip() if item is not None else ""
            if path and path not in seen:
                seen.add(path)
                paths.append(path)
        return paths

    def _update_reanalysis_buttons(self):
        idle = self.worker is None
        has_entries = bool(self._mapping_ready() and self.index is not None and self.index.entries)
        has_selection = bool(self._selected_table_paths())
        self.rb_sync_button.setEnabled(idle and has_entries)
        if not idle:
            self.rb_sync_button.setToolTip("Bitte warten, bis der laufende Vorgang beendet ist.")
        elif not has_entries:
            self.rb_sync_button.setToolTip(
                "Zuerst Inventar prüfen oder laden, danach kannst du gespeicherte Titel mit Rekordbox abgleichen."
            )
        else:
            self.rb_sync_button.setToolTip(
                "Prüft gespeicherte Titel auf Änderungen in Rekordbox. "
                "Du wählst danach aus, welche Titel neu analysiert werden."
            )
        self.reanalyze_button.setEnabled(idle and has_selection)
        if not idle:
            self.reanalyze_button.setToolTip("Bitte warten, bis der laufende Vorgang beendet ist.")
        elif not has_selection:
            self.reanalyze_button.setToolTip(
                "Zuerst Titel in der Tabelle markieren, um sie neu zu analysieren."
            )
        else:
            self.reanalyze_button.setToolTip(
                "Analysiert die in der Tabelle markierten Titel neu, auch ohne Rekordbox. "
                "Nicht markierte Titel bleiben unverändert."
            )

    def _dialog_alive_after_modal(self, was_visible: bool) -> bool:
        if sip.isdeleted(self) or self._pending_exit is not None:
            return False
        if was_visible and not self.isVisible():
            return False
        return True

    def _check_app_busy_reason(self) -> str | None:
        if callable(self._busy_reason_provider):
            reason = self._busy_reason_provider()
            if reason:
                self.status_label.setText(str(reason))
                QMessageBox.information(self, "Vorgang läuft bereits", str(reason))
                return str(reason)
        return None

    def _has_open_playlist(self) -> bool:
        return bool(callable(self._has_open_playlist_provider) and self._has_open_playlist_provider())

    def _start_rb_sync(self):
        if self.worker is not None or not self._mapping_ready() or not self.index.entries:
            return
        if self._check_app_busy_reason():
            return
        paths = tuple(entry.path for entry in self.index.entries if entry.status != "missing")
        if not paths:
            self.status_label.setText("Keine vorhandenen Titel im Inventar zum Abgleichen.")
            return
        api = self._get_reanalysis_api()
        worker = CollectionRekordboxCheckWorker(paths, check_fn=api.find_rekordbox_changes)
        self._launch_worker(worker, f"Rekordbox-Abgleich: 0 von {len(paths)} …")

    def _start_selected_reanalysis(self):
        if self.worker is not None:
            return
        if self._check_app_busy_reason():
            return
        paths = self._selected_table_paths()
        if not paths:
            self.status_label.setText("Bitte zuerst mindestens einen Titel in der Tabelle markieren.")
            return
        api = self._get_reanalysis_api()
        count = len(paths)
        label = "1 markierten Titel" if count == 1 else f"{count} markierte Titel"
        was_visible = self.isVisible()
        use_rekordbox = bool(api.rekordbox_readable())
        if not use_rekordbox:
            answer = QMessageBox.warning(
                self,
                "Rekordbox nicht lesbar",
                f"Rekordbox ist gerade gesperrt oder nicht lesbar. Es wird ohne Rekordbox-Daten "
                f"neu gerechnet; das Ergebnis kann schlechter sein. Würde ein nutzbarer Titel "
                f"dadurch gesperrt, bleibt seine alte Analyse.\n\n"
                f"Trotzdem {label} neu analysieren? Nicht gewählte Titel bleiben unverändert.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes or not self._dialog_alive_after_modal(was_visible):
                return
        else:
            answer = QMessageBox.question(
                self,
                "Neu analysieren",
                f"Möchtest du {label} wirklich neu analysieren?\n"
                f"Nicht gewählte Titel bleiben unverändert.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes or not self._dialog_alive_after_modal(was_visible):
                return
        self._start_reanalysis(paths, use_rekordbox=use_rekordbox)

    def _start_reanalysis(self, paths, *, use_rekordbox: bool):
        if self.worker is not None or not paths:
            return
        if self._check_app_busy_reason():
            return
        api = self._get_reanalysis_api()
        worker = CollectionReanalysisWorker(
            paths, reanalyze_fn=api.reanalyze, use_rekordbox=use_rekordbox
        )
        self._launch_worker(worker, f"Neuanalyse: 0 von {len(paths)} …")

    def _build_rb_changes_dialog(self, check):
        dlg = QDialog(self)
        dlg.setWindowTitle("Änderungen in Rekordbox")
        dlg.resize(780, 460)
        layout = QVBoxLayout(dlg)
        info_text = (
            f"{len(check.changes)} geänderte Titel gefunden "
            f"({check.unchanged} unverändert, {check.not_analyzed} noch nicht analysiert). "
            "Wähle die Titel aus, die neu analysiert werden sollen."
        )
        if check.errors:
            sample = ", ".join(check.errors[:3])
            more = " …" if len(check.errors) > 3 else ""
            info_text += (
                f"\nHinweis: {len(check.errors)} Titel konnten nicht verglichen werden "
                f"({sample}{more})."
            )
        info = QLabel(info_text)
        info.setWordWrap(True)
        layout.addWidget(info)

        table = QTableWidget(len(check.changes), 3, dlg)
        table.setHorizontalHeaderLabels(["Auswahl", "Titel", "Änderung in Rekordbox"])
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setColumnWidth(0, 75)
        table.setColumnWidth(1, 380)
        table.setColumnWidth(2, 270)
        for row, change in enumerate(check.changes):
            chk = QTableWidgetItem("")
            chk.setData(Qt.ItemDataRole.UserRole, change.path)
            if change.selectable:
                chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
                chk.setCheckState(Qt.CheckState.Unchecked)
            else:
                chk.setFlags(Qt.ItemFlag.ItemIsSelectable)
                chk.setCheckState(Qt.CheckState.Unchecked)
                chk.setToolTip("Nicht auswählbar (z. B. in Rekordbox gelöscht).")
            title_item = QTableWidgetItem(change.title or os.path.basename(change.path))
            title_item.setToolTip(change.path)
            reasons_text = ", ".join(change.reasons) if change.reasons else "Rekordbox-Daten geändert"
            reason_item = QTableWidgetItem(reasons_text)
            reason_item.setToolTip(reasons_text)
            if not change.selectable:
                title_item.setFlags(Qt.ItemFlag.ItemIsSelectable)
                reason_item.setFlags(Qt.ItemFlag.ItemIsSelectable)
            table.setItem(row, 0, chk)
            table.setItem(row, 1, title_item)
            table.setItem(row, 2, reason_item)
        layout.addWidget(table)

        def selected_paths():
            chosen = []
            for r in range(table.rowCount()):
                item = table.item(r, 0)
                if item is not None and bool(item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                    if item.checkState() == Qt.CheckState.Checked:
                        chosen.append(item.data(Qt.ItemDataRole.UserRole))
            return chosen

        btn_row = QHBoxLayout()
        all_btn = QPushButton("Alle wählbaren")
        none_btn = QPushButton("Keine")
        ok_btn = QPushButton("Ausgewählte neu analysieren")
        ok_btn.setEnabled(False)
        cancel_btn = QPushButton("Abbrechen")

        def sync_ok_button(*_args):
            count = len(selected_paths())
            ok_btn.setEnabled(count > 0)
            ok_btn.setText(
                f"Ausgewählte neu analysieren ({count})" if count > 0 else "Ausgewählte neu analysieren"
            )

        def set_all(state):
            table.blockSignals(True)
            try:
                for r in range(table.rowCount()):
                    item = table.item(r, 0)
                    if item is not None and bool(item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                        item.setCheckState(state)
            finally:
                table.blockSignals(False)
            sync_ok_button()

        table.itemChanged.connect(sync_ok_button)
        all_btn.clicked.connect(lambda: set_all(Qt.CheckState.Checked))
        none_btn.clicked.connect(lambda: set_all(Qt.CheckState.Unchecked))
        ok_btn.clicked.connect(dlg.accept)
        cancel_btn.clicked.connect(dlg.reject)
        btn_row.addWidget(all_btn)
        btn_row.addWidget(none_btn)
        btn_row.addStretch()
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

        dlg.info_label = info
        dlg.table = table
        dlg.selected_paths = selected_paths
        dlg.ok_button = ok_btn
        dlg.all_button = all_btn
        dlg.none_button = none_btn
        return dlg

    def _choose_rb_changes(self, check) -> list[str]:
        dlg = self._build_rb_changes_dialog(check)
        try:
            if dlg.exec() == QDialog.DialogCode.Accepted:
                return dlg.selected_paths()
            return []
        finally:
            dlg.deleteLater()

    @staticmethod
    def _format_state_summary(state: dict | None) -> str:
        if not isinstance(state, dict):
            return "—"
        bpm = state.get("bpm")
        bpm_txt = f"{bpm:.1f} BPM" if isinstance(bpm, (int, float)) and bpm > 0 else "– BPM"
        key_txt = str(state.get("key") or "–")
        genre_txt = str(state.get("genre") or "–")
        usable = state.get("usable")
        if usable is True:
            use_txt = "nutzbar"
        elif usable is False:
            reason = str(state.get("reason") or "gesperrt")
            use_txt = f"gesperrt ({reason})"
        else:
            use_txt = "unbekannt"
        return f"{bpm_txt} · {key_txt} · {genre_txt} · {use_txt}"

    @staticmethod
    def _result_note(res) -> str:
        parts = []
        if res.message:
            parts.append(str(res.message))
        before = res.before if isinstance(res.before, dict) else None
        after = res.after if isinstance(res.after, dict) else None
        if res.status == "replaced" and before and after:
            if before.get("usable") is True and after.get("usable") is False:
                reason = str(after.get("reason") or "gesperrt")
                parts.append(f"Achtung: jetzt gesperrt ({reason})")
            elif before.get("usable") is False and after.get("usable") is True:
                parts.append("Jetzt nutzbar")
            elif (before.get("grid_source") == "rekordbox"
                  and after.get("grid_source") not in (None, "", "rekordbox")):
                parts.append("Ohne Rekordbox-Raster gerechnet")
        return " · ".join(parts)

    @staticmethod
    def _reanalysis_count_parts(results) -> list[str]:
        replaced = sum(1 for r in results if getattr(r, "status", None) == "replaced")
        kept_old = sum(
            1 for r in results
            if getattr(r, "status", None) == "kept" and getattr(r, "before", None) is not None
        )
        not_saved = sum(
            1 for r in results
            if getattr(r, "status", None) == "kept" and getattr(r, "before", None) is None
        )
        cancelled = sum(1 for r in results if getattr(r, "status", None) == "cancelled")
        unconfirmed = sum(1 for r in results if getattr(r, "status", None) == "unconfirmed")
        parts = [f"{replaced} neu gespeichert"]
        if kept_old:
            parts.append(f"{kept_old} alte Analyse behalten")
        if not_saved:
            parts.append(f"{not_saved} nicht gespeichert")
        if cancelled:
            parts.append(f"{cancelled} abgebrochen")
        if unconfirmed:
            parts.append(f"{unconfirmed} nicht bestätigt")
        return parts

    def _build_reanalysis_results_dialog(self, results):
        dlg = QDialog(self)
        dlg.setWindowTitle("Ergebnis der Neuanalyse")
        dlg.resize(860, 480)
        layout = QVBoxLayout(dlg)

        replaced = sum(1 for r in results if getattr(r, "status", None) == "replaced")
        summary_parts = self._reanalysis_count_parts(results)
        summary = QLabel("Fertig: " + ", ".join(summary_parts) + ".")
        summary.setWordWrap(True)
        layout.addWidget(summary)

        playlist_hint = QLabel("")
        playlist_hint.setWordWrap(True)
        if replaced > 0 and self._has_open_playlist():
            playlist_hint.setText(
                "Hinweis: Die geöffnete Playlist wurde nicht verändert. "
                "Bitte über „Playlist generieren“ neu erstellen, damit die neue Analyse gilt "
                "(Umsortieren oder Titeltausch nutzt sonst noch die alten Werte)."
            )
            layout.addWidget(playlist_hint)

        table = QTableWidget(len(results), 5, dlg)
        table.setHorizontalHeaderLabels(["Titel", "Ergebnis", "Vorher", "Nachher", "Hinweis / Grund"])
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setColumnWidth(0, 210)
        table.setColumnWidth(1, 130)
        table.setColumnWidth(2, 175)
        table.setColumnWidth(3, 175)
        table.setColumnWidth(4, 150)
        for row, res in enumerate(results):
            title_item = QTableWidgetItem(res.title or os.path.basename(res.path))
            title_item.setToolTip(res.path)
            has_before = res.before is not None
            if res.status == "replaced":
                status_text = "Neu gespeichert"
                after_text = self._format_state_summary(res.after)
            elif res.status == "kept":
                status_text = "Alte Analyse behalten" if has_before else "Nicht gespeichert"
                after_text = "Unverändert (alt)" if has_before else "Keine Analyse gespeichert"
            elif res.status == "cancelled":
                status_text = "Abgebrochen"
                after_text = "Unverändert (alt)" if has_before else "Keine Analyse gespeichert"
            else:
                status_text = "Nicht bestätigt"
                after_text = "Unklar – bitte prüfen"
            status_item = QTableWidgetItem(status_text)
            status_item.setToolTip(status_text)
            before_text = self._format_state_summary(res.before)
            before_item = QTableWidgetItem(before_text)
            before_item.setToolTip(before_text)
            after_item = QTableWidgetItem(after_text)
            after_item.setToolTip(after_text)
            note_text = self._result_note(res)
            note_item = QTableWidgetItem(note_text)
            note_item.setToolTip(note_text)
            table.setItem(row, 0, title_item)
            table.setItem(row, 1, status_item)
            table.setItem(row, 2, before_item)
            table.setItem(row, 3, after_item)
            table.setItem(row, 4, note_item)
        layout.addWidget(table)

        close_btn = QPushButton("Schließen")
        close_btn.clicked.connect(dlg.accept)
        layout.addWidget(close_btn)

        dlg.summary_label = summary
        dlg.table = table
        dlg.playlist_hint = playlist_hint
        return dlg

    def _show_reanalysis_results_dialog(self, results):
        dlg = self._build_reanalysis_results_dialog(results)
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()

    def _start_scan(self):
        if self.worker is not None:
            return
        roots = [self.roots_list.item(i).text() for i in range(self.roots_list.count())]
        if not roots:
            self.status_label.setText("Bitte mindestens einen Musikordner hinzufügen.")
            return
        self._invalidate_mapping()
        worker = CollectionIndexWorker(roots, previous=self.index)
        self._launch_worker(worker, "Inventar wird geprüft …")

    def _load_saved(self):
        if self.worker is not None:
            return
        self._invalidate_mapping()
        worker = CollectionIndexWorker(previous=self.index, mode="load")
        self._launch_worker(worker, "Gespeichertes Inventar wird geladen …")

    def _start_mapping(self):
        if self.worker is not None or not self._mapping_ready():
            return
        self._invalidate_mapping()
        worker = CollectionRekordboxWorker(self.index)
        self._launch_worker(worker, "Rekordbox-Zuordnung wird geprüft …")

    def _save_mapping(self):
        if self.worker is not None:
            return
        if not self._fresh_mapping_ready():
            self.mapping_label.setText("Keine gültige neue RAM-Zuordnung zum aktuellen Inventar vorhanden.")
            return
        worker = CollectionMappingStateWorker(
            self.index, action="save", mapping=self.mapping,
            observed_at_ns=self.mapping_observed_at_ns, expected_cache_version=caching.CACHE_VERSION)
        self._launch_worker(worker, "Zuordnung wird gespeichert …")

    def _load_mapping(self):
        if self.worker is not None:
            return
        if not self._mapping_ready():
            self.mapping_label.setText("Bitte zuerst ein passendes Inventar laden oder prüfen. Keine Ersatzquelle.")
            return
        self._invalidate_mapping()
        worker = CollectionMappingStateWorker(self.index, action="load", expected_cache_version=caching.CACHE_VERSION)
        self._launch_worker(worker, "Gespeicherte Zuordnung wird geladen …")

    def _launch_worker(self, worker, message):
        self._pending_exit = None
        self.worker = worker
        worker.panel_binding = self._current_mapping_binding()
        worker.panel_index = self.index
        worker.panel_mapping_version = self._mapping_version
        worker.panel_mapping_identity = self.mapping
        worker.panel_mapping_values = self._mapping_value_binding()
        worker.progress_update.connect(
            lambda count, path, w=worker: self._on_progress(count, path, source_worker=w),
            Qt.ConnectionType.QueuedConnection,
        )
        if hasattr(worker, "progress_fraction"):
            worker.progress_fraction.connect(
                lambda done, total, path, w=worker: self._on_progress_fraction(done, total, path, source_worker=w),
                Qt.ConnectionType.QueuedConnection,
            )
        mode = getattr(worker, "mode", None)
        if mode in ("mapping_save", "mapping_load"):
            signal, handler = worker.mapping_state_done, self._on_mapping_state_done
        elif mode == "mapping":
            signal, handler = worker.mapping_done, self._on_mapping_done
        elif mode == "rb_check":
            signal, handler = worker.check_done, self._on_rb_check_done
        elif mode == "reanalyze":
            signal, handler = worker.reanalysis_done, self._on_reanalysis_done
        else:
            signal, handler = worker.scan_done, self._on_scan_done
        signal.connect(
            lambda result, w=worker, handle=handler: handle(result, source_worker=w),
            Qt.ConnectionType.QueuedConnection,
        )
        worker.finished.connect(
            lambda w=worker: self._cleanup_worker(source_worker=w),
            Qt.ConnectionType.QueuedConnection,
        )
        # Das Registry haelt Worker auch nach erzwungener Parent-Loeschung.
        self.destroyed.connect(lambda _obj=None, w=worker: cancel_worker(w))
        self.status_label.setText(message)
        self._set_busy(True)
        worker.start()

    def _cancel_scan(self):
        if self.worker is not None:
            mode = getattr(self.worker, "mode", None)
            cancel_worker(self.worker)
            if mode == "reanalyze":
                self.status_label.setText(
                    "Neuanalyse-Abbruch angefordert … Bereits gespeicherte neue Analysen bleiben, "
                    "der Rest bleibt unverändert."
                )
            elif mode == "rb_check":
                self.status_label.setText("Rekordbox-Abgleich wird abgebrochen …")
            elif mode in ("mapping", "mapping_save", "mapping_load"):
                self.status_label.setText("Rekordbox-Zuordnung wird abgebrochen …")
            else:
                self.status_label.setText("Inventar-Abbruch angefordert …")
            self.cancel_button.setEnabled(False)

    def _on_progress(self, count, path, source_worker=None):
        if (sip.isdeleted(self) or source_worker is None or source_worker is not self.worker
                or self._pending_exit is not None):
            return
        if not source_worker.cancel.is_set():
            phase = "Rekordbox-Zuordnung" if getattr(source_worker, "mode", None) == "mapping" else "Inventar"
            self.status_label.setText(f"{phase}: {count} Dateien geprüft – {path}")

    def _on_progress_fraction(self, done, total, path, source_worker=None):
        if (sip.isdeleted(self) or source_worker is None or source_worker is not self.worker
                or self._pending_exit is not None):
            return
        if not source_worker.cancel.is_set():
            mode = getattr(source_worker, "mode", None)
            phase = "Rekordbox-Abgleich" if mode == "rb_check" else "Neuanalyse"
            name = os.path.basename(path) if path else ""
            suffix = f" – {name}" if name else ""
            self.status_label.setText(f"{phase}: {done} von {total}{suffix}")

    def _on_rb_check_done(self, check, source_worker=None):
        if (sip.isdeleted(self) or source_worker is None or source_worker is not self.worker
                or self._pending_exit is not None):
            return
        if check is None or check.cancelled or source_worker.cancel.is_set():
            self.status_label.setText("Rekordbox-Abgleich abgebrochen.")
            return
        if not check.available:
            self.status_label.setText("Rekordbox ist gesperrt oder nicht lesbar. Bitte Rekordbox schließen.")
            QMessageBox.warning(
                self,
                "Rekordbox nicht lesbar",
                "Bitte Rekordbox schließen, damit die App Änderungen sicher lesen kann.",
            )
            return
        if not check.changes:
            if check.errors:
                sample = ", ".join(check.errors[:3])
                more = " …" if len(check.errors) > 3 else ""
                msg = (
                    f"Keine auswählbaren Änderungen gefunden. "
                    f"{len(check.errors)} Titel konnten nicht verglichen werden ({sample}{more})."
                )
                self.status_label.setText(msg)
                QMessageBox.warning(self, "Rekordbox-Abgleich unvollständig", msg)
                return
            msg = (
                f"Keine Änderungen in Rekordbox gefunden "
                f"({check.unchanged} unverändert, {check.not_analyzed} noch nicht analysiert)."
            )
            self.status_label.setText(msg)
            QMessageBox.information(self, "Mit Rekordbox abgleichen", msg)
            return
        was_visible = self.isVisible()
        selected = self._choose_rb_changes(check)
        if not self._dialog_alive_after_modal(was_visible):
            return
        if not selected:
            self.status_label.setText("Keine Titel zur Neuanalyse ausgewählt.")
            return
        count = len(selected)
        label = "1 ausgewählten Titel" if count == 1 else f"{count} ausgewählte Titel"
        answer = QMessageBox.question(
            self,
            "Neu analysieren",
            f"Möchtest du {label} mit dem aktuellen Rekordbox-Stand neu analysieren?\n"
            f"Nicht gewählte Titel bleiben unverändert.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if not self._dialog_alive_after_modal(was_visible):
            return
        if answer != QMessageBox.StandardButton.Yes:
            self.status_label.setText("Neuanalyse nicht gestartet.")
            return
        # Falls _cleanup_worker waehrend der modalen Rueckfrage schon lief, sofort
        # starten; sonst startet _cleanup_worker unmittelbar nach Thread-Ende.
        if self.worker is None:
            self._start_reanalysis(tuple(selected), use_rekordbox=True)
        else:
            self._pending_reanalysis_paths = (tuple(selected), True)

    def _on_reanalysis_done(self, results, source_worker=None):
        if sip.isdeleted(self) or source_worker is None or source_worker is not self.worker:
            return
        results = tuple(results or ())
        replaced = sum(1 for r in results if getattr(r, "status", None) == "replaced")
        unconfirmed = sum(1 for r in results if getattr(r, "status", None) == "unconfirmed")
        # Auch wenn der Dialog gerade geschlossen wird, muessen bereits gespeicherte
        # (oder unklare) Ergebnisse dem Hauptfenster gemeldet werden, damit
        # Ordnervorschau und Statuszeile aktuell bleiben.
        if replaced > 0 or unconfirmed > 0:
            self.reanalysis_completed.emit(results)
        if self._pending_exit is not None:
            return
        parts = self._reanalysis_count_parts(results)
        text = "Neuanalyse beendet: " + ", ".join(parts) + "."
        if replaced > 0 and self._has_open_playlist():
            text += (
                " Geöffnete Playlist unverändert – bitte über „Playlist generieren“ neu erstellen, "
                "damit die neue Analyse gilt."
            )
        self.status_label.setText(text)
        self._show_reanalysis_results_dialog(results)

    def _on_mapping_done(self, result, source_worker=None):
        if (sip.isdeleted(self) or source_worker is None or source_worker is not self.worker
                or source_worker.index is not self.index or self._pending_exit is not None
                or getattr(source_worker, "panel_binding", self._current_mapping_binding()) != self._current_mapping_binding()
                or getattr(source_worker, "panel_mapping_version", self._mapping_version) != self._mapping_version):
            return
        if result is None or not result.valid or result.cancelled or result.errors or source_worker.cancel.is_set():
            self._invalidate_mapping()
            self.mapping_label.setText("Rekordbox-Zuordnung abgebrochen oder nicht verfügbar. Keine Teilzuordnung bestätigt.")
            return
        if not self._map_matches_index(result):
            self._invalidate_mapping()
            self.mapping_label.setText("Rekordbox-Ergebnis passt nicht zum Inventar; nicht übernommen.")
            return
        self._render_mapping(result, provenance="observed_in_session",
                             observed_at_ns=getattr(source_worker, "observed_at_ns", None))

    def _render_mapping(self, result, *, provenance, observed_at_ns):
        self._mapping_version += 1
        self.mapping = result
        self.mapping_provenance = provenance
        self.mapping_observed_at_ns = observed_at_ns
        self._mapping_binding = self._current_mapping_binding()
        saved = provenance == "saved_not_fresh"
        self.table.setRowCount(len(self.index.entries))
        counts = dict.fromkeys(("exact", "basename", "ambiguous", "missing", "unavailable"), 0)
        labels = {"exact": "Exact", "basename": "Nur Dateiname", "ambiguous": "Mehrdeutig",
                  "missing": "Fehlend", "unavailable": "Nicht verfügbar"}
        def display(value):
            if value is None:
                return "unbekannt / unverifiziert"
            if type(value) is bool:
                return "Ja" if value else "Nein"
            return str(value)
        for row_number, (entry, row) in enumerate(zip(self.index.entries, result.rows)):
            counts[row.match_status] += 1
            values = (entry.path, str(entry.size), str(entry.mtime_ns), _STATUS_LABELS[entry.status],
                      labels[row.match_status], display(row.bpm_present), display(row.key_present),
                      display(row.beatgrid_count), display(row.phrases_count), display(row.source_signature),
                      "Gespeichert – nicht frisch geprüft" if saved else
                      "Details unverifiziert" if row.errors else "Gelesener Zuordnungsstand")
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if saved and column >= 4:
                    item.setToolTip("Gespeicherte Angabe – nicht frisch geprüft; keine aktuelle Quellenbestätigung.")
                self.table.setItem(row_number, column, item)
        summary = ", ".join(f"{labels[key]}: {count}" for key, count in counts.items())
        self.mapping_label.setText(
            f"{summary}. Quelle: {result.source_db_path or 'nicht belegt'}. "
            + (f"Gespeicherte Zuordnung – nicht frisch geprüft. Beobachtungszeit (ns): {observed_at_ns}. "
               if saved else "Nur aktueller RAM-Stand, nicht gespeichert. ")
            + "Kein gemeinsamer DB-/ANLZ-Snapshot; keine Audioanalyse."
        )

    def _on_mapping_state_done(self, result, source_worker=None):
        if (sip.isdeleted(self) or source_worker is None or source_worker is not self.worker
                or self._pending_exit is not None
                or source_worker.panel_index is not self.index
                or source_worker.panel_binding != self._current_mapping_binding()
                or source_worker.panel_mapping_version != self._mapping_version
                or source_worker.panel_mapping_identity is not self.mapping
                or source_worker.panel_mapping_values != self._mapping_value_binding()):
            return
        if result["action"] == "save" and result["committed"]:
            # Auch später Cancel macht den bereits erfolgten Commit nicht rückgängig.
            self.mapping_label.setText("Beobachtungsstand gespeichert; Quellen nicht erneut geprüft.")
            return
        if result["cancelled"] or source_worker.cancel.is_set():
            self._invalidate_mapping()
            self.mapping_label.setText("Zuordnungs-Persistenz abgebrochen. Keine neue Bestätigung.")
            return
        if result["opaqueerror"] is not None:
            self.mapping_label.setText("Zuordnung nicht gespeichert." if result["action"] == "save" else
                                       "Gespeicherte Zuordnung nicht geladen. Format oder Bindung nicht verifiziert.")
            return
        if result["action"] == "load":
            if result["mapSnapshot"] is None:
                self.mapping_label.setText("Keine gespeicherte Zuordnung vorhanden.")
            elif (result["provenance"] == "saved_not_fresh"
                  and result["indexSnapshot"] == self.index
                  and self._map_matches_index(result["mapSnapshot"])):
                self._render_mapping(result["mapSnapshot"], provenance="saved_not_fresh",
                                     observed_at_ns=source_worker.observed_at_ns)
            else:
                self.mapping_label.setText("Gespeicherte Zuordnung passt nicht zum Inventar; nicht übernommen.")

    def _on_scan_done(self, result, source_worker=None):
        if (sip.isdeleted(self) or source_worker is None or source_worker is not self.worker
                or self._pending_exit is not None):
            return
        loaded = getattr(source_worker, "mode", "scan") == "load"
        if result is None:
            self.status_label.setText("Kein gespeichertes Inventar vorhanden. Musikordner hinzufügen und Inventar prüfen.")
            return
        if result.cancelled:
            self.status_label.setText("Inventar abgebrochen. Vorherige Einträge erhalten.")
            return
        if result.errors:
            self.status_label.setText("Inventar nicht aktualisiert; vorherige Einträge erhalten. " + " | ".join(result.errors))
            return
        self.index = result
        self.training_button.setEnabled(self.worker is None and self._mapping_ready())
        if loaded:
            self._updating_roots = True
            try:
                self.roots_list.clear()
                self.roots_list.addItems(list(result.roots))
            finally:
                self._updating_roots = False
        self.table.clearSelection()
        self.table.setRowCount(len(result.entries))
        counts = dict.fromkeys(_STATUS_LABELS, 0)
        for row, entry in enumerate(result.entries):
            counts[entry.status] += 1
            values = (entry.path, str(entry.size), str(entry.mtime_ns), _STATUS_LABELS[entry.status])
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
        self._update_reanalysis_buttons()
        summary = ", ".join(f"{_STATUS_LABELS[status]}: {count}" for status, count in counts.items())
        prefix = "Gespeichertes Inventar – nicht frisch geprüft" if loaded else "Inventar"
        self.status_label.setText(f"{prefix}: {len(result.entries)} Einträge. {summary}. Keine Audioanalyse.")

    def _cleanup_worker(self, source_worker=None):
        if sip.isdeleted(self) or source_worker is None or source_worker is not self.worker:
            return
        if not sip.isdeleted(source_worker):
            if source_worker.isRunning() or not source_worker.wait(2000):
                return
            source_worker.deleteLater()
        self.worker = None
        if self._pending_exit is not None:
            result = self._pending_exit
            self._pending_exit = None
            self._pending_reanalysis_paths = None
            super().done(result)
        else:
            pending = getattr(self, "_pending_reanalysis_paths", None)
            self._pending_reanalysis_paths = None
            if pending:
                paths, use_rb = pending
                self._start_reanalysis(paths, use_rekordbox=use_rb)
            if self.worker is None:
                self._set_busy(False)

    def done(self, result):
        if self.worker is not None:
            if self._pending_exit is None:
                self._pending_exit = int(result)
            self._cancel_scan()
            return
        super().done(result)

    def accept(self):
        self.done(int(QDialog.DialogCode.Accepted))

    def reject(self):
        self.done(int(QDialog.DialogCode.Rejected))

    def closeEvent(self, event):
        if self.worker is not None:
            self.done(int(QDialog.DialogCode.Rejected))
            event.ignore()
        else:
            super().closeEvent(event)
