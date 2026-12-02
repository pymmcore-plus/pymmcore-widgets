"""Pane with the settings of the selected device."""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

from pymmcore_plus import PropertyType
from qtpy.QtCore import QEvent, Qt, Signal
from qtpy.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ._panes import PaneTitle, set_button_icon

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pymmcore_plus.model import AvailableDevice, Device, Property


def _editor_for(prop: Property, on_change: Callable[[str], None]) -> QWidget:
    """Build the most appropriate editor widget for `prop`."""
    if prop.is_read_only:
        ro = QLineEdit(str(prop.value))
        ro.setReadOnly(True)
        ro.setEnabled(False)
        return ro

    if prop.allowed_values:
        combo = QComboBox()
        combo.addItems([str(v) for v in prop.allowed_values])
        combo.setCurrentText(str(prop.value))
        combo.currentTextChanged.connect(on_change)
        return combo

    if prop.has_limits and prop.property_type is PropertyType.Integer:
        spin = QSpinBox()
        spin.setRange(int(prop.lower_limit), int(prop.upper_limit))
        with suppress(TypeError, ValueError):
            spin.setValue(int(float(prop.value)))
        spin.valueChanged.connect(lambda v: on_change(str(v)))
        return spin

    if prop.has_limits and prop.property_type is PropertyType.Float:
        dspin = QDoubleSpinBox()
        dspin.setRange(prop.lower_limit, prop.upper_limit)
        dspin.setDecimals(3)
        with suppress(TypeError, ValueError):
            dspin.setValue(float(prop.value))
        dspin.valueChanged.connect(lambda v: on_change(str(v)))
        return dspin

    line = QLineEdit(str(prop.value))
    line.editingFinished.connect(lambda: on_change(line.text()))
    return line


class DeviceSetupPane(QWidget):
    """Settings of the selected device.

    For a device about to be added: its label, then its pre-init properties. For
    an installed one: the same settings, plus those saved with the configuration.
    """

    addRequested = Signal(str)  # label typed by the user
    addConfirmed = Signal()  # pre-init configured, finish adding
    addCancelled = Signal()
    propertyChanged = Signal(object, str)  # (Property, new value)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._add_btn: QPushButton | None = None

        self._title = PaneTitle("Device Setup")

        self._body = QWidget()
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(self._body)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._title)
        layout.addWidget(scroll, 1)

        self.show_empty()

    # ── states ────────────────────────────────────────────────────

    def show_empty(self) -> None:
        """Nothing selected."""
        self._reset("Device Setup")
        hint = QLabel("Select a device to view its settings.")
        hint.setWordWrap(True)
        hint.setEnabled(False)
        self._body_layout.addWidget(hint)
        self._body_layout.addStretch()

    def show_available(self, dev: AvailableDevice, suggested_label: str) -> None:
        """An available device is selected: offer to add it."""
        self._reset(dev.adapter_name)
        self._add_info(dev)
        self._add_description(dev.description)

        label_edit = QLineEdit(suggested_label)
        self._add_form().addRow("Label:", label_edit)

        def _emit_add() -> None:
            self.addRequested.emit(label_edit.text())

        label_edit.returnPressed.connect(_emit_add)
        self._body_layout.addStretch()
        self._add_button("Add Device", _emit_add)

    def show_pending(self, dev: Device) -> None:
        """Device loaded but not yet initialized: configure its pre-init properties."""
        self._reset(dev.name)
        self._add_info(dev)
        self._add_section("Setup properties")
        self._add_properties([p for p in dev.properties if p.is_pre_init])

        row = QHBoxLayout()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.addCancelled.emit)
        confirm = QPushButton("Finish")
        confirm.setProperty("variant", "primary")
        confirm.clicked.connect(self.addConfirmed.emit)
        row.addStretch()
        row.addWidget(cancel)
        row.addWidget(confirm)

        self._body_layout.addStretch()
        self._body_layout.addLayout(row)

    def show_installed(self, dev: Device) -> None:
        """An installed device is selected: show its setup properties."""
        self._reset(dev.name)
        self._add_info(dev)
        self._add_description(dev.description)

        if setup_props := [p for p in dev.properties if p.is_pre_init]:
            self._add_section("Setup properties")
            self._add_properties(setup_props)
        else:
            none_lbl = QLabel("No setup properties required.")
            none_lbl.setEnabled(False)
            self._body_layout.addWidget(none_lbl)

        self._body_layout.addStretch()

    # ── building blocks ───────────────────────────────────────────

    def _reset(self, title: str) -> None:
        """Clear the body and set the pane title."""
        self._title.setText(title)
        _clear_layout(self._body_layout)
        self._add_btn = None

    def _add_button(self, text: str, callback: Callable[[], None]) -> None:
        self._add_btn = QPushButton(text)
        self._add_btn.setProperty("variant", "primary")
        self._add_btn.clicked.connect(callback)
        self._body_layout.addWidget(self._add_btn)
        self._update_icon()

    def _update_icon(self) -> None:
        if (button := self._add_btn) is not None:
            icon = "material-symbols:add-link-rounded"
            set_button_icon(button, icon, self.palette())

    def changeEvent(self, a0: QEvent | None) -> None:
        super().changeEvent(a0)
        if a0 is not None and a0.type() in (
            QEvent.Type.PaletteChange,
            QEvent.Type.StyleChange,
        ):
            self._update_icon()

    def _add_form(self) -> QFormLayout:
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._body_layout.addLayout(form)
        return form

    def _add_section(self, title: str) -> None:
        """Add a sub-heading separating groups of settings."""
        self._body_layout.addWidget(QLabel(title))

    def _add_info(self, dev: Device) -> None:
        rows = [
            ("Module:", dev.library),
            ("Adapter:", dev.adapter_name),
            ("Type:", dev.device_type.name),
        ]
        if dev.parent_label:
            rows.append(("Hub:", dev.parent_label))
        form = self._add_form()
        for name, value in rows:
            val = QLabel(value)
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(name, val)

    def _add_description(self, description: str) -> None:
        if not description:
            return
        desc = QLabel(description)
        desc.setWordWrap(True)
        desc.setEnabled(False)
        self._body_layout.addWidget(desc)

    def _add_properties(self, props: Sequence[Property]) -> None:
        form = self._add_form()
        for prop in props:

            def _on_change(value: str, p: Property = prop) -> None:
                self.propertyChanged.emit(p, value)

            form.addRow(f"{prop.name}:", _editor_for(prop, _on_change))


def _clear_layout(layout: QLayout) -> None:
    """Remove and delete every item in `layout`, recursing into sub-layouts."""
    # not until `takeAt` returns None: QFormLayout warns about a missing index
    while layout.count():
        if (item := layout.takeAt(0)) is None:  # pragma: no cover
            break
        if w := item.widget():
            w.deleteLater()
        elif child := item.layout():
            _clear_layout(child)
            child.deleteLater()
