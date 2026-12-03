"""One dialog that covers every question the app asks.

Describe the fields and the buttons; ask for the dialog to be shown; read back which
button was pressed and what was entered. Tests fill it in the way a person would.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


@dataclass(frozen=True)
class Text:
    name: str
    label: str
    default: str = ""
    multiline: bool = False
    secret: bool = False
    placeholder: str = ""


@dataclass(frozen=True)
class Choice:
    name: str
    label: str
    options: Sequence[str]
    default: str | None = None


@dataclass(frozen=True)
class Check:
    name: str
    label: str
    default: bool = False


@dataclass(frozen=True)
class Number:
    name: str
    label: str
    default: int
    minimum: int = 0
    maximum: int = 1_000_000


Field = Text | Choice | Check | Number
Value = str | bool | int


@dataclass(frozen=True)
class Action:
    key: str
    label: str
    primary: bool = False


class FormDialog(QDialog):
    def __init__(
        self,
        title: str,
        fields: Sequence[Field] = (),
        actions: Sequence[Action] = (Action("ok", "OK", primary=True),),
        *,
        intro: str = "",
        document: str = "",
        show_cancel: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(560)
        self.setObjectName("dialog")
        self.result_key: str | None = None
        self.widgets: dict[str, QWidget] = {}
        self._buttons: dict[str, QPushButton] = {}
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        if intro:
            label = QLabel(intro)
            label.setWordWrap(True)
            layout.addWidget(label)
        if document:
            view = QPlainTextEdit(document)
            view.setReadOnly(True)
            view.setObjectName("dialog.document")
            view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
            view.setMinimumHeight(260)
            layout.addWidget(view, 1)
            self.widgets["document"] = view
        if fields:
            form = QFormLayout()
            form.setSpacing(10)
            for field in fields:
                widget = self._widget(field)
                widget.setObjectName(f"dialog.{field.name}")
                self.widgets[field.name] = widget
                form.addRow(field.label, widget)
            layout.addLayout(form)
        row = QHBoxLayout()
        row.addStretch(1)
        if show_cancel:
            cancel = QPushButton("Cancel")
            cancel.setObjectName("dialog.cancel")
            cancel.clicked.connect(self.reject)
            row.addWidget(cancel)
        for action in actions:
            button = QPushButton(action.label)
            button.setObjectName(f"dialog.{action.key}")
            if action.primary:
                button.setProperty("primary", True)
                button.setDefault(True)
            button.clicked.connect(lambda _checked=False, key=action.key: self._finish(key))
            self._buttons[action.key] = button
            row.addWidget(button)
        layout.addLayout(row)

    @staticmethod
    def _widget(field: Field) -> QWidget:
        match field:
            case Text(multiline=True):
                edit = QPlainTextEdit(field.default)
                edit.setPlaceholderText(field.placeholder)
                edit.setMinimumHeight(110)
                return edit
            case Text():
                line = QLineEdit(field.default)
                line.setPlaceholderText(field.placeholder)
                if field.secret:
                    line.setEchoMode(QLineEdit.EchoMode.Password)
                return line
            case Choice():
                combo = QComboBox()
                combo.addItems(list(field.options))
                if field.default is not None and field.default in field.options:
                    combo.setCurrentText(field.default)
                return combo
            case Check():
                check = QCheckBox()
                check.setChecked(field.default)
                return check
            case Number():
                spin = QSpinBox()
                spin.setRange(field.minimum, field.maximum)
                spin.setValue(field.default)
                return spin

    def _finish(self, key: str) -> None:
        self.result_key = key
        self.accept()

    def value(self, name: str) -> Value:
        widget = self.widgets[name]
        if isinstance(widget, QPlainTextEdit):
            return widget.toPlainText()
        if isinstance(widget, QLineEdit):
            return widget.text()
        if isinstance(widget, QComboBox):
            return widget.currentText()
        if isinstance(widget, QCheckBox):
            return widget.isChecked()
        if isinstance(widget, QSpinBox):
            return widget.value()
        raise KeyError(name)

    def text(self, name: str) -> str:
        found = self.value(name)
        return found if isinstance(found, str) else str(found)

    def set(self, name: str, value: Value) -> None:
        """Enter a value, as a person would."""
        widget = self.widgets[name]
        if isinstance(widget, QPlainTextEdit):
            widget.setPlainText(str(value))
        elif isinstance(widget, QLineEdit):
            widget.setText(str(value))
        elif isinstance(widget, QComboBox):
            widget.setCurrentText(str(value))
        elif isinstance(widget, QCheckBox):
            widget.setChecked(bool(value))
        elif isinstance(widget, QSpinBox):
            widget.setValue(int(value))

    def document_text(self) -> str:
        """The read-only text the dialog shows, such as a plan, or an empty string."""
        view = self.widgets.get("document")
        return view.toPlainText() if isinstance(view, QPlainTextEdit) else ""

    def press(self, key: str) -> None:
        """Press a button as a person would."""
        self._buttons[key].click()
