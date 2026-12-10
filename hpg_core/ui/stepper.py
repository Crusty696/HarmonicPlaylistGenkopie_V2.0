"""Button controls for the playlist and analysis settings."""

from PyQt6.QtCore import QEvent, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QPushButton,
    QSpinBox,
    QWidget,
)

from .. import theme


class _ButtonControl(QWidget):
    def refresh_theme(self):
        colors = theme.COLORS
        self.setStyleSheet(f"""
            QPushButton {{
                background: {colors["bg_card"]};
                color: {colors["text_primary"]};
                border: 1px solid {colors["border"]};
                border-radius: 6px;
                padding: 3px 7px;
            }}
            QPushButton:hover, QPushButton:focus, QPushButton:checked {{
                border-color: {colors["accent_primary"]};
            }}
            QPushButton:checked, QPushButton:pressed {{
                background: {colors["accent_primary_bg"]};
                color: {colors["accent_primary"]};
            }}
            QPushButton:disabled, QLabel:disabled {{
                color: {colors["text_dim"]};
            }}
            QLabel {{
                color: {colors["text_primary"]};
            }}
        """)

    def _make_layout(self, layout_type):
        layout = layout_type(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        return layout


class _IntegerControl(_ButtonControl):
    valueChanged = pyqtSignal(int)

    def __init__(self, maximum, parent=None):
        super().__init__(parent)
        self._minimum = 0
        self._maximum = maximum
        self._value = 0

    def minimum(self):
        return self._minimum

    def maximum(self):
        return self._maximum

    def value(self):
        return self._value

    def setValue(self, value):
        value = min(max(value, self._minimum), self._maximum)
        changed = value != self._value
        self._value = value
        self._update_display()
        if changed:
            self.valueChanged.emit(value)

    def setRange(self, minimum, maximum):
        self._minimum = minimum
        self._maximum = max(minimum, maximum)
        self.setValue(self._value)


class Stepper(_IntegerControl):
    sliderReleased = pyqtSignal()

    def __init__(self, big_step=5, suffix="", parent=None):
        super().__init__(99, parent)
        self._suffix = suffix
        self._steps = []
        layout = self._make_layout(QHBoxLayout)
        if big_step:
            layout.addWidget(self._step_button(-big_step, f"−{big_step}"))
        layout.addWidget(self._step_button(-1, "−"))
        self._display = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        self._display.setMinimumWidth(36)
        layout.addWidget(self._display)
        layout.addWidget(self._step_button(1, "+"))
        if big_step:
            layout.addWidget(self._step_button(big_step, f"+{big_step}"))
        layout.addStretch()
        self._update_display()
        self.refresh_theme()

    def isSliderDown(self):
        return False

    def _step_button(self, delta, label):
        button = QPushButton(label)
        button.setAccessibleName(f"{'Erhöhen' if delta > 0 else 'Senken'} um {abs(delta)}")
        button.clicked.connect(lambda: self.setValue(self._value + delta))
        self._steps.append((delta, button))
        return button

    def _update_display(self):
        self._display.setText(f"{self._value}{self._suffix}")
        for delta, button in self._steps:
            button.setEnabled(self._value < self._maximum if delta > 0 else self._value > self._minimum)


class Choice(_ButtonControl):
    currentIndexChanged = pyqtSignal(int)
    currentTextChanged = pyqtSignal(str)

    def __init__(self, columns=0, parent=None):
        super().__init__(parent)
        self._columns = columns
        self._buttons = []
        self._data = []
        self._current_index = -1
        self._layout = self._make_layout(QGridLayout if columns > 0 else QHBoxLayout)
        self._placeholder = QLabel()
        self._layout.addWidget(self._placeholder)
        self._placeholder.hide()
        self.refresh_theme()

    def addItem(self, label, data=None):
        index = self.count()
        button = QPushButton(label)
        button.setCheckable(True)
        button.clicked.connect(lambda: self.setCurrentIndex(index))
        self._buttons.append(button)
        self._data.append(data)
        if self._columns > 0:
            row, column = divmod(index, self._columns)
            self._layout.addWidget(self._placeholder, row + 1, 0, 1, self._columns)
            self._layout.addWidget(button, row, column)
        else:
            self._layout.insertWidget(index, button)
        if index == 0 and not self._placeholder.text():
            self.setCurrentIndex(0)

    def addItems(self, labels):
        for label in labels:
            self.addItem(label)

    def clear(self):
        old_index, old_text = self._current_index, self.currentText()
        for button in self._buttons:
            self._layout.removeWidget(button)
            button.hide()
            button.setParent(None)
            button.deleteLater()
        self._buttons.clear()
        self._data.clear()
        self._current_index = -1
        self._placeholder.setVisible(bool(self._placeholder.text()))
        self._emit_selection_change(old_index, old_text)

    def setPlaceholderText(self, text):
        self._placeholder.setText(text)
        self._placeholder.setVisible(bool(text) and self._current_index == -1)

    def count(self):
        return len(self._buttons)

    def currentIndex(self):
        return self._current_index

    def setCurrentIndex(self, index):
        if not 0 <= index < self.count():
            index = -1
        old_index = self._current_index
        old_text = self.currentText()
        if old_index >= 0 and old_index != index:
            self._buttons[old_index].setChecked(False)
        if index >= 0:
            self._buttons[index].setChecked(True)
        self._current_index = index
        self._placeholder.setVisible(index == -1 and bool(self._placeholder.text()))
        self._emit_selection_change(old_index, old_text)

    def _emit_selection_change(self, old_index, old_text):
        if self._current_index != old_index:
            new_text = self.currentText()
            self.currentIndexChanged.emit(self._current_index)
            if new_text != old_text:
                self.currentTextChanged.emit(new_text)

    def currentText(self):
        return self.itemText(self._current_index)

    def setCurrentText(self, text):
        index = self.findText(text)
        if index >= 0:
            self.setCurrentIndex(index)

    def currentData(self):
        return self.itemData(self._current_index)

    def findData(self, data):
        return next((index for index, item in enumerate(self._data) if item == data), -1)

    def findText(self, text):
        return next((index for index, button in enumerate(self._buttons) if button.text() == text), -1)

    def itemText(self, index):
        return self._buttons[index].text() if 0 <= index < self.count() else ""

    def itemData(self, index, role=Qt.ItemDataRole.UserRole):
        if not 0 <= index < self.count():
            return None
        if role == Qt.ItemDataRole.ToolTipRole:
            return self._buttons[index].toolTip() or None
        if role == Qt.ItemDataRole.UserRole:
            return self._data[index]
        return None

    def setItemData(self, index, data, role=Qt.ItemDataRole.UserRole):
        if not 0 <= index < self.count():
            return
        if role == Qt.ItemDataRole.ToolTipRole:
            self._buttons[index].setToolTip("" if data is None else str(data))
        elif role == Qt.ItemDataRole.UserRole:
            self._data[index] = data


class BoolChoice(Choice):
    toggled = pyqtSignal(bool)

    def __init__(self, checked=False, parent=None):
        super().__init__(parent=parent)
        self.addItem("Aus", False)
        self.addItem("Ein", True)
        self.setChecked(checked)
        self.currentIndexChanged.connect(lambda index: self.toggled.emit(index == 1))

    def isChecked(self):
        return self.currentIndex() == 1

    def setChecked(self, checked):
        self.setCurrentIndex(int(bool(checked)))


class NumberChoice(_IntegerControl):
    def __init__(self, presets: list[int], custom=True, parent=None, prefix=""):
        super().__init__(max([99, *presets]), parent)
        self._special_value_text = ""
        self._number_prefix = prefix
        self._presets = {}
        layout = self._make_layout(QHBoxLayout)
        for preset in dict.fromkeys(presets):
            button = QPushButton()
            button.setCheckable(True)
            button.clicked.connect(lambda _checked, value=preset: self.setValue(value))
            self._presets[preset] = button
            layout.addWidget(button)
        if custom:
            button = QPushButton("Eigene …")
            button.clicked.connect(self._enter_value)
            layout.addWidget(button)
        self._display = QLabel()
        layout.addWidget(self._display)
        layout.addStretch()
        self._update_display()
        self.refresh_theme()

    def setSpecialValueText(self, text):
        self._special_value_text = text
        self._update_display()

    def specialValueText(self):
        return self._special_value_text

    def _format_value(self, value):
        if value == self._minimum and self._special_value_text:
            return self._special_value_text
        return f"{self._number_prefix}{value}"

    def _update_display(self):
        for preset, button in self._presets.items():
            button.setText(self._format_value(preset))
            button.setChecked(preset == self._value)
            button.setEnabled(self._minimum <= preset <= self._maximum)
        self._display.setText(self._format_value(self._value))
        self._display.setVisible(self._value not in self._presets)

    def _enter_value(self):
        dialog = QInputDialog(self)
        dialog.setWindowTitle("Eigener Wert")
        dialog.setLabelText("Wert")
        dialog.setCancelButtonText("Abbrechen")
        dialog.setInputMode(QInputDialog.InputMode.IntInput)
        dialog.setIntRange(self._minimum, self._maximum)
        dialog.setIntValue(self._value)
        editor = dialog.findChild(QSpinBox)
        editor.installEventFilter(self)
        if dialog.exec():
            self.setValue(dialog.intValue())
        dialog.deleteLater()

    def eventFilter(self, watched, event):
        if isinstance(watched, QSpinBox) and event.type() == QEvent.Type.Wheel:
            return True
        return super().eventFilter(watched, event)
