"""Lesbare Übersicht der Messungen aus dem letzten Offbeat-Lauf."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QHeaderView, QLabel,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from ..offbeat import LABELS, summary

_PATTERNS = {
    "010": "Offbeat",
    "011": "Doppel",
    "111": "Rolling",
    "101": "Versetzt",
}


class OffbeatResultsDialog(QDialog):
    """Die angezeigten Messungen umfassen auch nicht gewählte Titel."""

    def __init__(self, tracks, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Psytrance-Offbeat · Letzte Messung")
        self.resize(980, 530)
        layout = QVBoxLayout(self)
        totals = QLabel(summary(tracks))
        font = totals.font()
        font.setBold(True)
        totals.setFont(font)
        totals.setWordWrap(True)
        layout.addWidget(totals)
        hint = QLabel(
            "Experimentelle Erkennung aus drei Abschnitten je Titel. "
            "Die Tabelle enthält auch ausgefilterte Titel. Ein Strich bedeutet, dass eine Messung fehlt."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        headers = ["Interpret", "Titel", "BPM", "Ergebnis", "Abschnitt 1", "Abschnitt 2", "Abschnitt 3"]
        self.table = table = QTableWidget(len(tracks), len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setAccessibleName("Offbeat-Befunde nach Titel")
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setAlternatingRowColors(True)
        table.verticalHeader().hide()
        for row, track in enumerate(tracks):
            status, patterns = track._offbeat_result
            title = getattr(track, "title", "") or getattr(track, "fileName", "") or "–"
            values = [getattr(track, "artist", "") or "–", title, getattr(track, "bpm", None) or "–",
                      LABELS.get(status, "Unklar")]
            values.extend(_PATTERNS.get(bits, "Unsicher") for bits in patterns)
            values.extend(["–"] * (len(headers) - len(values)))
            for col, value in enumerate(values):
                item = QTableWidgetItem()
                item.setData(Qt.ItemDataRole.DisplayRole, value)
                if col <= 1:
                    item.setToolTip(str(getattr(track, "filePath", "") or value))
                table.setItem(row, col, item)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column, width in enumerate((150, 240, 64, 140, 109, 109, 109)):
            table.setColumnWidth(column, width)
        header.setStretchLastSection(True)
        table.sortItems(1, Qt.SortOrder.AscendingOrder)
        table.setSortingEnabled(True)
        layout.addWidget(table)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.button(QDialogButtonBox.StandardButton.Close).setText("Schließen")
        close.rejected.connect(self.close)
        layout.addWidget(close)
