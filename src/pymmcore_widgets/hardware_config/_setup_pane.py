"""Pane with the settings of the selected device."""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

from pymmcore_plus import DeviceType, FocusDirection, Keyword, PropertyType
from qtpy.QtCore import QEvent, Qt, QTimer, Signal
from qtpy.QtGui import QColor, QPalette
from qtpy.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pymmcore_widgets._icons import StandardIcon
from pymmcore_widgets._util import use_combo_row_height

from ._panes import WARNING_COLOR, set_button_icon

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from pymmcore_plus.model import AvailableDevice, Device, Property

# the direction is that of positive stage motion
FOCUS_DIRECTIONS: dict[FocusDirection, str] = {
    FocusDirection.Unknown: "Unknown",
    FocusDirection.TowardSample: "Positive Toward Sample",
    FocusDirection.AwayFromSample: "Positive Away From Sample",
}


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
        # shown even if it's not allowed, e.g. "Undefined" until one is chosen
        combo.setPlaceholderText(str(prop.value))
        combo.setCurrentIndex(combo.findText(str(prop.value)))
        combo.currentTextChanged.connect(on_change)
        return combo

    fits = all(abs(v) < 2**31 for v in (prop.lower_limit, prop.upper_limit))
    if prop.has_limits and prop.property_type is PropertyType.Integer and fits:
        spin = QSpinBox()
        spin.setRange(int(prop.lower_limit), int(prop.upper_limit))
        with suppress(TypeError, ValueError):
            spin.setValue(int(float(prop.value)))
        _apply_when_settled(spin, on_change)
        return spin

    if prop.has_limits and prop.property_type is PropertyType.Float:
        dspin = QDoubleSpinBox()
        dspin.setRange(prop.lower_limit, prop.upper_limit)
        dspin.setDecimals(3)
        with suppress(TypeError, ValueError):
            dspin.setValue(float(prop.value))
        _apply_when_settled(dspin, on_change)
        return dspin

    line = QLineEdit(str(prop.value))

    def _on_edited() -> None:
        if line.text() != str(prop.value):  # not just Enter, or losing the focus
            on_change(line.text())

    line.editingFinished.connect(_on_edited)
    return line


# how long the value of a spin box must stay the same to be applied
SETTLE_MS = 500


def _apply_when_settled(
    spin: QSpinBox | QDoubleSpinBox, on_change: Callable[[str], None]
) -> None:
    """Apply the value once it stops changing, not at each step of the arrows.

    Each change of a pre-init value reloads the device, and a hub's peripherals.
    It's applied at once when the editing is finished, e.g. the focus is lost.
    """
    spin.setKeyboardTracking(False)  # nor at each key typed
    timer = QTimer(spin)
    timer.setSingleShot(True)
    timer.setInterval(SETTLE_MS)

    def apply() -> None:
        timer.stop()
        on_change(str(spin.value()))

    def apply_pending() -> None:
        if timer.isActive():
            apply()

    timer.timeout.connect(apply)
    spin.valueChanged.connect(timer.start)
    spin.editingFinished.connect(apply_pending)


class _WarningLabel(QLabel):
    """A label in the warning color, without a stylesheet.

    The color is set again if the palette is replaced, as an application's theme
    may do for every widget.
    """

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self._set_color()

    def _set_color(self) -> None:
        palette = self.palette()
        color = QColor(WARNING_COLOR)
        if palette.color(QPalette.ColorRole.WindowText) != color:
            palette.setColor(QPalette.ColorRole.WindowText, color)
            self.setPalette(palette)

    def changeEvent(self, a0: QEvent | None) -> None:
        super().changeEvent(a0)
        if a0 is not None and a0.type() in (
            QEvent.Type.PaletteChange,
            QEvent.Type.StyleChange,
        ):
            self._set_color()


class DeviceSetupPane(QGroupBox):
    """Settings of the selected device.

    For a device about to be added: its label, then its pre-init properties. For
    an installed one: the same settings, plus those saved with the configuration.
    """

    addRequested = Signal(str)  # label typed by the user
    addConfirmed = Signal()  # pre-init configured, finish adding
    addCancelled = Signal()
    peripheralsRequested = Signal(object)  # installed hub
    propertyChanged = Signal(object, str)  # (Property, new value)
    delayChanged = Signal(object, float)  # (Device, delay in ms)
    renameRequested = Signal(object, str)  # (Device, new label)
    stateLabelChanged = Signal(object, int, str)  # (Device, state, new label)
    focusDirectionChanged = Signal(object, object)  # (Device, FocusDirection)
    # ("Port" property, label of the serial device, its library)
    portSelected = Signal(object, str, str)
    initializeRequested = Signal(object)  # installed device that failed to load
    removeRequested = Signal(object)  # installed device

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._add_btn: QPushButton | None = None
        self._remove_btn: QPushButton | None = None
        # the installed device the buttons act on, and whether it failed
        self._buttons_for: tuple[Device, bool] | None = None

        self._body = QWidget()
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(self._body)
        # show the background of the group box, which differs in some styles
        self._body.setAutoFillBackground(False)
        if (viewport := scroll.viewport()) is not None:
            viewport.setAutoFillBackground(False)

        # the buttons, at the right below the scroll area so they are always visible
        self._footer = QHBoxLayout()
        self._footer.addStretch()

        layout = QVBoxLayout(self)
        layout.addWidget(scroll, 1)
        layout.addLayout(self._footer)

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

    def show_pending(
        self,
        dev: Device,
        serial_devices: Sequence[Device] = (),
        port_device: Device | None = None,
    ) -> None:
        """Device loaded but not yet initialized: configure its pre-init properties.

        If the device declares a "Port" property, `serial_devices` populates the
        port chooser and `port_device` (once loaded) contributes its own serial
        settings.
        """
        self._reset(dev.name)
        self._add_info(dev)
        self._add_section("Setup properties")
        self._add_properties(
            [p for p in dev.properties if p.is_pre_init], serial_devices
        )
        self._add_port_properties(port_device)

        cancel = QPushButton("Cancel")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.addCancelled.emit)
        confirm = QPushButton("Finish")
        confirm.setProperty("variant", "primary")
        # take the focus, on macOS too, from an editor with something typed in it
        confirm.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        confirm.clicked.connect(self.addConfirmed.emit)
        self._footer.addWidget(cancel)
        self._footer.addWidget(confirm)

        self._body_layout.addStretch()
        confirm.setDefault(True)  # of the dialog it's now in, if any

    def show_installed(
        self,
        dev: Device,
        serial_devices: Sequence[Device] = (),
        port_device: Device | None = None,
        error: str = "",
    ) -> None:
        """An installed device is selected: show the settings it is set up with.

        Those are not the runtime properties shown by a property browser. If the
        device failed to load with an `error`, only what may fix it is shown.
        """
        # the same buttons, e.g. after a rename, which a click on one of them can
        # cause: it would be deleted before the click is over
        buttons_for = (dev, bool(error))
        old = self._buttons_for
        keep = old is not None and old[0] is dev and old[1] == bool(error)
        self._reset(dev.name, keep_buttons=keep)
        if not keep:
            self._buttons_for = buttons_for
            self._add_installed_buttons(dev, error)
        self._add_info(dev)
        self._add_description(dev.description)
        if error:
            self._add_error(error)

        label_edit = QLineEdit(dev.name)

        def _commit_rename() -> None:
            if (new := label_edit.text().strip()) and new != dev.name:
                self.renameRequested.emit(dev, new)

        label_edit.editingFinished.connect(_commit_rename)
        self._add_form().addRow("Label:", label_edit)

        if setup_props := [p for p in dev.properties if p.is_pre_init]:
            self._add_section("Setup properties")
            self._add_properties(setup_props, serial_devices)
        else:
            none_lbl = QLabel("No setup properties required.")
            none_lbl.setEnabled(False)
            self._body_layout.addWidget(none_lbl)

        if error:
            self._add_port_properties(port_device)
            self._body_layout.addStretch()
            return

        # positions that can be given names, e.g. "10X" and "20X" for a turret
        if dev.device_type == DeviceType.StateDevice and dev.labels:
            self._add_section("State Labels")
            self._add_state_labels(dev)

        if dev.device_type == DeviceType.StageDevice:
            self._add_section("Focus")
            self._add_focus_direction(dev)

        self._add_port_properties(port_device)

        if dev.uses_delay:
            self._add_section("Timing")
            delay = QDoubleSpinBox()
            delay.setRange(0.0, 100_000.0)
            delay.setDecimals(1)
            delay.setSuffix(" ms")
            delay.setValue(dev.delay_ms)
            delay.valueChanged.connect(lambda v: self.delayChanged.emit(dev, v))
            self._add_form().addRow("Delay:", delay)

        self._body_layout.addStretch()

    # ── building blocks ───────────────────────────────────────────

    def _reset(self, title: str, *, keep_buttons: bool = False) -> None:
        """Clear the body and, unless asked to keep them, the buttons.

        Then set the pane title.
        """
        self.setTitle(title.replace("&", "&&"))  # not a mnemonic
        _clear_layout(self._body_layout)
        if keep_buttons:
            return
        _clear_layout(self._footer)
        self._footer.addStretch()
        self._add_btn = self._remove_btn = None
        self._buttons_for = None

    def _add_installed_buttons(self, dev: Device, error: str) -> None:
        if error:
            self._add_button(
                "Initialize",
                lambda: self.initializeRequested.emit(dev),
                "material-symbols:refresh-rounded",
            )
        elif dev.device_type is DeviceType.Hub:
            self._add_button(
                "Peripherals…", lambda: self.peripheralsRequested.emit(dev)
            )
        self._add_remove_button(dev)

    def _add_remove_button(self, dev: Device) -> None:
        """Add a button to remove `dev`, after the others."""
        self._remove_btn = QPushButton("Remove")
        self._remove_btn.setProperty("variant", "primary")
        self._remove_btn.setAutoDefault(False)
        # as the others, on macOS too: what is typed is applied first
        self._remove_btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._remove_btn.clicked.connect(lambda: self.removeRequested.emit(dev))
        self._footer.addWidget(self._remove_btn)
        self._update_icon()

    def _add_button(
        self,
        text: str,
        callback: Callable[[], None],
        icon: str = "material-symbols:add-link-rounded",
    ) -> None:
        """Add the main button, before the others that are added after it."""
        self._add_btn = QPushButton(text)
        self._add_btn_icon = icon
        self._add_btn.setProperty("variant", "primary")
        self._add_btn.setAutoDefault(False)
        self._add_btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)  # as "Finish"
        self._add_btn.clicked.connect(callback)
        self._footer.addWidget(self._add_btn)
        self._update_icon()

    def _update_icon(self) -> None:
        if (button := self._add_btn) is not None:
            set_button_icon(button, self._add_btn_icon, self.palette())
        if (button := self._remove_btn) is not None:
            set_button_icon(button, StandardIcon.DELETE, self.palette())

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

    def _add_error(self, error: str) -> None:
        label = _WarningLabel(f"This device failed to load:\n{error}")
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        self._body_layout.addWidget(label)

    def _add_state_labels(self, dev: Device) -> None:
        """Editable State/Label table for a state device."""
        table = QTableWidget(len(dev.labels), 2)
        table.setHorizontalHeaderLabels(["State", "Label"])
        if (hdr := table.horizontalHeader()) is not None:
            hdr.setStretchLastSection(True)
        if (vh := table.verticalHeader()) is not None:
            vh.setVisible(False)
        use_combo_row_height(table)
        table.setEditTriggers(
            QTableWidget.EditTrigger.DoubleClicked
            | QTableWidget.EditTrigger.EditKeyPressed
        )

        for state, label in enumerate(dev.labels):
            state_item = QTableWidgetItem(str(state))
            state_item.setFlags(state_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(state, 0, state_item)
            table.setItem(state, 1, QTableWidgetItem(label))

        def _on_item_changed(item: QTableWidgetItem) -> None:
            if item.column() == 1:
                self.stateLabelChanged.emit(dev, item.row(), item.text())

        table.itemChanged.connect(_on_item_changed)
        # fill the height, which the stretch at the end would otherwise take
        self._body_layout.addWidget(table, 1)

    def _add_focus_direction(self, dev: Device) -> None:
        """Focus direction chooser for a stage device."""
        combo = QComboBox()
        for direction, text in FOCUS_DIRECTIONS.items():
            combo.addItem(text, int(direction))
        combo.setCurrentIndex(max(combo.findData(int(dev.focus_direction)), 0))
        combo.currentIndexChanged.connect(
            lambda _: self.focusDirectionChanged.emit(
                dev, FocusDirection(combo.currentData())
            )
        )
        self._add_form().addRow("Focus Direction:", combo)

    def _add_properties(
        self, props: Sequence[Property], serial_devices: Sequence[Device] = ()
    ) -> None:
        form = self._add_form()
        for prop in props:
            editor: QWidget
            if prop.name == Keyword.Port and serial_devices:
                editor = self._port_chooser(prop, serial_devices)
            else:

                def _on_change(value: str, p: Property = prop) -> None:
                    self.propertyChanged.emit(p, value)

                editor = _editor_for(prop, _on_change)
            form.addRow(f"{prop.name}:", editor)

    def _add_port_properties(self, port: Device | None) -> None:
        """Add the settings of the serial `port` a device is connected to, if any."""
        if port is not None:
            self._add_section(f"Serial port — {port.name}")
            # only those are saved, as for a device
            setup = [p for p in port.properties if p.is_pre_init and not p.is_read_only]
            self._add_properties(setup)

    def _port_chooser(
        self, prop: Property, serial_devices: Sequence[Device]
    ) -> QComboBox:
        """Combo of available serial devices.

        MMCore only offers *loaded* serial devices as allowed values for "Port",
        so the choices come from the model's available devices instead.
        """
        combo = QComboBox()
        combo.addItem("", "")
        for dev in serial_devices:
            combo.addItem(dev.name, dev.library)
        if combo.findText(prop.value) < 0:  # not available here
            combo.addItem(prop.value, "")
        combo.setCurrentText(prop.value)
        combo.currentIndexChanged.connect(
            lambda _: self.portSelected.emit(
                prop, combo.currentText(), combo.currentData()
            )
        )
        return combo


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
