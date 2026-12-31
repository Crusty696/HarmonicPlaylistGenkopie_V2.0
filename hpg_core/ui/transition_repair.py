"""On-demand transition search with explicit acceptance of the proposal."""

from PyQt6.QtCore import Qt, QThread
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QVBoxLayout

from ..playlist_selection import song_identities
from ..verified_playlist import propose_transition_repair


REPAIR_ACTIONS = {
    "insert": "Passenden Track einfügen",
    "reorder": "Ab hier neu sortieren",
    "replace": "Ab hier neu sortieren und Titel austauschen",
}


class TransitionRepairWorker(QThread):
    def __init__(self, base, index, action, library, parent, verify_audio=False):
        super().__init__(parent)
        self.arguments = base, index, action, library
        self.verify_audio = verify_audio
        self.proposal = None
        self.excluded = frozenset()
        self.previous = frozenset()
        self.transition_history = {}
        self.proofs = []
        self.removed = set()
        self.error = ""

    def run(self):
        try:
            base, index, action, library = self.arguments
            if action == "positions":
                from ..playlist_replacement import replace_positions
                self.proposal, self.proofs, self.removed = replace_positions(
                    base, index, library, self.isInterruptionRequested, excluded=self.excluded,
                    previous=self.previous, transition_history=self.transition_history)
                return
            self.proposal = propose_transition_repair(
                *self.arguments, self.isInterruptionRequested, verify_audio=self.verify_audio,
                audio_diagnostics=self.proofs,
                excluded=self.excluded, previous=self.previous, transition_history=self.transition_history)
            if action == "replace":
                old = {key for t in base.tracks for key in song_identities(t)}
                self.removed = old - {key for t in self.proposal.tracks for key in song_identities(t)}
        except InterruptedError:
            return
        except Exception as error:
            self.error = str(error)


class TransitionRepairDialog(QDialog):
    def __init__(self, base, index, action, library, parent=None, *, verify_audio=False):
        super().__init__(parent)
        self.setWindowTitle("Markierte Titel austauschen" if action == "positions" else REPAIR_ACTIONS[action])
        self.resize(620, 420)
        self.base = base
        self.action = action
        self.worker = TransitionRepairWorker(base, index, action, library, self, verify_audio)
        self.worker.finished.connect(self._search_finished)
        self.message = QLabel("Passende Übergänge werden gesucht …")
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        buttons = QDialogButtonBox()
        self.apply_button = buttons.addButton("Übernehmen", QDialogButtonBox.ButtonRole.AcceptRole)
        self.discard_button = buttons.addButton("Abbrechen", QDialogButtonBox.ButtonRole.RejectRole)
        self.apply_button.setEnabled(False)
        self.apply_button.setAutoDefault(False)
        self.discard_button.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.message)
        layout.addWidget(self.preview)
        layout.addWidget(buttons)

    def reject(self):
        if self.worker.isRunning():
            self.worker.requestInterruption()
            self.discard_button.setEnabled(False)
            self.message.setText("Suche wird abgebrochen …")
            return
        super().reject()

    def closeEvent(self, event):
        if self.worker.isRunning():
            self.reject()
            event.ignore()
            return
        super().closeEvent(event)

    def _search_finished(self):
        if not self.discard_button.isEnabled():
            super().reject()
            return
        self.discard_button.setText("Verwerfen")
        proposal = self.worker.proposal
        if proposal is None:
            self.message.setText(self.worker.error or "Kein passender Vorschlag gefunden.")
            return
        before = {track.track_id for track in self.base.tracks}
        after = {track.track_id for track in proposal.tracks}
        added_label = "eingefügt" if self.action == "insert" else "neu im Set"
        lines = [f"{number}. {track.fileName}"
                 + (f" ({added_label})" if track.track_id not in before else "")
                 for number, track in enumerate(proposal.tracks, 1)]
        removed = [track.fileName for track in self.base.tracks if track.track_id not in after]
        if removed:
            lines.extend(("", "Entfernte Titel", *removed))
        self.preview.setPlainText("\n".join(lines))
        if self.action == "positions":
            failed = sum("rejection" in proof for proof in self.worker.proofs)
            self.message.setText(
                f"{len(removed)} Titel ausgetauscht. Alle {len(self.worker.proofs)} Übergänge "
                "technisch geprüft" + (f", {failed} davon nicht bestanden" if failed else "") + ". "
                "Harmonie, Takt und Phrasen sind nicht vollständig bestätigt.")
        else:
            self.message.setText("Vorgeschlagene Reihenfolge")
        self.apply_button.setEnabled(True)
