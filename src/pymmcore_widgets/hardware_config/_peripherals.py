"""Choice and setup of the hub's devices to add."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from qtpy.QtCore import Qt
from qtpy.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from superqt.utils import signals_blocked

from pymmcore_widgets._util import use_combo_row_height

from ._panes import unique_label
from ._setup_pane import DeviceSetupPane

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pymmcore_plus.model import AvailableDevice, Device, Microscope


class PeripheralsDialog(QDialog):
    """Pick which of a hub's peripherals to add.

    Labels are editable; the returned devices are already parented to the hub.
    """

    HEADERS = ("Label", "Adapter", "Description")

    def __init__(
        self, hub: Device, model: Microscope, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._hub = hub
        self.setWindowTitle(f"Add {hub.name} peripherals")

        self._table = QTableWidget(0, len(self.HEADERS), self)
        self._table.setHorizontalHeaderLabels(list(self.HEADERS))
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._table.itemChanged.connect(self._sync_select_all)
        # `is not None`: a QHeaderView with no sections is falsy
        if (vh := self._table.verticalHeader()) is not None:
            vh.setVisible(False)
        use_combo_row_height(self._table)
        if (hh := self._table.horizontalHeader()) is not None:
            hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)

        self._select_all = QCheckBox("Select all")
        self._select_all.setTristate(True)
        self._select_all.clicked.connect(self._on_select_all)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        bottom = QHBoxLayout()
        bottom.addWidget(self._select_all)
        bottom.addStretch()
        bottom.addWidget(buttons)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"{hub.name} provides these peripherals:"))
        layout.addWidget(self._table, 1)
        layout.addLayout(bottom)

        self._populate(model)
        metrics = self.fontMetrics()
        self.resize(metrics.averageCharWidth() * 80, metrics.lineSpacing() * 22)

    def _populate(self, model: Microscope) -> None:
        peripherals = list(self._hub.available_peripherals(model))
        self._table.setRowCount(len(peripherals))
        taken = {d.name for d in model.devices}
        for row, child in enumerate(peripherals):
            label = QTableWidgetItem(unique_label(child.adapter_name, taken))
            taken.add(label.text())
            label.setFlags(
                Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEditable
                | Qt.ItemFlag.ItemIsEnabled
            )
            label.setData(Qt.ItemDataRole.UserRole, child)
            label.setCheckState(Qt.CheckState.Unchecked)
            self._table.setItem(row, 0, label)

            for col, text in ((1, child.adapter_name), (2, child.description)):
                item = QTableWidgetItem(text)
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                self._table.setItem(row, col, item)

    # ── results ───────────────────────────────────────────────────

    def selected_peripherals(self) -> Iterator[Device]:
        """Yield a `Device` for each checked row, parented to the hub."""
        for row in range(self._table.rowCount()):
            item = self._table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                child = cast("AvailableDevice", item.data(Qt.ItemDataRole.UserRole))
                label = item.text().strip()
                yield child.replace(name=label, parent_label=self._hub.name)

    def has_peripherals(self) -> bool:
        """Whether the hub offered anything at all."""
        return bool(self._table.rowCount())

    # ── select-all plumbing ───────────────────────────────────────

    def _on_select_all(self) -> None:
        state = (
            Qt.CheckState.Checked
            if self._select_all.checkState() != Qt.CheckState.Unchecked
            else Qt.CheckState.Unchecked
        )
        self._select_all.setCheckState(state)
        with signals_blocked(self._table):
            for row in range(self._table.rowCount()):
                if item := self._table.item(row, 0):
                    item.setCheckState(state)

    def _sync_select_all(self) -> None:
        checked = sum(1 for _ in self.selected_peripherals())
        if checked == 0:
            state = Qt.CheckState.Unchecked
        elif checked == self._table.rowCount():
            state = Qt.CheckState.Checked
        else:
            state = Qt.CheckState.PartiallyChecked
        self._select_all.setCheckState(state)


class PeripheralSetupDialog(QDialog):
    """Ask for the pre-init properties of a loaded peripheral.

    They are set in the model only: they apply when the peripheral is initialized.
    """

    def __init__(self, dev: Device, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Set up {dev.name}")

        self._setup = DeviceSetupPane(self)
        self._setup.propertyChanged.connect(
            lambda prop, value: setattr(prop, "value", value)
        )
        self._setup.addConfirmed.connect(self.accept)
        self._setup.addCancelled.connect(self.reject)
        self._setup.show_pending(dev)

        layout = QVBoxLayout(self)
        layout.addWidget(self._setup)
        metrics = self.fontMetrics()
        self.resize(metrics.averageCharWidth() * 60, metrics.lineSpacing() * 22)
