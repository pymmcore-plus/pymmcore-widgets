from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import Mock, patch

import pytest
from pymmcore_plus import CMMCorePlus, DeviceType
from pymmcore_plus.model import Device
from qtpy.QtCore import QCoreApplication, QEvent, QSize
from qtpy.QtGui import QColor, QPalette
from qtpy.QtWidgets import (
    QMessageBox,
    QPushButton,
    QWidget,
)

from pymmcore_widgets import HardwareConfigWidget
from pymmcore_widgets._util import combo_box_height
from pymmcore_widgets.hardware_config._panes import unique_label

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pytestqt.qtbot import QtBot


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
    for pane in (wdg._available, wdg._installed):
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

    panes = (wdg._available, wdg._installed)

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
    wdg.deleteLater()
    QCoreApplication.sendPostedEvents(wdg, QEvent.Type.DeferredDelete.value)

    global_mmcore.events.systemConfigurationLoaded.emit()
    QCoreApplication.processEvents()
    reload.assert_not_called()
