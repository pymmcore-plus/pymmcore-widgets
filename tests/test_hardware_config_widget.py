from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import Mock, patch

import pytest
from pymmcore_plus import CMMCorePlus, DeviceType, FocusDirection
from pymmcore_plus.model import Device, Microscope, Property
from qtpy.QtCore import QCoreApplication, QEvent, QSize, Qt
from qtpy.QtGui import QColor, QPalette
from qtpy.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QWidget,
)

from pymmcore_widgets import HardwareConfigWidget
from pymmcore_widgets._util import combo_box_height
from pymmcore_widgets.hardware_config._panes import unique_label
from pymmcore_widgets.hardware_config._peripherals import PeripheralsDialog

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pytestqt.qtbot import QtBot


def _needs(pr: str) -> pytest.MarkDecorator:
    """Mark a test that needs a pymmcore-plus fix that may not be released yet."""
    return pytest.mark.xfail(strict=False, reason=f"needs pymmcore-plus {pr}")


@pytest.fixture
def wdg(global_mmcore: CMMCorePlus, qtbot: QtBot) -> HardwareConfigWidget:
    widget = HardwareConfigWidget(mmcore=global_mmcore)
    qtbot.addWidget(widget)
    return widget


@pytest.fixture(autouse=True)
def warning() -> Iterator[Mock]:
    """Record the warnings, which would otherwise wait for the user."""
    with patch.object(QMessageBox, "warning") as mock:
        yield mock


def _select_available(wdg: HardwareConfigWidget, adapter: str) -> None:
    """Select an adapter of the demo library, all of them children of its hub."""
    pane = wdg._available
    pane._hub_children.setChecked(True)
    for row, dev in enumerate(pane._devices):
        if (dev.library, dev.adapter_name) == ("DemoCamera", adapter):
            pane._table.selectRow(row)
            return
    raise AssertionError(f"{adapter!r} is not available")


def _add(wdg: HardwareConfigWidget, adapter: str, label: str) -> Device:
    _select_available(wdg, adapter)
    wdg._begin_add(label)
    wdg._finish_add()
    return wdg.model.get_device(label)


def _begin_add_dcam(wdg: HardwareConfigWidget) -> Device:
    """Start adding a camera, which waits for its pre-init properties."""
    _select_available(wdg, "DCam")
    wdg._setup._add_btn.click()
    assert wdg._pending is not None
    assert wdg._setup._title.text() == wdg._pending.name
    return wdg._pending


def _installed_labels(wdg: HardwareConfigWidget) -> list[str]:
    table = wdg._installed._table
    return [table.item(row, 0).text() for row in range(table.rowCount())]


def _select_installed(wdg: HardwareConfigWidget, label: str) -> None:
    wdg._installed._table.selectRow(_installed_labels(wdg).index(label))


def _button(wdg: QWidget, text: str) -> QPushButton:
    return next(b for b in wdg.findChildren(QPushButton) if b.text() == text)


def _delete_old_widgets() -> None:
    """Delete what the setup pane showed before."""
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)


def _visible_rows(wdg: HardwareConfigWidget) -> list[tuple[str, str]]:
    pane = wdg._available
    return [
        (dev.library, dev.adapter_name)
        for row, dev in enumerate(pane._devices)
        if not pane._table.isRowHidden(row)
    ]


# ---------------------------- panes ----------------------------


def test_lists_the_devices(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    loaded = [d for d in global_mmcore.getLoadedDevices() if d != "Core"]
    assert _installed_labels(wdg) == loaded

    # hub children are hidden by default
    assert ("DemoCamera", "DHub") in _visible_rows(wdg)
    assert ("DemoCamera", "DCam") not in _visible_rows(wdg)
    wdg._available._hub_children.setChecked(True)
    assert ("DemoCamera", "DCam") in _visible_rows(wdg)


def test_filter_available_devices(wdg: HardwareConfigWidget) -> None:
    pane = wdg._available
    assert pane._type.itemText(0) == "All Types"
    pane._hub_children.setChecked(True)

    pane._filter.setText("demo dca")
    assert set(_visible_rows(wdg)) == {("DemoCamera", "DCam")}
    pane._filter.setText("demo stage")
    stages = set(_visible_rows(wdg))
    assert {("DemoCamera", "DStage"), ("DemoCamera", "DXYStage")} <= stages
    pane._type.setCurrentIndex(pane._type.findText(DeviceType.XYStage.name))
    assert set(_visible_rows(wdg)) == {("DemoCamera", "DXYStage")}

    # the type stays selected when the list is refreshed
    wdg._refresh_available()
    assert pane._type.currentText() == DeviceType.XYStage.name
    assert set(_visible_rows(wdg)) == {("DemoCamera", "DXYStage")}


def test_table_rows_are_as_tall_as_a_combo_box(wdg: HardwareConfigWidget) -> None:
    for pane in (wdg._available, wdg._installed, wdg._roles):
        table = pane._table
        assert table.verticalHeader().isHidden()
        assert table.rowCount()
        assert table.rowHeight(0) == combo_box_height(table) + 1  # the grid line


def test_tables_are_aligned_and_filter_stays_usable(
    wdg: HardwareConfigWidget, qtbot: QtBot
) -> None:
    wdg.resize(1800, 800)
    wdg.show()
    qtbot.waitExposed(wdg)

    panes = (wdg._available, wdg._installed, wdg._roles)

    def aligned() -> bool:
        tops = {p._table.mapTo(wdg, p._table.rect().topLeft()).y() for p in panes}
        return len(tops) == 1

    sizes = wdg._splitter.sizes()
    for size, part in zip(sizes, wdg._SPLIT, strict=True):
        assert size == pytest.approx(sum(sizes) * part / sum(wdg._SPLIT), abs=3)
    assert aligned()

    font = wdg.font()
    for factor in (2, 0.8, 1.5):
        font.setPointSizeF(wdg.font().pointSizeF() * factor)
        wdg.setFont(font)
        qtbot.waitUntil(aligned)

    # as narrow as it gets, the pane leaves room to type in the filter
    pane = wdg._available
    narrowest = pane.minimumSizeHint().width()
    wdg._splitter.setSizes([narrowest, *sizes[1:]])
    assert pane._filter.width() >= 100


@pytest.mark.parametrize("label, unique", [("Cam", "Cam"), ("XY", "XY-3")])
def test_unique_label(label: str, unique: str) -> None:
    assert unique_label(label, {"XY", "XY-2"}) == unique


def test_icons_follow_the_palette(wdg: HardwareConfigWidget) -> None:
    _select_available(wdg, "DCam")
    buttons = [_button(wdg._setup, "Add Device")]

    for name in ("#ff0000", "#0000ff"):
        palette = wdg.palette()
        palette.setColor(QPalette.ColorRole.ButtonText, QColor(name))
        wdg.setPalette(palette)
        for button in buttons:
            image = button.icon().pixmap(QSize(16, 16)).toImage()
            assert image.pixelColor(image.rect().center()).name() == name


# ---------------------------- adding and removing ----------------------------


def test_add_device(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    pending = _begin_add_dcam(wdg)
    assert pending.name == "DCam"  # the suggested label
    assert "DCam" not in _installed_labels(wdg)

    prop = pending.get_property("MaximumExposureMs")
    wdg._setup.propertyChanged.emit(prop, "5000")
    _button(wdg._setup, "Finish").click()

    assert "DCam" in _installed_labels(wdg)
    assert wdg._pending is None
    assert wdg._setup._title.text() == "DCam"
    assert wdg.model.get_device("DCam").initialized
    assert float(global_mmcore.getProperty("DCam", "MaximumExposureMs")) == 5000


def test_cancel_adding(wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus) -> None:
    _begin_add_dcam(wdg)
    _button(wdg._setup, "Cancel").click()
    assert "DCam" not in global_mmcore.getLoadedDevices()
    # it can be added again
    assert wdg._setup._add_btn.text() == "Add Device"


@pytest.mark.parametrize("label", ["", "Camera", "Other"])
def test_invalid_label(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock, label: str
) -> None:
    global_mmcore.loadDevice("Other", "DemoCamera", "DCam")  # not by the widget
    before = global_mmcore.getLoadedDevices()
    _select_available(wdg, "DCam")
    wdg._begin_add(label)
    warning.assert_called_once()
    assert wdg._pending is None
    assert global_mmcore.getLoadedDevices() == before


def test_failed_load(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    _select_available(wdg, "DXYStage")
    with patch.object(Device, "update_from_core", side_effect=RuntimeError("no")):
        wdg._begin_add("Stage")
    warning.assert_called_once()
    assert wdg._pending is None
    assert "Stage" not in global_mmcore.getLoadedDevices()


def test_failed_initialization_can_be_retried(
    wdg: HardwareConfigWidget, warning: Mock
) -> None:
    dev = _begin_add_dcam(wdg)
    with patch.object(wdg, "_initialize_device", side_effect=RuntimeError("no")):
        wdg._finish_add()
    warning.assert_called_once()
    assert wdg._pending is dev
    assert dev.name not in _installed_labels(wdg)

    wdg._finish_add()
    assert dev.name in _installed_labels(wdg)


def test_selecting_another_available_device_abandons_a_pending_add(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    pending = _begin_add_dcam(wdg)
    _select_available(wdg, "DStateDevice")
    assert pending.name not in global_mmcore.getLoadedDevices()
    assert wdg._pending is None
    assert wdg._setup._title.text() == "DStateDevice"


def test_selecting_an_installed_device_abandons_a_pending_add(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    pending = _begin_add_dcam(wdg)
    _select_installed(wdg, "XY")
    assert pending.name not in global_mmcore.getLoadedDevices()
    assert wdg._pending is None
    assert wdg._setup._title.text() == "XY"
    # only one of the lists has a selection
    assert wdg._available._table.selected_object() is None


def test_reloading_abandons_a_pending_add(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    pending = _begin_add_dcam(wdg)
    wdg.reloadModel()
    assert pending.name not in global_mmcore.getLoadedDevices()
    assert wdg._pending is None
    assert wdg._setup._title.text() == "Device Setup"


def test_remove_device(wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus) -> None:
    assert not wdg._installed._remove_btn.isEnabled()
    _select_installed(wdg, "Camera")
    wdg._installed._remove_btn.click()
    assert "Camera" not in global_mmcore.getLoadedDevices()
    assert "Camera" not in _installed_labels(wdg)
    assert not wdg._installed._remove_btn.isEnabled()


def test_adding_and_removing_devices_fills_the_roles(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    """MMCore assigns no role to devices added one by one, so the widget does."""
    global_mmcore.unloadAllDevices()
    wdg.reloadModel()
    assert global_mmcore.getXYStageDevice() == ""

    first = _add(wdg, "DXYStage", "XY1")
    assert global_mmcore.getXYStageDevice() == "XY1"
    # a second one doesn't replace it
    _add(wdg, "DXYStage", "XY2")
    assert global_mmcore.getXYStageDevice() == "XY1"

    wdg._on_remove_requested(first)
    assert global_mmcore.getXYStageDevice() == "XY2"


# ---------------------------- pre-init properties ----------------------------


def test_editing_pre_init_properties_of_an_installed_device(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    """The device is reloaded each time, without losing its settings."""
    global_mmcore.setDeviceDelayMs("StateDev", 12)
    global_mmcore.setCameraDevice("Camera")
    wdg.reloadModel()

    # the editors hold the property they were created with
    for label, name, values in (
        ("Camera", "MaximumExposureMs", ("5000", "6000")),
        ("StateDev", "Number of positions", ("6", "4")),
    ):
        prop = wdg.model.get_device(label).get_property(name)
        for value in values:
            wdg._setup.propertyChanged.emit(prop, value)
            assert float(global_mmcore.getProperty(label, name)) == float(value)

    warning.assert_not_called()
    assert global_mmcore.getCameraDevice() == "Camera"
    assert global_mmcore.getParentLabel("Camera") == "DHub"
    assert global_mmcore.getDeviceDelayMs("StateDev") == 12
    assert wdg.model.get_device("StateDev").delay_ms == 12


def test_failed_property_change(wdg: HardwareConfigWidget, warning: Mock) -> None:
    prop = wdg.model.get_device("Camera").get_property("MaximumExposureMs")
    with patch.object(wdg, "_initialize_device", side_effect=RuntimeError("no")):
        wdg._setup.propertyChanged.emit(prop, "5000")
    warning.assert_called_once()


@pytest.mark.parametrize("label", ["Camera", "XY", "Z", "Objective", "DHub"])
def test_show_installed_devices(wdg: HardwareConfigWidget, label: str) -> None:
    _select_installed(wdg, label)
    assert wdg._setup._title.text() == label


# ---------------------------- core events ----------------------------


def test_follows_the_configuration_of_the_core(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    global_mmcore.unloadAllDevices()
    global_mmcore.events.systemConfigurationLoaded.emit()
    assert _installed_labels(wdg) == []


def test_deleted_widget_ignores_the_core(
    qtbot: QtBot, global_mmcore: CMMCorePlus
) -> None:
    wdg = HardwareConfigWidget(mmcore=global_mmcore)
    wdg._reload = reload = Mock()
    wdg._refresh_roles = refresh_roles = Mock()
    wdg.deleteLater()
    QCoreApplication.sendPostedEvents(wdg, QEvent.Type.DeferredDelete.value)

    global_mmcore.events.systemConfigurationLoaded.emit()
    global_mmcore.events.propertyChanged.emit("Core", "Focus", "Z1")
    QCoreApplication.processEvents()
    reload.assert_not_called()
    refresh_roles.assert_not_called()


# ---------------------------- hubs ----------------------------


@pytest.mark.parametrize("label", ["DHub", "Camera"])
def test_hub_offers_its_peripherals(wdg: HardwareConfigWidget, label: str) -> None:
    _select_installed(wdg, label)
    button = wdg._setup._add_btn
    if label == "DHub":
        # where the button to add a device is
        assert button.text() == "Peripherals…"
        layout = wdg._setup._body_layout
        assert layout.itemAt(layout.count() - 1).widget() is button
    else:
        assert button is None


@pytest.mark.parametrize("accept", [True, False])
def test_add_peripherals(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, qtbot: QtBot, accept: bool
) -> None:
    wdg._on_remove_requested(wdg.model.get_device("Camera"))
    _select_installed(wdg, "DHub")
    before = set(_installed_labels(wdg))

    def choose_camera(dialog: PeripheralsDialog) -> int:
        table = dialog._table
        adapters = [table.item(row, 1).text() for row in range(table.rowCount())]
        assert "DStage" not in adapters  # already installed on this hub
        item = table.item(adapters.index("DCam"), 0)
        item.setText("AddedCamera")
        item.setCheckState(Qt.CheckState.Checked)
        assert dialog._select_all.checkState() == Qt.CheckState.PartiallyChecked
        return QDialog.DialogCode.Accepted if accept else QDialog.DialogCode.Rejected

    with patch.object(PeripheralsDialog, "exec", choose_camera):
        wdg._setup._add_btn.click()

    expected = before | {"AddedCamera"} if accept else before
    assert set(_installed_labels(wdg)) == expected
    assert set(global_mmcore.getLoadedDevices()) - {"Core"} == expected
    if accept:
        assert global_mmcore.getParentLabel("AddedCamera") == "DHub"
        assert global_mmcore.getCameraDevice() == "AddedCamera"
        assert wdg.model.get_device("AddedCamera").initialized


def test_peripherals_select_all(wdg: HardwareConfigWidget, qtbot: QtBot) -> None:
    dialog = PeripheralsDialog(wdg.model.get_device("DHub"), wdg.model)
    qtbot.addWidget(dialog)
    table = dialog._table
    assert table.verticalHeader().isHidden()
    assert table.rowHeight(0) == combo_box_height(table) + 1  # the grid line
    labels = [table.item(row, 0).text() for row in range(table.rowCount())]
    assert not set(labels) & set(_installed_labels(wdg))

    dialog._select_all.click()
    assert [d.name for d in dialog.selected_peripherals()] == labels
    assert all(d.parent_label == "DHub" for d in dialog.selected_peripherals())
    dialog._select_all.click()
    assert not list(dialog.selected_peripherals())


def test_failed_peripherals_are_listed(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    before = _installed_labels(wdg)

    def select_all(dialog: PeripheralsDialog) -> int:
        dialog._select_all.click()
        return QDialog.DialogCode.Accepted

    with (
        patch.object(PeripheralsDialog, "exec", select_all),
        patch.object(wdg, "_initialize_device", side_effect=RuntimeError("no")),
    ):
        wdg._add_peripherals(wdg.model.get_device("DHub"))
    assert "could not be added" in warning.call_args.args[2]
    assert _installed_labels(wdg) == before
    assert set(global_mmcore.getLoadedDevices()) - {"Core"} == set(before)


def test_hub_without_peripherals(wdg: HardwareConfigWidget, warning: Mock) -> None:
    with patch.object(Device, "available_peripherals", return_value=[]):
        wdg._add_peripherals(wdg.model.get_device("DHub"))
    warning.assert_called_once()


def test_added_hub_offers_its_peripherals(wdg: HardwareConfigWidget) -> None:
    with patch.object(PeripheralsDialog, "exec", return_value=0) as exec_:
        _add(wdg, "DHub", "DHub-2")
    exec_.assert_called_once()


@_needs("PLUS-4 (peripherals are linked by hub label)")
def test_hub_with_any_label_has_peripherals(wdg: HardwareConfigWidget) -> None:
    wdg._on_remove_requested(wdg.model.get_device("DHub"))
    with patch.object(PeripheralsDialog, "exec", return_value=0) as exec_:
        _add(wdg, "DHub", "MyHub")
    exec_.assert_called_once()


def test_removing_a_hub_removes_its_peripherals(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    wdg._on_remove_requested(wdg.model.get_device("DHub"))
    remaining = set(global_mmcore.getLoadedDevices())
    assert not remaining & {"DHub", "Camera", "XY", "Z"}
    assert {"DHub1", "Z1"} <= remaining


# ---------------------------- serial ports ----------------------------


class _PortProperty(Property):
    """The "Port" of a demo device, which the core knows nothing about."""

    def apply_to_core(self, *args: object, **kwargs: object) -> None:
        pass


# any device can play the port, as far as the core is concerned
PORT = Device(
    name="DShutter",
    library="DemoCamera",
    adapter_name="DShutter",
    device_type=DeviceType.Serial,
)


@pytest.fixture
def with_port(wdg: HardwareConfigWidget) -> Iterator[HardwareConfigWidget]:
    """A widget with an available port, and a pending device with a "Port"."""
    with patch.object(Microscope, "available_serial_devices", [PORT]):
        dev = _begin_add_dcam(wdg)
        dev.properties.append(_PortProperty(dev.name, "Port", "", is_pre_init=True))
        wdg._show_pending(dev)
        yield wdg


def _choose_port(wdg: HardwareConfigWidget, name: str) -> None:
    _delete_old_widgets()
    combo = next(
        combo
        for combo in wdg._setup.findChildren(QComboBox)
        if combo.findText(PORT.name) >= 0
    )
    combo.setCurrentText(name)
    _delete_old_widgets()


def test_port_is_initialized_before_its_device(
    with_port: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    wdg = with_port
    _choose_port(wdg, PORT.name)
    assert wdg._pending.port == PORT.name
    labels = [label.text() for label in wdg._setup.findChildren(QLabel)]
    assert f"Serial port — {PORT.name}" in labels

    initialize = global_mmcore.initializeDevice
    with patch.object(global_mmcore, "initializeDevice", wraps=initialize) as mock:
        _button(wdg._setup, "Finish").click()
    assert [call.args[0] for call in mock.call_args_list] == [PORT.name, "DCam"]
    assert {PORT.name, "DCam"} <= set(_installed_labels(wdg))


@pytest.mark.parametrize("action", ["cancel", "other port"])
def test_unused_port_is_unloaded(
    with_port: HardwareConfigWidget, global_mmcore: CMMCorePlus, action: str
) -> None:
    _choose_port(with_port, PORT.name)
    assert PORT.name in global_mmcore.getLoadedDevices()
    if action == "cancel":
        with_port._cancel_add()
    else:
        _choose_port(with_port, "")
    assert PORT.name not in global_mmcore.getLoadedDevices()


def test_port_in_use_can_be_shared(
    with_port: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    wdg = with_port
    _choose_port(wdg, PORT.name)
    wdg._finish_add()

    for confirm in (False, True):
        dev = _begin_add_dcam(wdg)
        dev.properties.append(_PortProperty(dev.name, "Port", "", is_pre_init=True))
        wdg._show_pending(dev)
        _choose_port(wdg, PORT.name)
        if confirm:
            wdg._finish_add()
            assert dev.name in _installed_labels(wdg)
        else:
            wdg._cancel_add()
        assert _installed_labels(wdg).count(PORT.name) == 1
        assert PORT.name in global_mmcore.getLoadedDevices()
    warning.assert_not_called()


def test_failed_ports(with_port: HardwareConfigWidget, warning: Mock) -> None:
    wdg = with_port
    wdg._on_port_selected("NoSuchPort", PORT.library)
    assert "Failed to open port" in warning.call_args.args[2]
    assert wdg._pending_port is None

    _choose_port(wdg, PORT.name)
    with patch.object(wdg, "_add_pending_port", side_effect=RuntimeError("no")):
        wdg._finish_add()
    assert "Failed to initialize port" in warning.call_args.args[2]
    assert wdg._pending is not None


# ---------------------------- renaming ----------------------------


def _rename(wdg: HardwareConfigWidget, label: str, new: str) -> None:
    _select_installed(wdg, label)
    edit = next(e for e in wdg._setup.findChildren(QLineEdit) if e.text() == label)
    edit.setText(new)
    edit.editingFinished.emit()
    _delete_old_widgets()


def test_rename_device(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    global_mmcore.setFocusDevice("Z1")
    global_mmcore.setDeviceDelayMs("Dichroic", 12)
    wdg.reloadModel()

    with qtbot.waitSignal(wdg.statusMessage):
        _rename(wdg, "Z1", "Piezo")
    assert global_mmcore.getFocusDevice() == "Piezo"
    assert global_mmcore.getParentLabel("Piezo") == "DHub1"
    assert "Piezo" in _installed_labels(wdg)
    assert wdg._setup._title.text() == "Piezo"

    _rename(wdg, "Dichroic", "Wheel")
    assert global_mmcore.getDeviceDelayMs("Wheel") == 12
    assert wdg.model.get_device("Wheel").delay_ms == 12

    # with pre-init properties
    prop = wdg.model.get_device("Camera").get_property("MaximumExposureMs")
    wdg._setup.propertyChanged.emit(prop, "5000")
    _rename(wdg, "Camera", "Camera2")
    assert global_mmcore.getCameraDevice() == "Camera2"
    assert float(global_mmcore.getProperty("Camera2", "MaximumExposureMs")) == 5000


def test_renaming_updates_the_references(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    camera = wdg.model.get_device("Camera")
    camera.properties.append(_PortProperty("Camera", "Port", "DHub", is_pre_init=True))
    _rename(wdg, "DHub", "Hub")
    assert global_mmcore.getParentLabel("XY") == "Hub"
    assert wdg.model.get_device("XY").parent_label == "Hub"
    assert camera.port == "Hub"


def test_rename_to_a_label_in_use(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    _rename(wdg, "Z", "XY")
    warning.assert_called_once()
    assert global_mmcore.getDeviceName("XY") == "DXYStage"
    assert "Z" in _installed_labels(wdg)


def test_failed_rename_follows_the_core(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    with patch.object(Device, "load", side_effect=RuntimeError("no")):
        _rename(wdg, "Z", "Focus")
    warning.assert_called_once()
    loaded = [d for d in global_mmcore.getLoadedDevices() if d != "Core"]
    assert _installed_labels(wdg) == loaded


# ---------------------------- other settings ----------------------------


def test_state_labels(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, qtbot: QtBot, warning: Mock
) -> None:
    _select_installed(wdg, "Objective")
    table = wdg._setup.findChild(QTableWidget)
    assert table.verticalHeader().isHidden()
    assert table.rowHeight(0) == combo_box_height(table) + 1  # the grid line

    with qtbot.waitSignal(wdg.statusMessage):
        table.item(1, 1).setText("20X")
    assert global_mmcore.getStateLabels("Objective")[1] == "20X"
    assert wdg.model.get_device("Objective").labels[1] == "20X"

    with patch.object(
        global_mmcore, "defineStateLabel", side_effect=RuntimeError("no")
    ):
        wdg._setup.findChild(QTableWidget).item(1, 1).setText("30X")
    warning.assert_called_once()
    assert wdg.model.get_device("Objective").labels[1] == "20X"


def _focus_direction_combo(wdg: HardwareConfigWidget) -> QComboBox | None:
    _delete_old_widgets()
    for combo in wdg._setup.findChildren(QComboBox):
        if combo.findText("Positive Toward Sample") >= 0:
            return combo
    return None


def test_focus_direction(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, qtbot: QtBot, warning: Mock
) -> None:
    _select_installed(wdg, "Z")
    combo = _focus_direction_combo(wdg)
    with qtbot.waitSignal(wdg.statusMessage):
        combo.setCurrentText("Positive Toward Sample")
    assert global_mmcore.getFocusDirection("Z") is FocusDirection.TowardSample
    z = wdg.model.get_device("Z")
    assert z.focus_direction is FocusDirection.TowardSample

    with patch.object(
        global_mmcore, "setFocusDirection", side_effect=RuntimeError("no")
    ):
        combo.setCurrentText("Unknown")
    warning.assert_called_once()
    assert z.focus_direction is FocusDirection.TowardSample
    assert _focus_direction_combo(wdg).currentText() == "Positive Toward Sample"

    # only for single-axis stages
    _select_installed(wdg, "XY")
    assert _focus_direction_combo(wdg) is None


@_needs("PLUS-1 (the model reads the focus direction)")
def test_focus_direction_is_read_from_the_core(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    global_mmcore.setFocusDirection("Z", FocusDirection.AwayFromSample)
    wdg.reloadModel()
    _select_installed(wdg, "Z")
    assert _focus_direction_combo(wdg).currentText() == "Positive Away From Sample"


def test_delay(wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus) -> None:
    _select_installed(wdg, "Dichroic")
    wdg._setup.findChild(QDoubleSpinBox).setValue(25)
    assert global_mmcore.getDeviceDelayMs("Dichroic") == 25
    assert wdg.model.get_device("Dichroic").delay_ms == 25


# ---------------------------- default devices ----------------------------


def test_default_devices(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    focus = wdg._roles._combos["Focus"]
    assert [focus.itemText(i) for i in range(focus.count())] == ["Z", "Z1"]
    assert focus.currentText() == "Z"
    assert wdg._roles._combos["XYStage"].currentText() == "XY"
    # nothing installed can be an SLM
    assert wdg._roles._combos["SLM"].currentText() == "(none)"
    assert not wdg._roles._combos["SLM"].isEnabled()

    with qtbot.waitSignal(wdg.statusMessage):
        focus.setCurrentText("Z1")
    assert global_mmcore.getFocusDevice() == "Z1"

    with qtbot.waitSignal(wdg.statusMessage):
        wdg._roles._auto_shutter.setCurrentText("Disabled")
    assert not global_mmcore.getAutoShutter()

    # they follow the installed devices
    wdg._on_remove_requested(wdg.model.get_device("Z1"))
    assert focus.currentText() == "Z"
    assert global_mmcore.getFocusDevice() == "Z"


def test_default_devices_follow_the_core(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    # the core reports these from its native callback, so not synchronously
    global_mmcore.setFocusDevice("Z1")
    qtbot.waitUntil(lambda: wdg._roles._combos["Focus"].currentText() == "Z1")
    global_mmcore.setAutoShutter(False)
    qtbot.waitUntil(lambda: wdg._roles._auto_shutter.currentText() == "Disabled")


def test_failed_default_device(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    focus = wdg._roles._combos["Focus"]
    with patch.object(global_mmcore, "setProperty", side_effect=RuntimeError("no")):
        focus.setCurrentText("Z1")
    warning.assert_called_once()
    assert focus.currentText() == "Z"
