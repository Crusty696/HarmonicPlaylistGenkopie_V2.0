"""Anklickbare Übergangskarten mit einer gemeinsamen Auswahl."""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame, QGridLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from hpg_core import theme


class _TitleLabel(QLabel):
    def __init__(self, text: str):
        super().__init__()
        self._title = text
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setText(text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(self._title, Qt.TextElideMode.ElideRight, event.size().width()))


class _TransitionCard(QPushButton):
    def __init__(self, index: int, title_a: str, title_b: str, score: float | None):
        super().__init__()
        self._score = score
        self._from = QLabel("von")
        self._to = QLabel("zu")
        self._rating = QLabel()
        from_title = f"{index + 1}. {title_a}"
        to_title = f"{index + 2}. {title_b}"
        self._description = f"von {from_title}\nzu {to_title}"

        layout = QGridLayout(self)
        layout.setContentsMargins(12, 5, 8, 5)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(1)
        layout.setColumnStretch(1, 1)
        layout.addWidget(self._from, 0, 0)
        layout.addWidget(_TitleLabel(from_title), 0, 1)
        layout.addWidget(self._to, 1, 0)
        layout.addWidget(_TitleLabel(to_title), 1, 1)
        layout.addWidget(self._rating, 2, 1)
        for label in self.findChildren(QLabel):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setToolTip(self._description)
        self.setCheckable(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        size = super().sizeHint()
        size.setHeight(max(size.height(), self.layout().sizeHint().height()))
        return size

    def apply_theme(self) -> None:
        colors = theme.COLORS
        if self._score is None:
            accent = colors["accent_danger"]
            rating = "Kein Übergang möglich"
        else:
            accent, _, word = theme.transition_score_style(self._score / 100)
            rating = f"Übergang: {word}"
        self._rating.setText(rating)
        self.setAccessibleName(f"{self._description}\n{rating}")
        for label in (self._from, self._to):
            label.setStyleSheet(f"color: {colors['text_secondary']};")
        self._rating.setStyleSheet(f"color: {accent}; font-weight: bold;")
        self.setStyleSheet(
            f"QPushButton {{ color: {colors['text_primary']}; background-color: {colors['bg_card']}; "
            f"border: 1px solid {colors['border']}; border-left: 5px solid {accent}; border-radius: 5px; }}"
            f"QPushButton:hover {{ background-color: {colors['bg_hover']}; }}"
            f"QPushButton:checked {{ background-color: {colors['bg_selected']}; }}"
            f"QPushButton:checked, QPushButton:focus {{ border-color: {colors['border_active']}; "
            f"border-left-color: {accent}; }}"
            "QLabel { background: transparent; }"
        )

    def nextCheckState(self) -> None:
        # Die Liste verwaltet die Auswahl auch bei einem erneuten Klick.
        pass


class TransitionList(QWidget):
    current_changed = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._cards: list[_TransitionCard] = []
        self._current = -1

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel("<b>Deine Übergänge</b>"))
        self._subtitle = QLabel("Von Titel → zu Titel, und wie gut es passt")
        self._subtitle.setWordWrap(True)
        layout.addWidget(self._subtitle)

        self._scroll = QScrollArea()
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        self._list = QVBoxLayout(content)
        self._list.setContentsMargins(0, 0, 0, 0)
        self._list.setSpacing(5)
        self._list.addStretch()
        self._scroll.setWidget(content)
        layout.addWidget(self._scroll, 1)
        self.refresh_theme()

    def set_items(self, items: list[tuple[str, str, float | None]]) -> None:
        for card in self._cards:
            card.hide()
            card.setParent(None)
            card.deleteLater()
        self._cards.clear()
        for index, (title_a, title_b, score) in enumerate(items):
            card = _TransitionCard(index, title_a, title_b, score)
            card.clicked.connect(lambda checked=False, i=index: self.set_current_index(i))
            self._list.insertWidget(index, card)
            self._cards.append(card)
        self.refresh_theme()
        index = min(max(0, self._current), len(self._cards) - 1)
        self._select(index)

    def set_subtitle(self, text: str) -> None:
        self._subtitle.setText(text)

    def current_index(self) -> int:
        return self._current

    def set_current_index(self, index: int) -> None:
        if -1 <= index < len(self._cards):
            self._select(index)

    def refresh_theme(self) -> None:
        self._subtitle.setStyleSheet(f"color: {theme.COLORS['text_secondary']};")
        for card in self._cards:
            card.apply_theme()

    def _select(self, index: int) -> None:
        previous = self._current
        self._current = index
        if 0 <= previous < len(self._cards):
            self._cards[previous].setChecked(False)
        if index >= 0:
            card = self._cards[index]
            card.setChecked(True)
            self._list.activate()
            self._scroll.ensureWidgetVisible(card, 0, 0)
        if index != previous:
            self.current_changed.emit(index)
