"""Device list panes (available, installed, default) and what all panes share."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pymmcore_plus import DeviceType, Keyword
from qtpy.QtCore import QSize, Qt, Signal
from qtpy.QtGui import QPalette
from qtpy.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from superqt.iconify import QIconifyIcon
from superqt.utils import signals_blocked

from pymmcore_widgets._util import use_combo_row_height

if TYPE_CHECKING:
    from collections.abc import Container, Mapping, Sequence

    from pymmcore_plus.model import AvailableDevice, Device

# (Core property, row title, device type that can fill it)
CORE_ROLES: tuple[tuple[str, str, DeviceType], ...] = (
    (Keyword.CoreXYStage.value, "XY Stage", DeviceType.XYStage),
    (Keyword.CoreFocus.value, "Focus Stage", DeviceType.Stage),
    (Keyword.CoreCamera.value, "Camera", DeviceType.Camera),
    (Keyword.CoreShutter.value, "Shutter", DeviceType.Shutter),
    (Keyword.CoreAutoFocus.value, "Autofocus", DeviceType.AutoFocus),
    (Keyword.CoreSLM.value, "SLM", DeviceType.SLM),
    (Keyword.CoreGalvo.value, "Galvo", DeviceType.Galvo),
    (Keyword.CoreImageProcessor.value, "Image Processor", DeviceType.ImageProcessor),
)

WARNING_ICON = "mdi:alert-circle-outline"
WARNING_COLOR = "orange"


def set_button_icon(button: QPushButton, key: str, palette: QPalette) -> None:
    """Draw the icon `key` on `button`, in the text color of `palette`."""
    color = palette.color(QPalette.ColorGroup.Active, QPalette.ColorRole.ButtonText)
    button.setIcon(QIconifyIcon(key, color=color.name()))


def unique_label(base: str, taken: Container[str]) -> str:
    """Return `base`, suffixed if needed, so it isn't already in `taken`."""
    label, i = base, 2
    while label in taken:
        label, i = f"{base}-{i}", i + 1
    return label


class _DeviceTable(QTableWidget):
    """Read-only table with single full-row selection."""

    def __init__(self, headers: Sequence[str], parent: QWidget | None = None) -> None:
        super().__init__(0, len(headers), parent)
        self.setHorizontalHeaderLabels(list(headers))
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        # `is not None`: a QHeaderView with no sections is falsy
        if (vh := self.verticalHeader()) is not None:
            vh.setVisible(False)
        use_combo_row_height(self)
        if (hh := self.horizontalHeader()) is not None:
            hh.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
            hh.setHighlightSections(False)

    def selected_object(self) -> Any | None:
        """Return the object attached to the selected row, if any."""
        for item in self.selectedItems():
            if first := self.item(item.row(), 0):
                return first.data(Qt.ItemDataRole.UserRole)
        return None

    def add_row(self, values: Sequence[str], obj: Any, tooltip: str = "") -> None:
        """Append a row, attaching `obj` to its first cell."""
        row = self.rowCount()
        self.insertRow(row)
        for col, text in enumerate(values):
            item = QTableWidgetItem(text)
            if tooltip:
                item.setToolTip(tooltip)
            if col == 0:
                item.setData(Qt.ItemDataRole.UserRole, obj)
            self.setItem(row, col, item)


class _FilterEdit(QLineEdit):
    """Line edit that stays wide enough for its placeholder text."""

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        text_width = self.fontMetrics().horizontalAdvance(self.placeholderText())
        return QSize(hint.width() + text_width, hint.height())


class AvailableDevicesPane(QGroupBox):
    """Every device offered by the installed device adapters."""

    deviceSelected = Signal(object)  # AvailableDevice | None

    HEADERS = ("Module", "Adapter", "Type")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Available Devices", parent)
        self._devices: list[AvailableDevice] = []
        self._hub_libraries: set[str] = set()

        self._filter = _FilterEdit()
        self._filter.setPlaceholderText("Filter devices…")
        self._filter.setClearButtonEnabled(True)
        self._filter.textChanged.connect(self._apply_filter)

        self._type = QComboBox()
        self._type.currentIndexChanged.connect(self._apply_filter)

        # off by default: a hub is normally added first, then its peripherals
        self._hub_children = QCheckBox("Show hub children")
        self._hub_children.setToolTip(
            "Uncheck to collapse each hub library down to just its hub device."
        )
        self._hub_children.toggled.connect(self._apply_filter)

        self._table = _DeviceTable(self.HEADERS)
        self._table.itemSelectionChanged.connect(self._on_selection_changed)

        filters = QHBoxLayout()
        filters.addWidget(self._filter, 1)
        filters.addWidget(self._type)
        filters.addWidget(self._hub_children)
        # the macOS style would add a margin around these, making the row taller
        for control in (self._type, self._hub_children):
            control.setAttribute(Qt.WidgetAttribute.WA_LayoutUsesWidgetRect)

        layout = QVBoxLayout(self)
        layout.addLayout(filters)
        layout.addWidget(self._table, 1)

    # ── data ──────────────────────────────────────────────────────

    def set_devices(self, devices: Sequence[AvailableDevice]) -> None:
        """Show `devices`, grouped by library with the hub first."""
        self._devices = sorted(
            devices,
            key=lambda d: (
                d.library.lower(),
                d.device_type is not DeviceType.Hub,
                d.adapter_name.lower(),
            ),
        )
        self._hub_libraries = {
            d.library for d in self._devices if d.device_type is DeviceType.Hub
        }
        self._rebuild_types()
        self._rebuild_table()
        self._apply_filter()

    def _is_hub_child(self, dev: AvailableDevice) -> bool:
        """Whether `dev` is reachable as a peripheral rather than on its own."""
        # `library_hub` is only set for devices found by querying a loaded hub, so
        # fall back to the library: one that has a hub offers its other devices as
        # peripherals of that hub
        return dev.library_hub is not None or (
            dev.device_type is not DeviceType.Hub and dev.library in self._hub_libraries
        )

    def _rebuild_types(self) -> None:
        current = self._type.currentData()
        with signals_blocked(self._type):
            self._type.clear()
            self._type.addItem("All Types", None)
            types = {d.device_type for d in self._devices}
            for dev_type in sorted(types, key=lambda t: t.name):
                self._type.addItem(dev_type.name, dev_type)
            self._type.setCurrentIndex(max(self._type.findData(current), 0))

    def _rebuild_table(self) -> None:
        self._table.setRowCount(0)
        for dev in self._devices:
            self._table.add_row(self._row_values(dev), dev, dev.description)

    def _row_values(self, dev: AvailableDevice) -> tuple[str, str, str]:
        """Return the text of each column for `dev`."""
        adapter = dev.adapter_name
        if dev.library_hub is not None:
            adapter = f"[{dev.library_hub.adapter_name}] {adapter}"
        return dev.library, adapter, dev.device_type.name

    # ── filtering ─────────────────────────────────────────────────

    def _apply_filter(self) -> None:
        terms = self._filter.text().lower().split()
        dev_type = self._type.currentData()
        show_children = self._hub_children.isChecked()

        for row, dev in enumerate(self._devices):
            hidden = (
                (dev_type is not None and dev.device_type != dev_type)
                or (self._is_hub_child(dev) and not show_children)
                or not self._matches(row, terms)
            )
            self._table.setRowHidden(row, hidden)

    def _matches(self, row: int, terms: Sequence[str]) -> bool:
        haystack = " ".join(
            item.text().lower()
            for col in range(self._table.columnCount())
            if (item := self._table.item(row, col))
        )
        return all(term in haystack for term in terms)

    # ── selection ─────────────────────────────────────────────────

    def clear_selection(self) -> None:
        """Deselect whatever row is currently selected, if any."""
        self._table.clearSelection()

    def _on_selection_changed(self) -> None:
        self.deviceSelected.emit(self._table.selected_object())


class InstalledDevicesPane(QGroupBox):
    """Devices currently part of the configuration."""

    deviceSelected = Signal(object)  # Device | None
    removeRequested = Signal(object)  # Device

    HEADERS = ("Label", "Adapter", "Type")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Installed Devices", parent)

        self._table = _DeviceTable(self.HEADERS)
        self._table.itemSelectionChanged.connect(self._on_selection_changed)

        self._remove_btn = QPushButton("Remove")
        self._remove_btn.setProperty("variant", "danger")
        self._remove_btn.setAutoDefault(False)
        self._remove_btn.setEnabled(False)
        self._remove_btn.clicked.connect(self._emit_remove)

        bottom = QHBoxLayout()
        bottom.addStretch()
        bottom.addWidget(self._remove_btn)

        layout = QVBoxLayout(self)
        layout.addWidget(self._table, 1)
        layout.addLayout(bottom)

    def set_devices(
        self, devices: Sequence[Device], errors: Mapping[Device, str]
    ) -> None:
        """Show `devices`, keeping the selected label selected.

        A device in `errors` is shown with its error.
        """
        selected = getattr(self._table.selected_object(), "name", None)
        self._table.setRowCount(0)
        for dev in devices:
            self._table.add_row(
                (dev.name, dev.adapter_name, dev.device_type.name),
                dev,
                errors.get(dev, dev.description),
            )
            row = self._table.rowCount() - 1
            if dev in errors and (item := self._table.item(row, 0)):
                item.setIcon(QIconifyIcon(WARNING_ICON, color=WARNING_COLOR))
            if dev.name == selected:
                self._table.selectRow(row)

    def clear_selection(self) -> None:
        """Deselect whatever row is currently selected, if any."""
        self._table.clearSelection()

    def _on_selection_changed(self) -> None:
        dev = self._table.selected_object()
        self._remove_btn.setEnabled(dev is not None)
        self.deviceSelected.emit(dev)

    def selected_device(self) -> Device | None:
        """Return the selected device, if any."""
        return self._table.selected_object()

    def _emit_remove(self) -> None:
        if (dev := self._table.selected_object()) is not None:
            self.removeRequested.emit(dev)


class CoreRolesPane(QGroupBox):
    """Which device fills each Core role."""

    roleChanged = Signal(str, str)  # Core property, device label (or "1"/"0")

    HEADERS = ("Role", "Device")
    AUTO_SHUTTER = Keyword.CoreAutoShutter.value
    ROLES = frozenset({*(role for role, *_ in CORE_ROLES), AUTO_SHUTTER})

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Default Devices", parent)

        self._table = QTableWidget(len(CORE_ROLES) + 1, len(self.HEADERS))
        self._table.setHorizontalHeaderLabels(list(self.HEADERS))
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        use_combo_row_height(self._table)
        self._table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._table.setWordWrap(False)
        if (vh := self._table.verticalHeader()) is not None:
            vh.setVisible(False)
        if (hh := self._table.horizontalHeader()) is not None:
            hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            hh.setHighlightSections(False)

        # not a device, but a Core setting saved alongside the roles
        self._auto_shutter = QComboBox()
        self._auto_shutter.addItem("Enabled", "1")
        self._auto_shutter.addItem("Disabled", "0")
        self._auto_shutter.setToolTip(
            "Open the default shutter for each exposure and close it afterwards."
        )
        self._auto_shutter.currentIndexChanged.connect(
            lambda _: self.roleChanged.emit(
                self.AUTO_SHUTTER, self._auto_shutter.currentData()
            )
        )

        self._combos: dict[str, QComboBox] = {}
        rows: list[tuple[str, QComboBox]] = []
        for role, title, _ in CORE_ROLES:
            combo = QComboBox()
            combo.setPlaceholderText("(none)")
            combo.currentIndexChanged.connect(
                lambda _, r=role, c=combo: self.roleChanged.emit(r, c.currentData())
            )
            self._combos[role] = combo
            rows.append((title, combo))
            if role == Keyword.CoreShutter:
                rows.append(("Auto Shutter", self._auto_shutter))
        for row, (title, combo) in enumerate(rows):
            self._table.setItem(row, 0, QTableWidgetItem(title))
            self._table.setCellWidget(row, 1, combo)

        layout = QVBoxLayout(self)
        layout.addWidget(self._table, 1)

    def set_roles(
        self, candidates: Mapping[str, Sequence[str]], current: Mapping[str, str]
    ) -> None:
        """Offer `candidates` for each role, showing `current` as selected.

        A role nothing can fill shows a disabled "(none)" rather than vanishing,
        so the list keeps the same shape as devices come and go.
        """
        for role, combo in self._combos.items():
            labels = candidates.get(role, ())
            items = [(label, label) for label in labels] or [("(none)", "")]
            n = combo.count()
            shown = [(combo.itemText(i), combo.itemData(i)) for i in range(n)]
            with signals_blocked(combo):
                # only rebuild when the choices changed: this also runs from the
                # combo's own currentIndexChanged (via the core's propertyChanged)
                if shown != items:
                    combo.clear()
                    for text, data in items:
                        combo.addItem(text, data)
                # none of them, shown as the placeholder, if nothing fills the role
                index = combo.findData(current.get(role, ""))
                combo.setCurrentIndex(index if labels else 0)
            combo.setEnabled(bool(labels))
        auto_shutter = current.get(self.AUTO_SHUTTER, "1")
        with signals_blocked(self._auto_shutter):
            self._auto_shutter.setCurrentIndex(
                max(self._auto_shutter.findData(auto_shutter), 0)
            )
