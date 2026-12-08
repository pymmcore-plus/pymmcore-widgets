from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import DEFAULT, Mock, patch

import pytest
from pymmcore_plus import CMMCorePlus, DeviceType, FocusDirection, PropertyType
from pymmcore_plus.model import AvailableDevice, Device, Microscope, Property
from pytestqt.exceptions import TimeoutError as QtTimeoutError
from qtpy.QtCore import QCoreApplication, QEvent, QSize, Qt
from qtpy.QtGui import QColor, QPainter, QPaintEvent, QPalette
from qtpy.QtTest import QTest
from qtpy.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProxyStyle,
    QPushButton,
    QScrollArea,
    QStyle,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from pymmcore_widgets import HardwareConfigWidget
from pymmcore_widgets._util import combo_box_height
from pymmcore_widgets.hardware_config._panes import (
    WARNING_COLOR,
    AvailableDevicesPane,
    unique_label,
)
from pymmcore_widgets.hardware_config._peripherals import (
    PeripheralsDialog,
    PeripheralSetupDialog,
)
from pymmcore_widgets.hardware_config._setup_pane import (
    SETTLE_MS,
    DeviceSetupPane,
    _editor_for,
)

from .conftest import TEST_CONFIG

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from contextlib import AbstractContextManager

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


@pytest.fixture(autouse=True)
def peripheral_setup() -> Iterator[Mock]:
    """Accept the pre-init properties of each peripheral without asking."""
    mock = Mock(return_value=QDialog.DialogCode.Accepted)
    # a function, to be given the dialog
    with patch.object(PeripheralSetupDialog, "exec", lambda dialog: mock(dialog)):
        yield mock


@pytest.fixture(autouse=True)
def question() -> Iterator[Mock]:
    """Discard unsaved edits without asking, e.g. when the widget is closed.

    And say yes to the other questions, e.g. to remove a device.
    """
    buttons = QMessageBox.StandardButton

    def answer(*args: object) -> object:
        offered = args[3]
        assert isinstance(offered, buttons)
        if mock.return_value == buttons.Discard and not offered & buttons.Discard:
            return buttons.Yes
        return DEFAULT  # what the test asks, if anything

    with patch.object(QMessageBox, "question", return_value=buttons.Discard) as mock:
        mock.side_effect = answer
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
    assert wdg._setup.title() == wdg._pending.name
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


def test_pane_sizes_and_filter_stays_usable(
    wdg: HardwareConfigWidget, qtbot: QtBot
) -> None:
    wdg.resize(1800, 800)
    wdg.setMinimumWidth(1800)  # also on a smaller screen
    wdg.show()
    qtbot.waitExposed(wdg)

    sizes = wdg._splitter.sizes()
    for size, part in zip(sizes, wdg._SPLIT, strict=True):
        assert size == pytest.approx(sum(sizes) * part / sum(wdg._SPLIT), abs=3)
    assert wdg._installed.height() == pytest.approx(wdg._setup.height(), abs=1)

    # as narrow as it gets, the pane leaves room to type in the filter
    pane = wdg._available
    narrowest = pane.minimumSizeHint().width()
    wdg._splitter.setSizes([narrowest, *sizes[1:]])
    placeholder = pane._filter.placeholderText()
    text_width = pane._filter.fontMetrics().horizontalAdvance(placeholder)
    assert pane._filter.width() > text_width


@pytest.mark.parametrize("label, unique", [("Cam", "Cam"), ("XY", "XY-3")])
def test_unique_label(label: str, unique: str) -> None:
    assert unique_label(label, {"XY", "XY-2"}) == unique


def test_icons_follow_the_palette(wdg: HardwareConfigWidget) -> None:
    _select_available(wdg, "DCam")
    buttons = [_button(wdg._setup, "Add Device")]
    buttons.extend(wdg._button_icons)

    for name in ("#ff0000", "#0000ff"):
        palette = wdg.palette()
        palette.setColor(QPalette.ColorRole.ButtonText, QColor(name))
        wdg.setPalette(palette)
        for button in buttons:
            image = button.icon().pixmap(QSize(16, 16)).toImage()
            assert image.pixelColor(image.rect().center()).name() == name


def test_spacing_follows_the_style(wdg: HardwareConfigWidget) -> None:
    class Style(QProxyStyle):
        def pixelMetric(self, metric: QStyle.PixelMetric, *args: object) -> int:
            if metric == QStyle.PixelMetric.PM_ButtonMargin:
                return 17
            return int(super().pixelMetric(metric, *args))

    panes = (wdg._available, wdg._installed, wdg._setup, wdg._roles)

    def spacing() -> tuple[int, int, set[int]]:
        margins = wdg._buttons.layout().contentsMargins()
        layouts = [p.layout() for p in panes]
        content = {m for lay in layouts for m in lay.getContentsMargins()}
        return (
            margins.top(),
            margins.bottom(),
            content | {lay.spacing() for lay in layouts},
        )

    margin = wdg.style().pixelMetric(QStyle.PixelMetric.PM_ButtonMargin)
    assert spacing() == (margin, 2 * margin, {margin})
    style = Style()
    style.setParent(wdg)
    wdg.setStyle(style)
    assert spacing() == (17, 34, {17})


# ---------------------------- adding and removing ----------------------------


def test_add_device(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    pending = _begin_add_dcam(wdg)
    assert pending.name == "DCam"  # the suggested label
    assert "DCam" not in _installed_labels(wdg)
    assert not wdg.isDirty()

    prop = pending.get_property("MaximumExposureMs")
    wdg._setup.propertyChanged.emit(prop, "5000")
    _button(wdg._setup, "Finish").click()

    assert "DCam" in _installed_labels(wdg)
    assert wdg._pending is None
    assert wdg._setup.title() == "DCam"
    assert wdg.model.get_device("DCam").initialized
    assert float(global_mmcore.getProperty("DCam", "MaximumExposureMs")) == 5000
    assert wdg.isDirty()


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
    assert wdg._setup.title() == "DStateDevice"


def test_selecting_an_installed_device_abandons_a_pending_add(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    pending = _begin_add_dcam(wdg)
    _select_installed(wdg, "XY")
    assert pending.name not in global_mmcore.getLoadedDevices()
    assert wdg._pending is None
    assert wdg._setup.title() == "XY"
    # only one of the lists has a selection
    assert wdg._available._table.selected_object() is None


def test_reloading_abandons_a_pending_add(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    pending = _begin_add_dcam(wdg)
    wdg.reloadModel()
    assert pending.name not in global_mmcore.getLoadedDevices()
    assert wdg._pending is None
    assert wdg._setup.title() == "Device Setup"


def test_remove_device(wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus) -> None:
    assert wdg._setup._remove_btn is None
    _select_installed(wdg, "Camera")
    assert wdg._setup._remove_btn is not None
    wdg._setup._remove_btn.click()
    assert "Camera" not in global_mmcore.getLoadedDevices()
    assert "Camera" not in _installed_labels(wdg)
    assert wdg._setup._remove_btn is None  # nothing is shown
    assert wdg._setup.title() == "Device Setup"
    assert wdg.isDirty()


def test_remove_is_confirmed(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, question: Mock
) -> None:
    question.return_value = QMessageBox.StandardButton.Cancel
    wdg._on_remove_requested(wdg.model.get_device("DHub"))
    assert "DHub" in _installed_labels(wdg)
    assert "Camera" in global_mmcore.getLoadedDevices()
    assert not wdg.isDirty()

    text = question.call_args.args[2]
    assert text.startswith("Remove 'DHub'?")
    assert "Camera, Dichroic" in text  # its peripherals
    assert "Channel" in text and "pixel sizes" in text  # presets


def test_remove_right_after_typing_a_label(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    _select_installed(wdg, "Camera")
    _delete_old_widgets()
    edit = next(e for e in wdg._setup.findChildren(QLineEdit) if e.text() == "Camera")
    button = wdg._setup._remove_btn
    edit.setText("Cam2")
    # the press takes the focus from the label, which renames the device
    QTest.mousePress(button, Qt.MouseButton.LeftButton)
    edit.editingFinished.emit()
    _delete_old_widgets()
    QTest.mouseRelease(button, Qt.MouseButton.LeftButton)
    assert not {"Camera", "Cam2"} & set(_installed_labels(wdg))
    assert not {"Camera", "Cam2"} & set(global_mmcore.getLoadedDevices())


def test_buttons_are_kept_for_the_same_device(wdg: HardwareConfigWidget) -> None:
    _select_installed(wdg, "DHub")
    buttons = (wdg._setup._add_btn, wdg._setup._remove_btn)
    _rename(wdg, "DHub", "Hub")
    assert (wdg._setup._add_btn, wdg._setup._remove_btn) == buttons
    assert wdg._setup.title() == "Hub"

    _select_installed(wdg, "Camera")
    assert wdg._setup._add_btn is None  # no Peripherals…
    assert wdg._setup._remove_btn not in buttons


def test_removing_and_adding_a_device_again_is_no_edit(
    wdg: HardwareConfigWidget,
) -> None:
    for label in ("WheelA", "WheelB"):
        _add(wdg, "DWheel", label)
    wdg._mark_clean()
    wdg._on_remove_requested(wdg.model.get_device("WheelA"))
    assert wdg.isDirty()
    _add(wdg, "DWheel", "WheelA")  # now after WheelB
    assert not wdg.isDirty()


def _presets_of(core: CMMCorePlus, label: str) -> set[str]:
    """Return the groups and pixel sizes with a setting of the device `label`."""
    settings = [
        (group, setting)
        for group in core.getAvailableConfigGroups()
        for preset in core.getAvailableConfigs(group)
        for setting in core.getConfigData(group, preset)
    ]
    settings += [
        (preset, setting)
        for preset in core.getAvailablePixelSizeConfigs()
        for setting in core.getPixelSizeConfigData(preset)
    ]
    return {
        name
        for name, (device, _, value) in settings
        if device == label or (device == "Core" and value == label)
    }


def _reload(cfg: Path) -> CMMCorePlus:
    core = CMMCorePlus()
    core.loadSystemConfiguration(str(cfg))
    return core


def test_removing_a_device_removes_it_from_the_presets(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, tmp_path: Path
) -> None:
    global_mmcore.defineConfig("Roles", "A", "Core", "Shutter", "Shutter")
    global_mmcore.defineConfig("Roles", "A", "Camera", "Binning", "2")
    global_mmcore.defineConfig("Roles", "B", "Shutter", "State", "1")
    assert "Objective" in global_mmcore.getAvailableConfigGroups()
    assert global_mmcore.getAvailablePixelSizeConfigs()

    events = global_mmcore.events
    deleted, removed = [], []
    events.configGroupDeleted.connect(lambda group: deleted.append(group))
    events.configDeleted.connect(lambda group, preset: removed.append((group, preset)))

    wdg._on_remove_requested(wdg.model.get_device("Objective"))
    assert deleted == ["Objective"]
    assert "Objective" not in global_mmcore.getAvailableConfigGroups()
    assert not global_mmcore.getAvailablePixelSizeConfigs()
    assert not _presets_of(global_mmcore, "Objective")

    wdg._on_remove_requested(wdg.model.get_device("Shutter"))
    assert removed == [("Roles", "B")]
    assert not _presets_of(global_mmcore, "Shutter")
    assert global_mmcore.getAvailableConfigs("Roles") == ("A",)

    cfg = tmp_path / "removed.cfg"
    assert wdg.saveTo(str(cfg))
    _reload(cfg)


def test_removing_the_channel_devices_removes_the_channel_group(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, tmp_path: Path
) -> None:
    """MMCore fails to load a channel group that doesn't exist."""
    global_mmcore.defineConfig("Only", "A", "Dichroic", "State", "1")
    global_mmcore.defineConfig("System", "Startup", "Core", "ChannelGroup", "Only")
    wdg._on_remove_requested(wdg.model.get_device("Dichroic"))
    assert "Only" not in global_mmcore.getAvailableConfigGroups()
    cfg = tmp_path / "removed.cfg"
    assert wdg.saveTo(str(cfg))
    assert "Only" not in cfg.read_text()
    _reload(cfg)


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
    assert wdg._failed[wdg.model.get_device("Camera")] == "no"


@pytest.mark.parametrize("label", ["Camera", "XY", "Z", "Objective", "DHub"])
def test_show_installed_devices(wdg: HardwareConfigWidget, label: str) -> None:
    _select_installed(wdg, label)
    assert wdg._setup.title() == label


def test_setup_title_is_not_a_mnemonic(qtbot: QtBot) -> None:
    pane = DeviceSetupPane()
    qtbot.addWidget(pane)
    pane.show_installed(Device(name="R&D"))
    assert pane.title() == "R&&D"


def test_settings_show_the_background_of_their_pane(qtbot: QtBot) -> None:
    color = QColor("#123456")

    class Pane(DeviceSetupPane):
        def paintEvent(self, a0: QPaintEvent | None) -> None:
            QPainter(self).fillRect(self.rect(), color)

    pane = Pane()
    qtbot.addWidget(pane)
    pane.resize(300, 300)
    pane.show()
    qtbot.waitExposed(pane)

    scroll = pane.findChild(QScrollArea)
    image = pane.grab().toImage()
    point = scroll.geometry().center() * image.devicePixelRatio()
    assert image.pixelColor(point).name() == color.name()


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
        # where the button to add a device is, before Remove
        assert button.text() == "Peripherals…"
        footer = wdg._setup._footer
        # after the stretch that keeps the buttons at the right
        assert footer.itemAt(1).widget() is button
        assert footer.itemAt(2).widget() is wdg._setup._remove_btn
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
        assert wdg.isDirty()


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


@pytest.mark.parametrize("accept", [True, False])
def test_peripherals_are_set_up_before_they_are_initialized(
    wdg: HardwareConfigWidget,
    global_mmcore: CMMCorePlus,
    peripheral_setup: Mock,
    warning: Mock,
    qtbot: QtBot,
    accept: bool,
) -> None:
    def choose(dialog: PeripheralsDialog) -> int:
        for row in range(dialog._table.rowCount()):
            if dialog._table.item(row, 1).text() in ("DCam", "DShutter"):
                dialog._table.item(row, 0).setCheckState(Qt.CheckState.Checked)
        return QDialog.DialogCode.Accepted

    def set_up(dialog: PeripheralSetupDialog) -> int:
        qtbot.addWidget(dialog)
        label = dialog._setup.title()
        assert label == "DCam"  # the only one with pre-init properties
        assert global_mmcore.getParentLabel(label) == "DHub"
        edit = next(
            e
            for e in dialog._setup.findChildren(QLineEdit)
            if e.text().startswith("10000")
        )
        edit.setText("5000")
        edit.editingFinished.emit()
        dialog.show()
        assert _button(dialog, "Finish").isDefault()
        _button(dialog, "Finish" if accept else "Cancel").click()
        return dialog.result()

    for label in ("Camera", "Shutter"):
        wdg._on_remove_requested(wdg.model.get_device(label))
    peripheral_setup.side_effect = set_up
    with patch.object(PeripheralsDialog, "exec", choose):
        wdg._add_peripherals(wdg.model.get_device("DHub"))
    peripheral_setup.assert_called_once()
    warning.assert_not_called()

    assert "DShutter" in _installed_labels(wdg)
    assert ("DCam" in _installed_labels(wdg)) is accept
    assert ("DCam" in global_mmcore.getLoadedDevices()) is accept
    if accept:
        value = global_mmcore.getProperty("DCam", "MaximumExposureMs")
        assert float(value) == 5000


@pytest.mark.parametrize("label", ["XY", "", "a,b", "DShutter"])
def test_peripherals_need_a_label_of_their_own(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock, label: str
) -> None:
    # "DShutter" is given to two of them
    for installed in ("Camera", "Shutter"):
        wdg._on_remove_requested(wdg.model.get_device(installed))
    before = set(_installed_labels(wdg))

    def choose(dialog: PeripheralsDialog) -> int:
        for row in range(dialog._table.rowCount()):
            adapter = dialog._table.item(row, 1).text()
            if adapter in ("DCam", "DShutter"):
                dialog._table.item(row, 0).setCheckState(Qt.CheckState.Checked)
            if adapter == "DCam":
                dialog._table.item(row, 0).setText(f" {label} ")
        return QDialog.DialogCode.Accepted

    with patch.object(PeripheralsDialog, "exec", choose):
        wdg._add_peripherals(wdg.model.get_device("DHub"))
    warning.assert_called_once()
    installed = before | {"DShutter"}
    assert set(_installed_labels(wdg)) == installed
    assert set(global_mmcore.getLoadedDevices()) == installed | {"Core"}


def test_failed_add_can_be_retried(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    """Of a device with nothing to set up, which isn't left half-added."""
    _select_available(wdg, "DShutter")
    with _fail(global_mmcore, "Lamp"):
        wdg._begin_add("Lamp")
    warning.assert_called_once()
    assert wdg._pending is None
    assert "Lamp" not in global_mmcore.getLoadedDevices()

    wdg._begin_add("Lamp")
    warning.assert_called_once()
    assert "Lamp" in _installed_labels(wdg)


def test_added_hub_is_an_edit_before_its_peripherals_are_chosen(
    wdg: HardwareConfigWidget,
) -> None:
    dirty: list[bool] = []

    def choose(dialog: PeripheralsDialog) -> int:
        dirty.append(wdg.isDirty())
        return QDialog.DialogCode.Rejected

    with patch.object(PeripheralsDialog, "exec", choose):
        _add(wdg, "DHub", "DHub-2")
    assert dirty == [True]


def test_hub_without_peripherals(wdg: HardwareConfigWidget, warning: Mock) -> None:
    with patch.object(Device, "available_peripherals", return_value=[]):
        hub = _add(wdg, "DHub", "DHub-2")
        warning.assert_not_called()  # if they were not asked for
        wdg._setup.peripheralsRequested.emit(hub)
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
    unload = global_mmcore.unloadDevice
    with patch.object(global_mmcore, "unloadDevice", wraps=unload) as mock:
        wdg._on_remove_requested(wdg.model.get_device("DHub"))
    assert mock.call_count > 1
    assert mock.call_args.args == ("DHub",)  # last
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
    port = wdg._pending.get_property("Port")
    wdg._on_port_selected(port, "NoSuchPort", PORT.library)
    assert "Failed to open port" in warning.call_args.args[2]
    assert wdg._pending_port is None

    _choose_port(wdg, PORT.name)
    with patch.object(wdg, "_add_pending_port", side_effect=RuntimeError("no")):
        wdg._finish_add()
    assert "Failed to initialize port" in warning.call_args.args[2]
    assert wdg._pending is not None


def _begin_add_on_port(wdg: HardwareConfigWidget, label: str) -> Property:
    """Start adding a device on a port, and return the setting of the port.

    A camera plays the port, as it has a setting that needs a fresh initialization.
    """
    _select_available(wdg, "DShutter")
    with patch.object(wdg, "_finish_add"):  # it has nothing to set up
        wdg._begin_add(label)
    assert wdg._pending is not None
    port = _PortProperty(label, "Port", "", is_pre_init=True)
    wdg._pending.properties.append(port)
    wdg._show_pending(wdg._pending)
    wdg._on_port_selected(port, "DCam", "DemoCamera")
    assert wdg._pending_port is not None
    return wdg._pending_port.get_property("MaximumExposureMs")


def _port_setting(core: CMMCorePlus) -> float:
    return float(core.getProperty("DCam", "MaximumExposureMs"))


def _fail(core: CMMCorePlus, label: str) -> AbstractContextManager:
    """Fail the initialization of a device, which MMCore then refuses to redo."""
    initialize = core.initializeDevice

    def initialize_and_fail(name: str) -> None:
        initialize(name)
        if name == label:
            raise RuntimeError("no")

    return patch.object(core, "initializeDevice", initialize_and_fail)


@pytest.mark.parametrize("failed", ["DCam", "Dev"])
def test_port_settings_can_be_corrected(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock, failed: str
) -> None:
    setting = _begin_add_on_port(wdg, "Dev")
    with _fail(global_mmcore, failed):
        wdg._finish_add()
    warning.assert_called_once()
    assert wdg._pending is not None
    assert not wdg._failed
    assert "DCam" not in _installed_labels(wdg)  # until its device is added

    wdg._setup.propertyChanged.emit(setting, "5000")
    wdg._finish_add()
    warning.assert_called_once()
    assert wdg._pending is None
    assert wdg._pending_port is None
    assert {"DCam", "Dev"} <= set(_installed_labels(wdg))
    assert _installed_labels(wdg).count("DCam") == 1
    assert _port_setting(global_mmcore) == 5000
    saved = wdg.model.get_device("DCam").get_property("MaximumExposureMs")
    assert float(saved.value) == 5000


@pytest.mark.parametrize("change", [True, False])
def test_shared_port_is_reopened_only_to_change_its_settings(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock, change: bool
) -> None:
    core = global_mmcore
    _begin_add_on_port(wdg, "Dev")
    wdg._finish_add()

    setting = _begin_add_on_port(wdg, "Dev2")
    if change:
        wdg._setup.propertyChanged.emit(setting, "5000")
    initialize = core.initializeDevice
    with patch.object(core, "initializeDevice", wraps=initialize) as mock:
        wdg._finish_add()
    initialized = [call.args[0] for call in mock.call_args_list]
    assert initialized == (["DCam", "Dev2"] if change else ["Dev2"])
    assert _port_setting(core) == (5000 if change else 10000)
    assert _installed_labels(wdg).count("DCam") == 1
    warning.assert_not_called()


def test_shared_port_that_fails_is_listed_as_failed(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    _begin_add_on_port(wdg, "Dev")
    wdg._finish_add()
    setting = _begin_add_on_port(wdg, "Dev2")
    wdg._setup.propertyChanged.emit(setting, "5000")
    with _fail(global_mmcore, "DCam"):
        wdg._finish_add()
    warning.assert_called_once()
    assert [dev.name for dev in wdg._failed] == ["DCam"]
    wdg._finish_add()
    assert not wdg._failed
    assert "Dev2" in _installed_labels(wdg)
    assert _port_setting(global_mmcore) == 5000


def test_failed_port_is_not_left_loaded(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    _begin_add_on_port(wdg, "Dev")
    wdg._finish_add()
    port = wdg.model.get_device("DCam")
    with _fail(global_mmcore, "DCam"):
        wdg._reload_device(port)
    assert port in wdg._failed

    _begin_add_on_port(wdg, "Dev2")  # which loads it, to show its settings
    wdg._cancel_add()
    assert "DCam" not in global_mmcore.getLoadedDevices()
    wdg._retry_device(port)
    assert not wdg._failed


def test_port_in_use_is_not_removed(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    _begin_add_on_port(wdg, "Dev")
    wdg._finish_add()
    # which reading the demo device again dropped
    user = wdg.model.get_device("Dev")
    user.properties.append(_PortProperty("Dev", "Port", "DCam", is_pre_init=True))
    port = wdg.model.get_device("DCam")
    wdg._on_remove_requested(port)
    assert "'Dev'" in warning.call_args.args[2]
    assert "DCam" in _installed_labels(wdg)
    assert "DCam" in global_mmcore.getLoadedDevices()

    wdg._on_remove_requested(user)  # and the port, which no device uses anymore
    assert "DCam" not in _installed_labels(wdg)
    assert "DCam" not in global_mmcore.getLoadedDevices()
    warning.assert_called_once()


@pytest.mark.parametrize("action", ["cancel", "other port"])
def test_port_of_a_device_not_added_is_not_kept(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock, action: str
) -> None:
    _begin_add_on_port(wdg, "Dev")
    with _fail(global_mmcore, "Dev"):
        wdg._finish_add()
    warning.assert_called_once()
    if action == "cancel":
        wdg._cancel_add()
    else:
        wdg._on_port_selected(wdg._pending.get_property("Port"), "", "")
    assert "DCam" not in _installed_labels(wdg)
    assert "DCam" not in global_mmcore.getLoadedDevices()
    assert not wdg.isDirty()


def test_port_is_removed_with_the_last_device_using_it(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    users = []
    for label in ("Dev", "Dev2"):
        _begin_add_on_port(wdg, label)
        wdg._finish_add()
        # which reading the demo device again dropped
        user = wdg.model.get_device(label)
        user.properties.append(_PortProperty(label, "Port", "DCam", is_pre_init=True))
        users.append(user)

    wdg._on_remove_requested(users[0])
    assert "DCam" in _installed_labels(wdg)
    assert "DCam" in global_mmcore.getLoadedDevices()
    wdg._on_remove_requested(users[1])
    assert "DCam" not in _installed_labels(wdg)
    assert "DCam" not in global_mmcore.getLoadedDevices()
    warning.assert_not_called()


def test_only_the_setup_properties_of_a_port_are_shown(
    wdg: HardwareConfigWidget,
) -> None:
    _begin_add_on_port(wdg, "Dev")
    wdg._finish_add()
    _begin_add_on_port(wdg, "Dev2")  # on the port, now initialized
    _delete_old_widgets()
    labels = {label.text() for label in wdg._setup.findChildren(QLabel)}
    assert "MaximumExposureMs:" in labels
    assert "Exposure:" not in labels  # not saved


@pytest.mark.parametrize("failed", ["Dev2", "DCam"])
def test_cancelled_add_gives_a_shared_port_its_settings_back(
    wdg: HardwareConfigWidget,
    global_mmcore: CMMCorePlus,
    warning: Mock,
    tmp_path: Path,
    failed: str,
) -> None:
    core = global_mmcore
    _begin_add_on_port(wdg, "Dev")
    wdg._finish_add()
    assert wdg.saveTo(str(tmp_path / "saved.cfg"))

    setting = _begin_add_on_port(wdg, "Dev2")
    wdg._setup.propertyChanged.emit(setting, "5000")
    initialize = core.initializeDevice
    failures = []

    def initialize_and_fail_once(name: str) -> None:
        initialize(name)
        if name == failed and not failures:
            failures.append(name)
            raise RuntimeError("no")

    with patch.object(core, "initializeDevice", initialize_and_fail_once):
        wdg._finish_add()
    warning.assert_called_once()
    assert wdg._pending is not None
    # for the devices that use it: at once if it failed, or when cancelled
    assert _port_setting(core) == (5000 if failed == "Dev2" else 10000)
    wdg._cancel_add()
    assert _port_setting(core) == 10000
    saved = wdg.model.get_device("DCam").get_property("MaximumExposureMs")
    assert float(saved.value) == 10000
    assert "DCam" in core.getLoadedDevices()
    assert not wdg._failed
    assert not wdg.isDirty()


def test_cancelling_does_not_change_a_shared_port(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, tmp_path: Path
) -> None:
    _begin_add_on_port(wdg, "Dev")
    wdg._finish_add()
    assert wdg.saveTo(str(tmp_path / "saved.cfg"))

    setting = _begin_add_on_port(wdg, "Dev2")
    wdg._setup.propertyChanged.emit(setting, "5000")
    wdg._cancel_add()
    assert not wdg.isDirty()
    saved = wdg.model.get_device("DCam").get_property("MaximumExposureMs")
    assert float(saved.value) == 10000
    assert _port_setting(global_mmcore) == 10000
    assert "DCam" in global_mmcore.getLoadedDevices()


def test_loading_elsewhere_while_adding(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    wdg._on_remove_requested(wdg.model.get_device("Camera"))
    _select_available(wdg, "DCam")
    wdg._begin_add("Camera")
    assert wdg._pending is not None
    global_mmcore.loadSystemConfiguration(TEST_CONFIG)
    qtbot.waitUntil(lambda: wdg._pending is None)
    assert "Camera" in global_mmcore.getLoadedDevices()
    assert "Camera" in _installed_labels(wdg)
    assert wdg._setup.title() == "Device Setup"


@pytest.fixture
def connected(wdg: HardwareConfigWidget) -> Iterator[HardwareConfigWidget]:
    """A widget with an available port, and "Camera" with a missing one."""
    # reading the camera again would drop its property, which the core has not
    with (
        patch.object(Microscope, "available_serial_devices", [PORT]),
        patch.object(wdg, "_initialize_device"),
    ):
        wdg.model.get_device("Camera").properties.append(
            _PortProperty("Camera", "Port", "COM4", is_pre_init=True)
        )
        _select_installed(wdg, "Camera")
        yield wdg


def test_change_the_port_of_an_installed_device(
    connected: HardwareConfigWidget, warning: Mock
) -> None:
    wdg = connected
    camera = wdg.model.get_device("Camera")
    shown = [c.currentText() for c in wdg._setup.findChildren(QComboBox)]
    assert "COM4" in shown  # though it's not available

    _choose_port(wdg, PORT.name)
    assert camera.port == PORT.name
    labels = _installed_labels(wdg)
    assert labels.index(PORT.name) == labels.index("Camera") - 1
    assert wdg.isDirty()
    texts = [label.text() for label in wdg._setup.findChildren(QLabel)]
    assert f"Serial port — {PORT.name}" in texts

    # it's added once, and removed when no device uses it
    _choose_port(wdg, "")
    assert camera.port == ""
    assert PORT.name not in _installed_labels(wdg)
    _choose_port(wdg, PORT.name)
    assert _installed_labels(wdg).count(PORT.name) == 1
    warning.assert_not_called()


def test_failed_change_of_port(connected: HardwareConfigWidget, warning: Mock) -> None:
    before = _installed_labels(connected)
    with patch.object(Device, "load", side_effect=RuntimeError("no")):
        _choose_port(connected, PORT.name)
    assert "Failed to open port" in warning.call_args.args[2]
    assert connected.model.get_device("Camera").port == "COM4"
    assert _installed_labels(connected) == before
    assert not connected._failed


def test_renamed_port_is_offered_once(with_port: HardwareConfigWidget) -> None:
    port = PORT.replace(name="MyPort")
    with_port.model.devices.append(port)
    assert with_port._serial_devices() == [port]
    with_port._failed[port] = "no"
    assert not with_port._serial_devices()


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
    assert wdg._setup.title() == "Piezo"
    assert wdg.isDirty()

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
    initialize = wdg._initialize_device

    def initialize_others(dev: Device) -> None:
        # reading the camera again would drop its property, which the core has not
        if dev is not camera:
            initialize(dev)

    with patch.object(wdg, "_initialize_device", initialize_others):
        _rename(wdg, "DHub", "Hub")
    assert global_mmcore.getParentLabel("XY") == "Hub"
    assert wdg.model.get_device("XY").parent_label == "Hub"
    assert camera.port == "Hub"


def test_renaming_updates_the_presets(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, tmp_path: Path
) -> None:
    core = global_mmcore
    core.defineConfig("Roles", "A", "Core", "Shutter", "Shutter")
    assert _presets_of(core, "Shutter") == {"Roles"}
    pixel_sizes = {p: core.getPixelSizeUmByID(p) for p in ("Res10x", "Res20x")}
    presets = {label: _presets_of(core, label) for label in ("Objective", "Shutter")}
    objective = [tuple(s) for s in core.getConfigData("Objective", "10X")]

    defined = []
    core.events.configDefined.connect(lambda group, *_: defined.append(group))
    _rename(wdg, "Shutter", "Lamp")
    assert defined == ["Roles"]
    _rename(wdg, "Objective", "Turret")
    _rename(wdg, "Turret", "Nosepiece")
    assert _presets_of(core, "Nosepiece") | {"Objective"} == presets["Objective"]
    assert _presets_of(core, "Lamp") == presets["Shutter"]
    renamed = [tuple(s) for s in core.getConfigData("Objective", "10X")]
    assert renamed == [("Nosepiece", *setting) for _, *setting in objective]
    assert {p: core.getPixelSizeUmByID(p) for p in pixel_sizes} == pixel_sizes

    # an editor of presets may define the old ones again
    core.defineConfig("Objective", "10X", "Objective", "State", "1")
    cfg = tmp_path / "renamed.cfg"
    assert wdg.saveTo(str(cfg))
    assert _reload(cfg).getPixelSizeUmByID("Res10x") == pixel_sizes["Res10x"]
    assert "Objective,State" not in cfg.read_text()


@_needs("PLUS-26 (the model reads and saves dxdz, dydz and optimal Z)")
def test_pixel_sizes_keep_all_their_values(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, tmp_path: Path
) -> None:
    core = global_mmcore
    if not hasattr(core, "setPixelSizeOptimalZUm"):
        pytest.skip("not in this version of MMCore")
    core.setPixelSizeOptimalZUm("Res10x", 2.5)
    core.setPixelSizedxdz("Res10x", 0.3)
    core.setPixelSizedydz("Res10x", 0.4)
    _rename(wdg, "Objective", "Turret")
    assert core.getPixelSizeOptimalZUm("Res10x") == 2.5
    assert core.getPixelSizedxdz("Res10x") == 0.3
    assert core.getPixelSizedydz("Res10x") == 0.4

    cfg = tmp_path / "pixels.cfg"
    assert wdg.saveTo(str(cfg))
    reloaded = _reload(cfg)
    assert reloaded.getPixelSizeOptimalZUm("Res10x") == 2.5
    assert reloaded.getPixelSizedxdz("Res10x") == 0.3
    assert reloaded.getPixelSizedydz("Res10x") == 0.4


def test_renaming_does_not_take_the_presets_of_another_device(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    _rename(wdg, "Objective", "Turret")
    _add(wdg, "DObjective", "Objective")
    global_mmcore.defineConfig("New", "A", "Objective", "State", "1")
    _rename(wdg, "Z", "Focus")
    assert _presets_of(global_mmcore, "Objective") >= {"New"}


def test_removing_does_not_give_the_presets_to_another_device(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    _rename(wdg, "Camera", "Cam1")
    camera = _add(wdg, "DCam", "Camera")
    global_mmcore.defineConfig("New", "A", "Camera", "Gain", "1")
    wdg._on_remove_requested(camera)
    assert "New" not in global_mmcore.getAvailableConfigGroups()


def test_failed_rename_is_not_reported_as_done(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock, qtbot: QtBot
) -> None:
    with (
        _fail(global_mmcore, "Focus"),
        qtbot.assertNotEmitted(wdg.statusMessage),
    ):
        _rename(wdg, "Z", "Focus")
    assert "Failed to rename 'Z'" in warning.call_args.args[2]


def test_rename_to_a_label_in_use(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    _rename(wdg, "Z", "XY")
    warning.assert_called_once()
    assert global_mmcore.getDeviceName("XY") == "DXYStage"
    assert "Z" in _installed_labels(wdg)


@pytest.mark.parametrize("label", ["a,b", "core"])
def test_rename_to_an_invalid_label(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock, label: str
) -> None:
    presets = _presets_of(global_mmcore, "Emission")
    _rename(wdg, "Emission", label)
    warning.assert_called_once()
    assert "Emission" in _installed_labels(wdg)
    assert "Emission" in global_mmcore.getLoadedDevices()
    assert _presets_of(global_mmcore, "Emission") == presets
    assert not wdg.isDirty()


def test_renaming_keeps_the_current_values(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    global_mmcore.setProperty("Emission", "State", "4")
    global_mmcore.setProperty("Camera", "Binning", "2")
    _rename(wdg, "Emission", "Wheel")
    _rename(wdg, "Camera", "Camera2")
    assert global_mmcore.getProperty("Wheel", "State") == "4"
    assert global_mmcore.getProperty("Camera2", "Binning") == "2"


def test_stage_without_a_focus_direction(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    with patch.object(
        global_mmcore, "getFocusDirection", side_effect=RuntimeError("no")
    ):
        wdg.reloadModel()
    assert wdg.model.get_device("Z").focus_direction is FocusDirection.Unknown


@pytest.mark.parametrize("peripheral", [False, True])
def test_added_stage_keeps_the_focus_direction_of_its_adapter(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, peripheral: bool
) -> None:
    core = global_mmcore
    wdg._on_remove_requested(wdg.model.get_device("Z"))

    def choose(dialog: PeripheralsDialog) -> int:
        for row in range(dialog._table.rowCount()):
            if dialog._table.item(row, 1).text() == "DStage":
                dialog._table.item(row, 0).setCheckState(Qt.CheckState.Checked)
                dialog._table.item(row, 0).setText("New")
        return QDialog.DialogCode.Accepted

    toward = FocusDirection.TowardSample
    with (
        patch.object(core, "getFocusDirection", return_value=int(toward)),
        # the model reads it back from the core
        patch.object(
            core, "setFocusDirection", wraps=core.setFocusDirection
        ) as set_direction,
        patch.object(PeripheralsDialog, "exec", choose),
    ):
        if peripheral:
            wdg._add_peripherals(wdg.model.get_device("DHub"))
        else:
            _add(wdg, "DStage", "New")
    assert [call.args for call in set_direction.call_args_list] == [("New", toward)]
    assert wdg.model.get_device("New").focus_direction == toward


def test_renaming_a_stage_keeps_its_focus_direction(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    global_mmcore.setFocusDirection("Z", FocusDirection.AwayFromSample)
    wdg.reloadModel()
    _rename(wdg, "Z", "Focus")
    direction = global_mmcore.getFocusDirection("Focus")
    assert direction == FocusDirection.AwayFromSample


@pytest.mark.parametrize("fails", [True, False])
def test_renaming_a_port_reloads_the_devices_connected_to_it(
    wdg: HardwareConfigWidget, warning: Mock, fails: bool
) -> None:
    camera = wdg.model.get_device("Camera")
    camera.properties.append(_PortProperty("Camera", "Port", "Z1", is_pre_init=True))
    initialized: list[str] = []

    def initialize(dev: Device, *, reload: bool = False) -> None:
        initialized.append(dev.name)
        if fails and dev is camera:
            raise RuntimeError("no")

    with patch.object(wdg, "_initialize_device", initialize):
        _rename(wdg, "Z1", "Port")
    assert initialized == ["Port", "Camera"]
    assert (camera in wdg._failed) is fails
    assert warning.called is fails


def _record_loads(core: CMMCorePlus) -> AbstractContextManager:
    """Record which devices are unloaded ("-label") and initialized ("label")."""
    unload, initialize = core.unloadDevice, core.initializeDevice
    calls: list[str] = []

    def _unload(label: str) -> None:
        calls.append(f"-{label}")
        unload(label)

    def _initialize(label: str) -> None:
        calls.append(label)
        initialize(label)

    @contextmanager
    def record() -> Iterator[list[str]]:
        with patch.object(core, "unloadDevice", _unload):
            with patch.object(core, "initializeDevice", _initialize):
                yield calls

    return record()


def _peripherals(wdg: HardwareConfigWidget, hub: str) -> list[str]:
    return [d.name for d in wdg.model.devices if d.parent_label == hub]


def test_renaming_a_hub_reloads_its_peripherals(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    core = global_mmcore
    core.setProperty("Camera", "Gain", "3")
    core.setDeviceDelayMs("Dichroic", 12)
    wdg.reloadModel()
    peripherals = _peripherals(wdg, "DHub")
    roles = [core.getCameraDevice(), core.getXYStageDevice(), core.getShutterDevice()]
    assert "Camera" in peripherals
    other = set(core.getLoadedDevices()) - {"DHub", "Core", *peripherals}
    assert other

    with _record_loads(core) as calls:
        _rename(wdg, "DHub", "Hub")
    # unloaded before the hub, as they may need it to shut down
    assert calls[: len(peripherals) + 1] == [*(f"-{p}" for p in peripherals), "-DHub"]
    assert calls[len(peripherals) + 1 :] == ["Hub", *peripherals]
    warning.assert_not_called()
    assert not wdg._failed
    assert _peripherals(wdg, "Hub") == peripherals
    assert all(core.getParentLabel(p) == "Hub" for p in peripherals)
    # as they were
    assert core.getProperty("Camera", "Gain") == "3"
    assert core.getDeviceDelayMs("Dichroic") == 12
    assert roles == [
        core.getCameraDevice(),
        core.getXYStageDevice(),
        core.getShutterDevice(),
    ]


def test_changing_a_hub_reloads_its_peripherals(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    hub = wdg.model.get_device("DHub")
    prop = _PortProperty("DHub", "Setup", "0", is_pre_init=True)
    hub.properties.append(prop)
    peripherals = _peripherals(wdg, "DHub")
    with _record_loads(global_mmcore) as calls:
        with patch.object(hub, "set_property"):
            wdg._on_property_changed(prop, "1")
    assert calls == [*(f"-{p}" for p in peripherals), "-DHub", "DHub", *peripherals]
    warning.assert_not_called()


def test_peripherals_are_not_loaded_without_their_hub(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    core = global_mmcore
    peripherals = _peripherals(wdg, "DHub")
    camera = wdg.model.get_device("Camera")
    with _fail(core, "Hub"):
        _rename(wdg, "DHub", "Hub")
    warning.assert_called_once()
    assert {d.name for d in wdg._failed} == {"Hub", *peripherals}
    assert not {"Hub", *peripherals} & set(core.getLoadedDevices())
    assert "Hub" in wdg._failed[camera]
    assert wdg._default_roles["Camera"] == "Camera"

    _select_installed(wdg, "Hub")
    _initialize(wdg)  # with its peripherals
    warning.assert_called_once()
    assert not wdg._failed
    assert all(core.getParentLabel(p) == "Hub" for p in peripherals)
    assert core.getCameraDevice() == "Camera"


def test_peripheral_that_fails_with_a_new_hub(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    with _fail(global_mmcore, "Camera"):
        _rename(wdg, "DHub", "Hub")
    warning.assert_called_once()
    assert "'Camera': no" in warning.call_args.args[2]
    assert [d.name for d in wdg._failed] == ["Camera"]
    assert wdg.model.get_device("Camera").parent_label == "Hub"


def test_failure_without_a_message(wdg: HardwareConfigWidget, warning: Mock) -> None:
    camera = wdg.model.get_device("Camera")
    with patch.object(wdg, "_initialize_device", side_effect=RuntimeError()):
        wdg._retry_device(camera)
    assert wdg._failed[camera]
    _delete_old_widgets()
    assert _button(wdg._setup, "Initialize")


def test_failed_rename_can_be_retried(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    assert global_mmcore.getFocusDevice() == "Z"
    with patch.object(Device, "load", side_effect=RuntimeError("no")):
        _rename(wdg, "Z", "Focus")
    warning.assert_called_once()
    assert "Focus" in _installed_labels(wdg)
    assert "Focus" not in global_mmcore.getLoadedDevices()
    assert wdg.isDirty()

    _initialize(wdg)
    assert global_mmcore.getFocusDevice() == "Focus"
    assert global_mmcore.getParentLabel("Focus") == "DHub"


# ---------------------------- devices that fail to load ----------------------------


def _initialize(wdg: HardwareConfigWidget) -> None:
    _delete_old_widgets()
    _button(wdg._setup, "Initialize").click()


@pytest.fixture
def broken(tmp_path: Path) -> Path:
    """A configuration whose camera and wheel are of adapters that don't exist."""
    cfg = tmp_path / "broken.cfg"
    text = Path(TEST_CONFIG).read_text()
    for device in ("Camera,DemoCamera,DCam", "Dichroic,DemoCamera,DWheel"):
        assert f"Device,{device}" in text
        text = text.replace(f"Device,{device}", f"Device,{device}-missing")
    init = "Property,Core,Initialize,1"
    setup = "Property,Camera,MaximumExposureMs,5000"
    text = text.replace(init, f"{setup}\n{init}\nDelay,Dichroic,12.0")
    cfg.write_text(text)
    return cfg


def test_load_what_can_be(
    wdg: HardwareConfigWidget,
    global_mmcore: CMMCorePlus,
    broken: Path,
    warning: Mock,
    qtbot: QtBot,
) -> None:
    core = global_mmcore
    devices = _installed_labels(wdg)
    groups = core.getAvailableConfigGroups()
    # the core reports the load that failed, maybe only later
    loaded = []
    core.events.systemConfigurationLoaded.connect(lambda: loaded.append(True))
    assert wdg.loadFile(str(broken))
    assert loaded
    qtbot.wait(50)

    message = warning.call_args.args[2]
    assert "Camera: " in message and "Dichroic: " in message
    assert [d.name for d in wdg._failed] == ["Camera", "Dichroic"]
    assert set(_installed_labels(wdg)) == set(devices)
    assert set(core.getLoadedDevices()) == {"Core", *devices} - {"Camera", "Dichroic"}
    table = wdg._installed._table
    icons = [not table.item(r, 0).icon().isNull() for r in range(table.rowCount())]
    assert icons.count(True) == 2
    assert not wdg.isDirty()
    assert wdg.model.config_file == str(broken.resolve())

    # the rest of the configuration
    assert core.getAvailableConfigGroups() == groups
    assert core.getAvailablePixelSizeConfigs()
    assert core.getParentLabel("Z1") == "DHub1"
    assert core.getStateLabels("Emission")[0] != "State-0"
    assert core.getFocusDevice() == "Z"
    assert core.getChannelGroup() == "Channel"
    assert wdg._roles._combos["Camera"].currentText() == "(none)"


def _saved_lines(wdg: HardwareConfigWidget, cfg: Path) -> set[str]:
    assert wdg.saveTo(str(cfg))
    return {line for line in cfg.read_text().splitlines() if line}


@_needs("PLUS-26 (the model reads and saves dxdz, dydz and optimal Z)")
def test_load_what_can_be_keeps_all_pixel_size_values(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, broken: Path
) -> None:
    core = global_mmcore
    if not hasattr(core, "setPixelSizeOptimalZUm"):
        pytest.skip("not in this version of MMCore")
    lines = "PixelSizeAngle_dxdz,Res10x,0.3\nPixelSizeAngle_dydz,Res10x,0.4\n"
    lines += "PixelSizeOptimalZ_Um,Res10x,2.5\n"
    broken.write_text(broken.read_text() + lines)
    wdg.loadFile(str(broken))
    assert wdg._failed
    assert core.getPixelSizedxdz("Res10x") == 0.3
    assert core.getPixelSizedydz("Res10x") == 0.4
    assert core.getPixelSizeOptimalZUm("Res10x") == 2.5


def test_failed_devices_are_saved(
    wdg: HardwareConfigWidget, broken: Path, tmp_path: Path
) -> None:
    wdg.loadFile(str(broken))
    lines = _saved_lines(wdg, tmp_path / "saved.cfg")
    kept = {
        line
        for line in broken.read_text().splitlines()
        if ",Camera," in line or ",Dichroic," in line
    }
    assert kept - lines == set()


def test_failure_is_in_the_warning_color(
    wdg: HardwareConfigWidget, broken: Path
) -> None:
    wdg.loadFile(str(broken))
    _select_installed(wdg, "Camera")
    _delete_old_widgets()
    label = next(
        label
        for label in wdg._setup.findChildren(QLabel)
        if label.text().startswith("This device failed to load")
    )
    assert not label.styleSheet()  # the application's theme applies
    color = QColor(WARNING_COLOR)
    assert label.palette().color(QPalette.ColorRole.WindowText) == color
    # as a theme may do for every widget
    label.setPalette(QApplication.palette())
    assert label.palette().color(QPalette.ColorRole.WindowText) == color


def test_peripherals_of_a_hub_that_fails_are_not_loaded(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, tmp_path: Path, warning: Mock
) -> None:
    hub = "Device,DHub,DemoCamera,DHub\n"
    cfg = tmp_path / "hub.cfg"
    text = Path(TEST_CONFIG).read_text()
    assert hub in text
    cfg.write_text(text.replace(hub, "Device,DHub,DemoCamera,DHub-missing\n"))
    wdg.loadFile(str(cfg))
    peripherals = {d.name for d in wdg.model.devices if d.parent_label == "DHub"}
    assert "Camera" in peripherals
    assert {d.name for d in wdg._failed} == {"DHub", *peripherals}
    assert not peripherals & set(global_mmcore.getLoadedDevices())
    camera = wdg.model.get_device("Camera")
    assert wdg._failed[camera] == "Its hub, 'DHub', failed to initialize."

    # nor one of them alone
    wdg._retry_device(camera)
    assert "Camera" not in global_mmcore.getLoadedDevices()
    assert "Its hub, 'DHub'" in warning.call_args.args[2]


def test_failed_device_can_be_fixed(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, broken: Path, warning: Mock
) -> None:
    wdg.loadFile(str(broken))
    warning.reset_mock()
    _select_installed(wdg, "Camera")
    camera = wdg.model.get_device("Camera")
    # without the settings that need the device
    assert not wdg._setup.findChildren(QDoubleSpinBox)

    _initialize(wdg)
    warning.assert_called_once()
    assert camera in wdg._failed

    # changes apply once it's initialized
    prop = camera.get_property("MaximumExposureMs")
    wdg._setup.propertyChanged.emit(prop, "6000")
    assert wdg.isDirty()
    warning.assert_called_once()
    _rename(wdg, "Camera", "Cam")
    assert camera in wdg._failed
    assert "Cam" in {d.name for d in wdg._vacant_roles.values()}

    camera.adapter_name = "DCam"
    _initialize(wdg)
    assert camera not in wdg._failed
    assert global_mmcore.getCameraDevice() == "Cam"
    assert float(global_mmcore.getProperty("Cam", "MaximumExposureMs")) == 6000
    assert global_mmcore.getParentLabel("Cam") == "DHub"

    wheel = wdg.model.get_device("Dichroic")
    wheel.adapter_name = "DWheel"
    _select_installed(wdg, "Dichroic")
    _initialize(wdg)
    assert global_mmcore.getStateLabel("Dichroic")
    assert "400DCLP" in global_mmcore.getStateLabels("Dichroic")
    assert wheel.delay_ms == 12
    assert not wdg._failed
    warning.assert_called_once()


@pytest.mark.parametrize("action", ["remove", "other"])
def test_role_of_a_failed_device(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, broken: Path, action: str
) -> None:
    wdg.loadFile(str(broken))
    _add(wdg, "DCam", "Cam2")
    assert global_mmcore.getCameraDevice() == ""  # kept for the one that failed
    if action == "remove":
        wdg._on_remove_requested(wdg.model.get_device("Camera"))
    else:
        wdg._on_role_changed("Camera", "Cam2")
    assert global_mmcore.getCameraDevice() == "Cam2"
    assert not wdg._vacant_roles


def test_failed_hardware_is_forgotten_with_the_configuration(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, broken: Path
) -> None:
    wdg.loadFile(str(broken))
    global_mmcore.loadSystemConfiguration(TEST_CONFIG)
    wdg.reloadModel()
    assert not wdg._failed and not wdg._vacant_roles
    assert global_mmcore.getCameraDevice() == "Camera"


def test_load_that_fails_for_something_other_than_a_device(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, tmp_path: Path
) -> None:
    """The devices are loaded, but the error is reported."""
    devices = _installed_labels(wdg)
    path = tmp_path / "invalid.cfg"
    text = Path(TEST_CONFIG).read_text()
    path.write_text(f"{text}\nConfigGroup,System,Startup,Camera,Binning,99")
    with pytest.raises(RuntimeError, match="Binning"):
        wdg.loadFile(str(path))
    assert _installed_labels(wdg) == devices
    assert set(global_mmcore.getLoadedDevices()) == {"Core", *devices}


def test_model_that_fails_after_loading(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    """The devices are not loaded a second time, one by one."""
    with (
        patch.object(wdg, "_read_core", side_effect=RuntimeError("model")),
        patch.object(wdg, "_load_each_device") as load_each_device,
        pytest.raises(RuntimeError, match="model"),
    ):
        wdg.loadFile(TEST_CONFIG)
    load_each_device.assert_not_called()


@pytest.mark.parametrize("text", ["Device,Camera", "Device,A,B,C\n#py pyDevice,D,E,F"])
def test_load_of_something_else(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, tmp_path: Path, text: str
) -> None:
    """The widget then shows what the core has, which is nothing."""
    path = tmp_path / "other.cfg"
    path.write_text(text)
    # as if it could load the Python devices, which the model can't
    global_mmcore.isPyDevice = lambda label: False
    with pytest.raises(OSError):
        wdg.loadFile(str(path))
    assert not _installed_labels(wdg)
    assert global_mmcore.getLoadedDevices() == ("Core",)
    assert not wdg.model.config_file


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
    assert wdg.isDirty()

    # a label is needed
    table.item(1, 1).setText(" ")
    _delete_old_widgets()
    table = wdg._setup.findChild(QTableWidget)
    assert table.item(1, 1).text() == "20X"
    assert global_mmcore.getStateLabels("Objective")[1] == "20X"
    warning.assert_not_called()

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
    assert wdg.isDirty()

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
    assert wdg.isDirty()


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
    assert wdg.isDirty()

    with qtbot.waitSignal(wdg.statusMessage):
        wdg._roles._auto_shutter.setCurrentText("Disabled")
    assert not global_mmcore.getAutoShutter()

    # they follow the installed devices
    wdg._on_remove_requested(wdg.model.get_device("Z1"))
    assert focus.currentText() == "Z"
    assert global_mmcore.getFocusDevice() == "Z"


def test_default_devices_do_not_follow_the_core(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, tmp_path: Path
) -> None:
    core = global_mmcore
    wdg.show()
    wdg.hide()
    # e.g. by a preset
    core.setFocusDevice("Z1")
    core.setAutoShutter(False)
    wdg.show()
    assert wdg._roles._combos["Focus"].currentText() == "Z"
    assert wdg._roles._auto_shutter.currentText() == "Enabled"

    wdg._on_remove_requested(_add(wdg, "DShutter", "Added"))
    assert not wdg.isDirty()
    wdg._on_delay_changed(wdg.model.get_device("Emission"), 5)
    _rename(wdg, "Z", "Focus")
    assert wdg._roles._combos["Focus"].currentText() == "Focus"
    assert core.getFocusDevice() == "Z1"  # still in use

    cfg = tmp_path / "saved.cfg"
    assert wdg.saveTo(str(cfg))
    assert core.getFocusDevice() == "Z1"
    reloaded = _reload(cfg)
    assert reloaded.getFocusDevice() == "Focus"
    assert reloaded.getAutoShutter()


def test_default_device_that_is_removed(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    global_mmcore.setFocusDevice("Z1")
    wdg._on_remove_requested(wdg.model.get_device("Z"))
    assert wdg._roles._combos["Focus"].currentText() == "Z1"
    assert global_mmcore.getFocusDevice() == "Z1"


def test_failed_default_device(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    focus = wdg._roles._combos["Focus"]
    with patch.object(global_mmcore, "setProperty", side_effect=RuntimeError("no")):
        focus.setCurrentText("Z1")
    warning.assert_called_once()
    assert focus.currentText() == "Z"


# ---------------------------- configuration files ----------------------------


def _load(wdg: HardwareConfigWidget, path: str) -> None:
    with patch.object(QFileDialog, "getOpenFileName", return_value=(path, "")):
        _button(wdg, "Load…").click()


def test_load_config(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    global_mmcore.setFocusDevice("Z1")
    # which the core may report after loading
    with qtbot.waitSignal(global_mmcore.events.systemConfigurationLoaded):
        _load(wdg, TEST_CONFIG)

    # applied by MMCore's own loader
    assert global_mmcore.getCurrentConfig("System") == "Startup"
    assert global_mmcore.getChannelGroup() == "Channel"
    assert global_mmcore.getFocusDevice() == "Z"
    assert wdg.model.config_file == TEST_CONFIG
    assert not wdg.isDirty()


@pytest.mark.parametrize("action", ["load", "load by name", "load what can be", "new"])
def test_own_load_is_not_read_again(
    wdg: HardwareConfigWidget,
    global_mmcore: CMMCorePlus,
    broken: Path,
    qtbot: QtBot,
    action: str,
) -> None:
    """The core reports it later, from another thread."""
    loaded = global_mmcore.events.systemConfigurationLoaded
    scan = patch.object(wdg, "_list_available", wraps=wdg._list_available)
    with scan as mock, qtbot.waitSignal(loaded):
        if action == "load":
            wdg.loadFile(TEST_CONFIG)
        elif action == "load by name":
            wdg.loadFile("MMConfig_demo.cfg")  # in the Micro-Manager folder
        elif action == "load what can be":
            wdg.loadFile(str(broken))
        else:
            wdg.resetConfig()
        qtbot.wait(100)  # for any other event
        mock.assert_called_once()

        # but a load elsewhere is read
        other = "MMConfig_demo.cfg" if action == "load" else TEST_CONFIG
        with qtbot.waitSignal(loaded):
            global_mmcore.loadSystemConfiguration(other)
        qtbot.waitUntil(lambda: mock.call_count == 2)


def test_load_config_warns_of_failures(
    wdg: HardwareConfigWidget, tmp_path: Path, warning: Mock
) -> None:
    missing = str(tmp_path / "missing.cfg")
    with pytest.raises(FileNotFoundError):
        wdg.loadFile(missing)
    _load(wdg, missing)
    warning.assert_called_once()
    assert not wdg._loading

    _load(wdg, "")  # dismissed
    warning.assert_called_once()


def test_loading_abandons_a_pending_add(wdg: HardwareConfigWidget) -> None:
    _begin_add_dcam(wdg)
    assert wdg.loadFile(TEST_CONFIG)
    assert wdg._pending is None


@pytest.mark.parametrize("discard", [True, False])
def test_unsaved_edits_are_discarded_only_if_confirmed(
    wdg: HardwareConfigWidget, discard: bool
) -> None:
    wdg._on_remove_requested(wdg.model.get_device("Z1"))
    buttons = QMessageBox.StandardButton
    reply = buttons.Discard if discard else buttons.Cancel
    with patch.object(QMessageBox, "question", return_value=reply):
        _load(wdg, TEST_CONFIG)
        assert ("Z1" in _installed_labels(wdg)) == discard
        wdg._set_dirty(True)
        _button(wdg, "New").click()
        assert bool(_installed_labels(wdg)) != discard
    assert wdg.isDirty() != discard


def test_new_config(wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus) -> None:
    global_mmcore.setAutoShutter(False)
    _begin_add_dcam(wdg)
    loaded = Mock()
    global_mmcore.events.systemConfigurationLoaded.connect(loaded)
    with patch.object(wdg, "_reload") as reload:
        _button(wdg, "New").click()

    assert global_mmcore.getLoadedDevices() == ("Core",)
    assert not global_mmcore.getAvailableConfigGroups()
    assert not global_mmcore.getAvailablePixelSizeConfigs()
    assert global_mmcore.getAutoShutter()
    assert wdg._roles._auto_shutter.currentText() == "Enabled"
    assert wdg._pending is None
    assert _installed_labels(wdg) == []
    assert wdg.model.config_file == ""
    assert not wdg.isDirty()
    # others get to know once, and this widget doesn't answer its own reset
    loaded.assert_called_once()
    reload.assert_not_called()

    # the core may report it later, too
    global_mmcore.events.systemConfigurationLoaded.emit()
    assert wdg.model.config_file == ""


def test_reset_config_before_scan(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    calls = []

    def before_scan() -> None:
        assert global_mmcore.getLoadedDevices() == ("Core",)
        calls.append("before_scan")

    def list_available() -> list:
        calls.append("list")
        return []

    wdg._list_available = list_available
    wdg.resetConfig("Resetting…", before_scan=before_scan)
    assert calls == ["before_scan", "list"]


def test_save_config(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, qtbot: QtBot, tmp_path: Path
) -> None:
    # edited elsewhere
    global_mmcore.defineConfig("NewGroup", "NewPreset", "Camera", "Binning", "2")
    wdg._set_dirty(True)

    cfg = str(tmp_path / "saved.cfg")
    with patch.object(QFileDialog, "getSaveFileName", return_value=(cfg, "")) as ask:
        with qtbot.waitSignal(wdg.statusMessage):
            _button(wdg, "Save…").click()
    assert ask.call_args.args[2] == global_mmcore.systemConfigurationFile()
    assert not wdg.isDirty()
    assert wdg.model.config_file == cfg

    core = CMMCorePlus()
    core.loadSystemConfiguration(cfg)
    assert core.getLoadedDevices() == global_mmcore.getLoadedDevices()
    assert core.getAvailableConfigs("NewGroup") == ("NewPreset",)
    assert core.getAvailablePixelSizeConfigs()
    core.unloadAllDevices()


def test_dismissed_save(wdg: HardwareConfigWidget) -> None:
    with patch.object(QFileDialog, "getSaveFileName", return_value=("", "")):
        assert not wdg.saveConfig()


@_needs("PLUS-2 (the model saves every role)")
def test_default_devices_are_saved(
    wdg: HardwareConfigWidget, qtbot: QtBot, tmp_path: Path
) -> None:
    """Without a role in the file, MMCore picks the last device of each type."""
    _add(wdg, "DXYStage", "XY2")
    wdg._roles._combos["Focus"].setCurrentText("Z")
    wdg._roles._auto_shutter.setCurrentText("Disabled")
    cfg = str(tmp_path / "roles.cfg")
    assert wdg.saveTo(cfg)

    core = CMMCorePlus()
    wdg2 = HardwareConfigWidget(mmcore=core)
    qtbot.addWidget(wdg2)
    assert wdg2.loadFile(cfg)
    assert core.getXYStageDevice() == "XY"
    assert core.getFocusDevice() == "Z"
    assert not core.getAutoShutter()
    assert wdg2._roles._combos["XYStage"].currentText() == "XY"
    assert wdg2._roles._auto_shutter.currentText() == "Disabled"
    assert not wdg2.isDirty()
    core.unloadAllDevices()


@_needs("PLUS-3 (the model saves an assigned port once)")
def test_port_is_saved_once(wdg: HardwareConfigWidget, tmp_path: Path) -> None:
    _add(wdg, PORT.adapter_name, PORT.name)
    camera = wdg.model.get_device("Camera")
    camera.properties.append(
        _PortProperty("Camera", "Port", PORT.name, is_pre_init=True)
    )
    cfg = tmp_path / "port.cfg"
    with patch.object(Microscope, "available_serial_devices", [PORT]):
        assert wdg.saveTo(str(cfg))
    assert cfg.read_text().count(f"Device,{PORT.name},") == 1


def test_dirty_changed_is_emitted_once_per_change(
    wdg: HardwareConfigWidget, tmp_path: Path
) -> None:
    changes: list[bool] = []
    wdg.dirtyChanged.connect(changes.append)
    wdg._on_remove_requested(wdg.model.get_device("Z1"))
    wdg._on_remove_requested(wdg.model.get_device("Z"))
    assert wdg.isDirty()
    assert wdg.saveTo(str(tmp_path / "saved.cfg"))
    assert wdg.saveTo(str(tmp_path / "saved.cfg"))
    assert changes == [True, False]


def _set_max_exposure(wdg: HardwareConfigWidget, value: str) -> None:
    prop = wdg.model.get_device("Camera").get_property("MaximumExposureMs")
    wdg._setup.propertyChanged.emit(prop, value)


UNDOABLE: dict[str, tuple[Callable[[HardwareConfigWidget], object], ...]] = {
    "add": (
        lambda w: _add(w, "DShutter", "Added"),
        lambda w: w._on_remove_requested(w.model.get_device("Added")),
    ),
    "rename": (
        lambda w: w._rename_device(w.model.get_device("Emission"), "New"),
        lambda w: w._rename_device(w.model.get_device("New"), "Emission"),
    ),
    "delay": (
        lambda w: w._on_delay_changed(w.model.get_device("Z"), 5.0),
        lambda w: w._on_delay_changed(w.model.get_device("Z"), 0.0),
    ),
    "state label": (
        lambda w: w._on_state_label_changed(w.model.get_device("Emission"), 0, "New"),
        lambda w: w._on_state_label_changed(
            w.model.get_device("Emission"), 0, "Chroma-HQ620"
        ),
    ),
    "focus direction": (
        lambda w: w._on_focus_direction_changed(
            w.model.get_device("Z"), FocusDirection.TowardSample
        ),
        lambda w: w._on_focus_direction_changed(
            w.model.get_device("Z"), FocusDirection.Unknown
        ),
    ),
    "role": (
        lambda w: w._on_role_changed("Focus", "Z1"),
        lambda w: w._on_role_changed("Focus", "Z"),
    ),
    "XY stage role": (
        lambda w: w._on_role_changed("XYStage", ""),
        lambda w: w._on_role_changed("XYStage", "XY"),
    ),
    "pre-init property": (
        lambda w: _set_max_exposure(w, "5000"),
        lambda w: _set_max_exposure(w, "10000"),
    ),
}


@pytest.mark.parametrize("edit", UNDOABLE)
def test_undoing_an_edit_leaves_nothing_to_save(
    wdg: HardwareConfigWidget, warning: Mock, edit: str
) -> None:
    changes: list[bool] = []
    wdg.dirtyChanged.connect(changes.append)
    do, undo = UNDOABLE[edit]
    do(wdg)
    assert wdg.isDirty()
    undo(wdg)
    assert not wdg.isDirty()
    assert changes == [True, False]
    warning.assert_not_called()


def test_undoing_one_of_two_edits_leaves_one_to_save(
    wdg: HardwareConfigWidget,
) -> None:
    wdg._on_role_changed("Focus", "Z1")
    added = _add(wdg, "DShutter", "Added")
    wdg._on_remove_requested(added)
    assert wdg.isDirty()
    wdg._on_role_changed("Focus", "Z")
    assert not wdg.isDirty()


def test_edit_is_undone_by_initializing(wdg: HardwareConfigWidget) -> None:
    camera = wdg.model.get_device("Camera")
    _select_installed(wdg, "Camera")
    with patch.object(wdg, "_initialize_device", side_effect=RuntimeError("no")):
        _set_max_exposure(wdg, "5000")
    assert camera in wdg._failed
    assert wdg.isDirty()
    _set_max_exposure(wdg, "10000")
    wdg._retry_device(camera)
    assert camera not in wdg._failed
    assert not wdg.isDirty()


def test_initializing_is_no_edit(
    wdg: HardwareConfigWidget, broken: Path, warning: Mock
) -> None:
    wdg.loadFile(str(broken))
    camera = wdg.model.get_device("Camera")
    camera.adapter_name = "DCam"
    wdg._mark_clean()
    wdg._retry_device(camera)
    assert camera not in wdg._failed
    assert not wdg.isDirty()


def test_closing_cancels_adding(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    pending = _begin_add_dcam(wdg)
    wdg.close()
    assert pending.name not in global_mmcore.getLoadedDevices()


def test_leaving_the_tab_cancels_adding(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    wdg.show()
    pending = _begin_add_dcam(wdg)
    wdg.hide()
    assert wdg._pending is None
    assert pending.name not in global_mmcore.getLoadedDevices()
    wdg.show()
    _delete_old_widgets()
    assert _button(wdg._setup, "Add Device")  # can be started again
    assert not wdg.isDirty()


def test_edits_are_compared_to_the_saved_file(
    wdg: HardwareConfigWidget, tmp_path: Path
) -> None:
    wdg._on_role_changed("Focus", "Z1")
    assert wdg.saveTo(str(tmp_path / "saved.cfg"))
    wdg._on_role_changed("Focus", "Z")
    assert wdg.isDirty()
    wdg._on_role_changed("Focus", "Z1")
    assert not wdg.isDirty()


def test_adding_back_a_device_does_not_bring_back_its_presets(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    assert _presets_of(global_mmcore, "Emission")
    emission = wdg.model.get_device("Emission")
    wdg._on_remove_requested(emission)
    _add(wdg, emission.adapter_name, "Emission")
    assert not _presets_of(global_mmcore, "Emission")
    assert wdg.isDirty()


def test_changes_elsewhere_are_not_hardware_edits(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus
) -> None:
    wdg.show()
    wdg.hide()
    global_mmcore.setProperty("Core", "Focus", "Z1")
    global_mmcore.defineConfig("New", "Preset", "Camera", "Binning", "2")
    wdg.show()
    wdg._on_remove_requested(_add(wdg, "DShutter", "Added"))
    assert not wdg.isDirty()


def test_unsaved_edits_are_still_there_when_shown_again(
    wdg: HardwareConfigWidget,
) -> None:
    wdg.show()
    wdg._on_role_changed("Focus", "Z1")
    wdg.hide()
    wdg.show()
    assert wdg.isDirty()
    wdg._on_role_changed("Focus", "Z")
    assert not wdg.isDirty()


def test_editing_a_device_that_is_not_added_is_no_edit(
    wdg: HardwareConfigWidget,
) -> None:
    pending = _begin_add_dcam(wdg)
    prop = pending.get_property("MaximumExposureMs")
    wdg._setup.propertyChanged.emit(prop, "5000")
    _button(wdg._setup, "Cancel").click()
    assert not wdg.isDirty()


def test_vacant_role_can_be_given_to_the_only_candidate(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, broken: Path
) -> None:
    wdg.loadFile(str(broken))
    _add(wdg, "DCam", "Cam2")
    assert not global_mmcore.getCameraDevice()
    combo = wdg._roles._combos["Camera"]
    assert combo.isEnabled()
    assert combo.currentText() == ""
    combo.setCurrentText("Cam2")
    assert global_mmcore.getCameraDevice() == "Cam2"


@pytest.mark.parametrize("prop_type", [PropertyType.Integer, PropertyType.Float])
def test_numbers_are_set_once_typed(qtbot: QtBot, prop_type: PropertyType) -> None:
    prop = Property(
        "Dev",
        "Prop",
        "1",
        has_limits=True,
        upper_limit=1000,
        property_type=prop_type,
    )
    values: list[float] = []
    spin = _editor_for(prop, lambda value: values.append(float(value)))
    qtbot.addWidget(spin)
    spin.selectAll()
    qtbot.keyClicks(spin, "500")
    assert not values
    qtbot.keyClick(spin, Qt.Key.Key_Return)
    assert values == [500]


@pytest.mark.parametrize("prop_type", [PropertyType.Integer, PropertyType.Float])
def test_numbers_are_set_once_the_steps_stop(
    qtbot: QtBot, prop_type: PropertyType
) -> None:
    prop = Property(
        "Dev",
        "Prop",
        "1",
        has_limits=True,
        upper_limit=1000,
        property_type=prop_type,
    )
    values: list[float] = []
    spin = _editor_for(prop, lambda value: values.append(float(value)))
    qtbot.addWidget(spin)
    for _ in range(3):
        spin.stepUp()  # as the arrows do
    assert not values
    qtbot.waitUntil(lambda: bool(values), timeout=2 * SETTLE_MS)
    assert values == [4]

    # at once when the editing is finished, and only if it changed
    spin.stepUp()
    spin.editingFinished.emit()
    spin.editingFinished.emit()
    assert values == [4, 5]
    qtbot.wait(2 * SETTLE_MS)
    assert values == [4, 5]


def test_text_is_set_if_changed(qtbot: QtBot) -> None:
    prop = Property("Dev", "Prop", "a")
    values: list[str] = []
    line = _editor_for(prop, values.append)
    qtbot.addWidget(line)
    qtbot.keyClick(line, Qt.Key.Key_Return)
    assert not values
    qtbot.keyClicks(line, "b")
    qtbot.keyClick(line, Qt.Key.Key_Return)
    assert values == ["ab"]


def _focus_max_exposure(wdg: HardwareConfigWidget, qtbot: QtBot) -> QLineEdit:
    """Give the focus to the editor of the camera's MaximumExposureMs."""
    _delete_old_widgets()
    wdg.show()
    wdg.activateWindow()
    edit = next(
        e for e in wdg._setup.findChildren(QLineEdit) if e.text().startswith("10000")
    )
    edit.setFocus()
    try:
        qtbot.waitUntil(edit.hasFocus, timeout=1000)
    except QtTimeoutError:  # pragma: no cover
        # e.g. that of another test running at the same time, with pytest-xdist
        pytest.skip("focus needs the window to be active, which another one is")
    return edit


def _type_max_exposure(wdg: HardwareConfigWidget, qtbot: QtBot, text: str) -> None:
    """Type in an editor, which keeps the focus."""
    _select_installed(wdg, "Camera")
    edit = _focus_max_exposure(wdg, qtbot)
    edit.selectAll()
    qtbot.keyClicks(edit, text)
    assert not wdg.isDirty()


def test_what_is_typed_is_saved(
    wdg: HardwareConfigWidget, qtbot: QtBot, tmp_path: Path
) -> None:
    _type_max_exposure(wdg, qtbot, "5000")
    cfg = tmp_path / "typed.cfg"
    with patch.object(QFileDialog, "getSaveFileName", return_value=(str(cfg), "")):
        assert wdg.saveConfig()
    assert "Property,Camera,MaximumExposureMs,5000" in cfg.read_text()
    assert not wdg.isDirty()


@pytest.mark.parametrize("action", ["close", "newConfig", "loadConfig"])
def test_what_is_typed_is_an_unsaved_edit(
    wdg: HardwareConfigWidget, qtbot: QtBot, question: Mock, action: str
) -> None:
    _type_max_exposure(wdg, qtbot, "5000")
    question.return_value = QMessageBox.StandardButton.Cancel
    getattr(wdg, action)()
    question.assert_called_once()
    assert wdg.isDirty()
    question.return_value = QMessageBox.StandardButton.Discard


def test_what_is_typed_is_set_before_finishing(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    _begin_add_dcam(wdg)
    edit = _focus_max_exposure(wdg, qtbot)
    edit.selectAll()
    qtbot.keyClicks(edit, "5000")
    qtbot.mouseClick(_button(wdg._setup, "Finish"), Qt.MouseButton.LeftButton)
    assert float(global_mmcore.getProperty("DCam", "MaximumExposureMs")) == 5000


def test_enter_in_a_dialog_does_not_click_a_button(
    global_mmcore: CMMCorePlus, qtbot: QtBot
) -> None:
    dialog = QDialog()
    qtbot.addWidget(dialog)
    wdg = HardwareConfigWidget(dialog, mmcore=global_mmcore)
    QVBoxLayout(dialog).addWidget(wdg)
    dialog.show()
    _select_installed(wdg, "Camera")
    _delete_old_widgets()
    devices = global_mmcore.getLoadedDevices()
    edit = next(e for e in wdg._setup.findChildren(QLineEdit) if e.text() == "Camera")
    qtbot.keyClick(edit, Qt.Key.Key_Return)
    assert global_mmcore.getLoadedDevices() == devices
    for button in wdg.findChildren(QPushButton):
        assert not button.autoDefault()


def test_large_integer_limits(qtbot: QtBot) -> None:
    prop = Property(
        "Dev",
        "Prop",
        "3000000000",
        has_limits=True,
        upper_limit=2**32 - 1,
        property_type=PropertyType.Integer,
    )
    editor = _editor_for(prop, Mock())
    qtbot.addWidget(editor)
    assert isinstance(editor, QLineEdit)
    assert editor.text() == "3000000000"


def test_value_that_is_not_allowed(qtbot: QtBot) -> None:
    prop = Property("Dev", "Prop", "Undefined", allowed_values=("A", "B"))
    values: list[str] = []
    combo = _editor_for(prop, values.append)
    qtbot.addWidget(combo)
    assert combo.currentText() == ""
    assert combo.placeholderText() == "Undefined"
    combo.setCurrentText("A")
    assert values == ["A"]


def test_refused_value(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    _select_installed(wdg, "Camera")
    gain = wdg.model.get_device("Camera").get_property("Gain")
    with patch.object(wdg, "_show_installed") as show:
        wdg._on_property_changed(gain, "1")
        show.assert_not_called()
        wdg._on_property_changed(gain, "99999")
    warning.assert_called_once()
    assert gain.value == global_mmcore.getProperty("Camera", "Gain") != "99999"
    show.assert_called_once_with(wdg.model.get_device("Camera"))

    # a device that can't be read either
    broken = Mock(side_effect=RuntimeError("no answer"))
    with patch.object(global_mmcore, "setProperty", broken):
        with patch.object(global_mmcore, "getProperty", broken):
            wdg._on_property_changed(gain, "1")
    assert warning.call_count == 2


@pytest.mark.parametrize("installed", [True, False])
def test_refused_setup_value(
    wdg: HardwareConfigWidget,
    global_mmcore: CMMCorePlus,
    warning: Mock,
    installed: bool,
) -> None:
    set_property = global_mmcore.setProperty

    def refuse(device: str, prop: str, value: str) -> None:
        if value == "666":
            raise RuntimeError("refused")
        set_property(device, prop, value)

    if installed:
        _select_installed(wdg, "Camera")
        dev = wdg.model.get_device("Camera")
    else:
        dev = _begin_add_dcam(wdg)
    with patch.object(global_mmcore, "setProperty", refuse):
        prop = dev.get_property("MaximumExposureMs")
        wdg._setup.propertyChanged.emit(prop, "666")
        if not installed:
            wdg._finish_add()
    warning.assert_called_once()
    assert "refused" in warning.call_args.args[2]
    if installed:
        assert dev in wdg._failed
    else:
        assert wdg._pending is dev


def test_refused_initial_value(
    wdg: HardwareConfigWidget, global_mmcore: CMMCorePlus, warning: Mock
) -> None:
    set_property = global_mmcore.setProperty

    def refuse(device: str, prop: str, value: str) -> None:
        if prop == "MaximumExposureMs":
            raise RuntimeError("refused")
        set_property(device, prop, value)

    with patch.object(global_mmcore, "setProperty", refuse):
        _add(wdg, "DCam", "Cam2")
    warning.assert_not_called()


def test_unsaved_changes_label(wdg: HardwareConfigWidget, tmp_path: Path) -> None:
    wdg.show()
    assert not wdg._unsaved_label.isVisible()
    wdg._on_remove_requested(wdg.model.get_device("Z1"))
    assert wdg._unsaved_label.isVisible()
    wdg.setButtonsVisible(False)
    assert not wdg._unsaved_label.isVisible()
    wdg.setButtonsVisible(True)
    assert wdg.saveTo(str(tmp_path / "saved.cfg"))
    assert not wdg._unsaved_label.isVisible()


@pytest.mark.parametrize(
    ("reply", "file", "closes"),
    [
        ("Save", "saved.cfg", True),
        ("Save", "", False),  # dismissed the file dialog
        ("Discard", "", True),
        ("Cancel", "", False),
    ],
)
def test_closing_asks_to_save(
    wdg: HardwareConfigWidget, tmp_path: Path, reply: str, file: str, closes: bool
) -> None:
    button = QMessageBox.StandardButton[reply]
    path = str(tmp_path / file) if file else ""
    wdg._on_remove_requested(wdg.model.get_device("Z1"))
    with (
        patch.object(QMessageBox, "question", return_value=button) as question,
        patch.object(QFileDialog, "getSaveFileName", return_value=(path, "")),
    ):
        assert wdg.close() == closes
    question.assert_called_once()
    assert wdg.isDirty() == (not file)
    assert (tmp_path / "saved.cfg").exists() == bool(file)


def test_closing_without_unsaved_edits(
    wdg: HardwareConfigWidget, question: Mock
) -> None:
    assert wdg.close()
    question.assert_not_called()


def test_buttons_can_be_hidden(wdg: HardwareConfigWidget) -> None:
    wdg.show()
    assert all(button.isVisible() for button in wdg._button_icons)
    wdg.setButtonsVisible(False)
    assert not any(button.isVisible() for button in wdg._button_icons)


# ---------------------------- hooks ----------------------------


class _Pane(AvailableDevicesPane):
    def _row_values(self, dev: AvailableDevice) -> tuple[str, str, str]:
        library, adapter, dev_type = super()._row_values(dev)
        return f"{library}!", adapter, dev_type


class _SetupPane(DeviceSetupPane):
    pass


class _App(HardwareConfigWidget):
    """A widget that records the calls to its hooks."""

    def __init__(self, mmcore: CMMCorePlus) -> None:
        self.calls: list[tuple] = []
        super().__init__(mmcore=mmcore)

    def _confirm_load(self, path: str) -> bool:
        self.calls.append(("confirm_load", path))
        return "refused" not in path

    def _load_into_core(self, path: str) -> None:
        self.calls.append(("load", path))
        super()._load_into_core(path)

    def _confirm_save(self, path: str) -> str | None:
        self.calls.append(("confirm_save", path))
        return None if "refused" in path else path.replace("old.cfg", "new.cfg")

    def _write_config(self, path: str) -> None:
        self.calls.append(("write", path))
        if "broken" in path:
            raise OSError("disk full")
        super()._write_config(path)

    def _list_available(self) -> list[AvailableDevice]:
        self.calls.append(("list",))
        return [*super()._list_available(), EXTRA]

    def _initialize_device(self, dev: Device, *, reload: bool = False) -> None:
        self.calls.append(("initialize", dev.name, reload))
        super()._initialize_device(dev, reload=reload)

    def _create_available_pane(self) -> AvailableDevicesPane:
        return _Pane()

    def _create_setup_pane(self) -> DeviceSetupPane:
        return _SetupPane()


EXTRA = AvailableDevice(
    library="Extra", adapter_name="ExtraDev", device_type=DeviceType.Generic
)


@pytest.fixture
def app(global_mmcore: CMMCorePlus, qtbot: QtBot) -> _App:
    widget = _App(global_mmcore)
    qtbot.addWidget(widget)
    widget.calls.clear()
    return widget


def test_available_hooks(app: _App) -> None:
    row = app._available._devices.index(EXTRA)
    assert app._available._table.item(row, 0).text() == "Extra!"

    extra = QWidget()
    app._available_layout.addWidget(extra)
    app.show()
    assert extra.isVisible()
    assert extra.mapTo(app, extra.rect().topLeft()).y() > app._available.geometry().y()


def test_setup_pane_hook(app: _App) -> None:
    assert isinstance(app._setup, _SetupPane)
    _select_installed(app, "Z")
    assert app._setup.title() == "Z"


def test_load_hooks(app: _App) -> None:
    assert not app.loadFile("refused.cfg")
    assert app.calls == [("confirm_load", "refused.cfg")]
    app.calls.clear()
    assert app.loadFile(TEST_CONFIG)
    assert app.calls == [
        ("confirm_load", TEST_CONFIG),
        ("load", TEST_CONFIG),
        ("list",),
    ]


def test_save_hooks(app: _App, tmp_path: Path, warning: Mock) -> None:
    app._set_dirty(True)
    refused, broken, old, new = (
        str(tmp_path / f"{name}.cfg") for name in ("refused", "broken", "old", "new")
    )
    assert not app.saveTo(refused)
    assert app.calls == [("confirm_save", refused)]
    warning.assert_not_called()

    assert not app.saveTo(broken)
    assert "disk full" in warning.call_args.args[2]
    assert app.isDirty()

    app.calls.clear()
    assert app.saveTo(old)
    assert app.calls == [("confirm_save", old), ("write", new)]
    assert (tmp_path / "new.cfg").is_file()
    assert not (tmp_path / "old.cfg").exists()
    assert app.model.config_file == new


def test_initialize_hook(app: _App) -> None:
    def initialized() -> list[tuple]:
        calls = [call for call in app.calls if call[0] == "initialize"]
        app.calls.clear()
        return calls

    _add(app, "DCam", "Cam2")
    assert initialized() == [("initialize", "Cam2", True)]

    prop = app.model.get_device("Cam2").get_property("MaximumExposureMs")
    app._setup.propertyChanged.emit(prop, "5000")
    assert initialized() == [("initialize", "Cam2", False)]

    _rename(app, "Cam2", "Cam3")
    assert initialized() == [("initialize", "Cam3", False)]

    def select_first(dialog: PeripheralsDialog) -> int:
        dialog._table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        return QDialog.DialogCode.Accepted

    with patch.object(PeripheralsDialog, "exec", select_first):
        app._add_peripherals(app.model.get_device("DHub"))
    assert initialized() == [("initialize", app.model.devices[-1].name, False)]
