"""Widget to edit the hardware loaded in the core."""

from __future__ import annotations

import logging
import warnings
from contextlib import contextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pymmcore_plus import CFGGroup, CMMCorePlus, DeviceType, FocusDirection, Keyword
from pymmcore_plus.model import Device, Microscope, PixelSizeGroup
from qtpy.QtCore import QEvent, Qt, Signal
from qtpy.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStyle,
    QVBoxLayout,
    QWidget,
)
from superqt.iconify import QIconifyIcon

from pymmcore_widgets._busy import BusyOverlay, busy

from ._panes import (
    CORE_ROLES,
    WARNING_COLOR,
    WARNING_ICON,
    AvailableDevicesPane,
    CoreRolesPane,
    InstalledDevicesPane,
    set_button_icon,
    unique_label,
)
from ._peripherals import PeripheralsDialog, PeripheralSetupDialog
from ._presets import preset_settings, relabel_presets
from ._setup_pane import DeviceSetupPane

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from pymmcore_plus.model import AvailableDevice, Property
    from qtpy.QtGui import QCloseEvent, QHideEvent, QResizeEvent, QShowEvent

CFG_FILTER = "Micro-Manager config (*.cfg);;All files (*)"
# of pymmcore-plus <= 0.19, for the pixel size lines its model doesn't read
_PIXEL_SIZE_WARNING = (
    "Command 'PixelSize(Angle_dxdz|Angle_dydz|OptimalZ_Um)' not implemented"
)

logger = logging.getLogger(__name__)


@contextmanager
def _carry_on(action: str) -> Iterator[None]:
    """Log, rather than raise, a failure of a best-effort hardware step."""
    try:
        yield
    except Exception as e:
        logger.warning("Failed to %s: %s", action, e)


def _serial_device(name: str, library: str) -> Device:
    return Device(
        name=name,
        library=library,
        adapter_name=name,
        device_type=DeviceType.Serial,
    )


def _relabel(dev: Device, label: str) -> None:
    """Change the label of `dev`, in the model only."""
    dev.name = label
    for prop in dev.properties:
        prop.device_name = label


class HardwareConfigWidget(QWidget):
    """Edit the hardware loaded in the core, and save it as a configuration file.

    It lists the devices of all the installed adapters, the ones loaded in the core
    with the settings they need, and the default device for each Core role.

    Adding, removing or renaming a device, and changing a property or a role, acts on
    the running core right away. Only saving the file is deferred: nothing restores
    the previous system. Closing the widget asks whether to save unsaved edits; if it
    is in another window, that window has to check `isDirty` when it is closed.

    A device that fails to load stays in the configuration, to be set up again.

    The default devices are those of the configuration. They don't follow the core's
    current ones, which other widgets and presets change.

    Parameters
    ----------
    parent : QWidget | None
        Optional parent widget. By default, None.
    mmcore : CMMCorePlus | None
        Optional [`pymmcore_plus.CMMCorePlus`][] micromanager core.
        By default, None. If not specified, the widget will use the active
        (or create a new)
        [`CMMCorePlus.instance`][pymmcore_plus.core._mmcore_plus.CMMCorePlus.instance].

    Attributes
    ----------
    dirtyChanged : Signal(bool)
        Emitted when the configuration gets its first unsaved edit, and when it has
        none left: saved, discarded or undone by hand.
    statusMessage : Signal(str)
        Emitted with a short message after an edit, e.g. for a status bar.

    Notes
    -----
    An application can subclass this widget and override `_confirm_load`,
    `_load_into_core`, `_confirm_save`, `_write_config`, `_list_available`,
    `_initialize_device`, `_create_available_pane` and `_create_setup_pane`. The
    last two and `_list_available` are called while the widget is being created.
    Widgets added to `_available_layout` show below the available devices.
    """

    dirtyChanged = Signal(bool)
    statusMessage = Signal(str)

    # relative widths of the panes
    _SPLIT = (10, 9, 6)

    def __init__(
        self, parent: QWidget | None = None, *, mmcore: CMMCorePlus | None = None
    ) -> None:
        super().__init__(parent)
        self._core = mmcore or CMMCorePlus.instance()
        self._set_model(Microscope())
        # device loaded into core but not yet initialized/committed to the model
        self._pending: Device | None = None
        # serial device backing the "Port" of the pending one, with the settings to
        # give it: not the one of the model, if it's installed
        self._pending_port: Device | None = None
        # an installed port that the pending device's settings were given to, with
        # the properties it had before
        self._port_restore: tuple[Device, list[Property]] | None = None
        self._selected_available: AvailableDevice | None = None
        # not Microscope.is_dirty(), which is True even right after mark_clean()
        self._dirty = False
        # the values when the configuration was last loaded or saved, or when the
        # widget was last shown without unsaved edits
        self._clean_values: tuple[object, ...] = ()
        # whether a configuration is being loaded or reset by this widget, which
        # then ignores the event that is emitted for it
        self._loading = False
        self._split_seeded = False

        self._available = self._create_available_pane()
        self._installed = InstalledDevicesPane()
        self._roles = CoreRolesPane()
        self._setup = self._create_setup_pane()
        self._overlay = BusyOverlay(self)

        available = QWidget()
        self._available_layout = QVBoxLayout(available)
        self._available_layout.setContentsMargins(0, 0, 0, 0)
        self._available_layout.addWidget(self._available, 1)

        self._details = QSplitter(Qt.Orientation.Vertical)
        self._details.addWidget(self._installed)
        self._details.addWidget(self._setup)

        # available devices | installed devices over settings | default devices
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.addWidget(available)
        self._splitter.addWidget(self._details)
        self._splitter.addWidget(self._roles)
        for i, stretch in enumerate(self._SPLIT):
            self._splitter.setStretchFactor(i, stretch)

        self._buttons = QWidget()
        buttons_layout = QHBoxLayout(self._buttons)
        self._button_icons: dict[QPushButton, str] = {}
        for text, icon, slot in (
            ("New", "material-symbols:add-box-outline-rounded", self.newConfig),
            ("Load…", "material-symbols:upload-rounded", self.loadConfig),
            ("Save…", "material-symbols:save-outline-rounded", self.saveConfig),
        ):
            button = QPushButton(text)
            button.setProperty("variant", "primary")
            button.setAutoDefault(False)  # for Enter, if this is in a dialog
            button.clicked.connect(slot)
            buttons_layout.addWidget(button)
            self._button_icons[button] = icon
        buttons_layout.addStretch()
        unsaved_icon = QLabel()
        warning = QIconifyIcon(WARNING_ICON, color=WARNING_COLOR)
        unsaved_icon.setPixmap(warning.pixmap(16, 16))
        self._unsaved_label = QLabel("Unsaved changes")
        for label in (unsaved_icon, self._unsaved_label):
            label.hide()
            buttons_layout.addWidget(label)
            self.dirtyChanged.connect(label.setVisible)

        layout = QVBoxLayout(self)
        left, _, right, bottom = layout.getContentsMargins()
        layout.setContentsMargins(left, 0, right, bottom)
        layout.setSpacing(0)
        layout.addWidget(self._buttons)
        layout.addWidget(self._splitter, 1)
        self._update_spacing()
        self._update_icons()

        self._available.deviceSelected.connect(self._on_available_selected)
        self._installed.deviceSelected.connect(self._on_installed_selected)
        self._roles.roleChanged.connect(self._on_role_changed)
        self._setup.addRequested.connect(self._begin_add)
        self._setup.addConfirmed.connect(self._finish_add)
        self._setup.addCancelled.connect(self._cancel_add)
        self._setup.peripheralsRequested.connect(self._add_peripherals)
        self._setup.propertyChanged.connect(self._on_property_changed)
        self._setup.delayChanged.connect(self._on_delay_changed)
        self._setup.renameRequested.connect(self._rename_device)
        self._setup.stateLabelChanged.connect(self._on_state_label_changed)
        self._setup.focusDirectionChanged.connect(self._on_focus_direction_changed)
        self._setup.portSelected.connect(self._on_port_selected)
        self._setup.initializeRequested.connect(self._retry_device)
        self._setup.removeRequested.connect(self._on_remove_requested)

        self._core.events.systemConfigurationLoaded.connect(
            self._on_system_config_loaded
        )
        self.destroyed.connect(self._disconnect)

        self.reloadModel()

    # ------------------------- Public API -------------------------

    @property
    def model(self) -> Microscope:
        """The configuration being edited."""
        return self._model

    def isDirty(self) -> bool:
        """Whether the configuration has unsaved edits."""
        return self._dirty

    def commitEdits(self) -> None:
        """Apply what is being typed in an editor, as when it loses the focus.

        An application should call it before it checks `isDirty`.
        """
        editor = QApplication.focusWidget()
        if editor is not None and self._setup.isAncestorOf(editor):
            editor.clearFocus()

    def reloadModel(self) -> None:
        """Rebuild the configuration from the current state of the core."""
        self._reload("Scanning device adapters…")

    def newConfig(self) -> None:
        """Start from an empty configuration, asking before discarding edits."""
        if self._confirm_discard("Start a new configuration?"):
            self.resetConfig()

    def loadConfig(self) -> None:
        """Ask for a configuration file and load it."""
        if not self._confirm_discard("Load a different configuration?"):
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Load hardware configuration", "", CFG_FILTER
        )
        if path:
            try:
                self.loadFile(path)
            except Exception as e:
                self._warn(f"Failed to load {path}:\n\n{e}")

    def loadFile(self, path: str) -> bool:
        """Load the configuration file `path` into the core.

        Unsaved edits are discarded without asking. If only some devices fail, the
        others are loaded and the user is told. Returns False if the load was refused,
        and raises an exception if it failed.
        """
        if not self._confirm_load(path):
            return False
        self._cancel_add()
        self._loading = True
        try:
            with busy(self._overlay, f"Loading {Path(path).name}…"):
                try:
                    self._load_into_core(path)
                except FileNotFoundError:
                    raise  # before unloading anything
                except Exception as error:
                    try:
                        self._load_each_device(path)
                    except Exception as e:
                        logger.warning("Failed to load devices of %s: %s", path, e)
                        self._read_core("")
                        raise error from None  # it says more
                    if not self._failed:
                        raise  # for something other than a device
                else:
                    # an error here is not one of the devices, which are loaded
                    # (as the core has it, e.g. resolved, to know its event)
                    self._read_core(self._core.systemConfigurationFile() or path)
        finally:
            self._loading = False
        if self._failed:
            listing = "\n".join(f"  • {d.name}: {e}" for d, e in self._failed.items())
            self._warn(
                f"Some devices of {Path(path).name} could not be loaded:\n\n{listing}"
                "\n\nThey are still part of the configuration. Select one to change "
                "its settings and initialize it."
            )
        return True

    def promptSavePath(self) -> str:
        """Ask where to save, returning "" if the dialog was dismissed."""
        self.commitEdits()  # before the dialog takes the focus
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save hardware configuration",
            self._model.config_file or "MMConfig.cfg",
            CFG_FILTER,
        )
        return str(path)

    def saveConfig(self) -> bool:
        """Ask where to save the configuration and save it.

        Returns False if it was not saved.
        """
        path = self.promptSavePath()
        return bool(path) and self.saveTo(path)

    def saveTo(self, path: str) -> bool:
        """Save the configuration to `path`, with the core's groups and pixel sizes.

        Returns False, after telling the user why, if it was not saved.
        """
        self.commitEdits()
        if (target := self._confirm_save(path)) is None:
            return False
        # edited on the core, here (the Core device) or elsewhere
        self._update_presets()
        with _carry_on("read config groups from the core"):
            self._model.update_config_groups_from_core(self._core)
        with _carry_on("read pixel sizes from the core"):
            self._model.pixel_size_group = PixelSizeGroup.create_from_core(self._core)
        with _carry_on("read the Core device"):
            self._model.core_device.update_from_core(self._core)
        for prop in self._model.core_device.properties:
            prop.value = self._default_roles.get(prop.name, prop.value)
        try:
            self._write_config(target)
        except Exception as e:
            self._warn(f"Failed to save {target}:\n\n{e}")
            return False
        self._model.config_file = target
        self._mark_clean()
        self.statusMessage.emit(f"Saved {Path(target).name}")
        return True

    def resetConfig(
        self,
        message: str = "Starting a new configuration…",
        *,
        before_scan: Callable[[], None] | None = None,
    ) -> None:
        """Unload everything and start from an empty configuration, without asking.

        Parameters
        ----------
        message : str
            Message to show meanwhile.
        before_scan : Callable[[], None] | None
            Called once everything is unloaded and before listing the available
            devices, e.g. to change where the core looks for device adapters.
        """
        self._cancel_add()
        self._loading = True
        try:
            with busy(self._overlay, message):
                self._clear_core()
                self._set_model(Microscope())
                if before_scan is not None:
                    before_scan()
                self._refresh_all()
            self._mark_clean()
            self._core.events.systemConfigurationLoaded.emit()
        finally:
            self._loading = False

    def setButtonsVisible(self, visible: bool) -> None:
        """Show or hide the row of New, Load… and Save…, and of unsaved changes."""
        self._buttons.setVisible(visible)

    # --------------------- Hooks for subclasses ---------------------

    def _confirm_load(self, path: str) -> bool:
        """Return whether to load the configuration file `path`."""
        return True

    def _load_into_core(self, path: str) -> None:
        """Load the configuration file `path` into the core."""
        # not through the model, whose parser doesn't apply System/Startup and roles
        self._core.loadSystemConfiguration(path)

    def _confirm_save(self, path: str) -> str | None:
        """Return the path to save to instead of `path`, or None not to save."""
        return path

    def _write_config(self, path: str) -> None:
        """Write the model to `path`. An exception is reported as a failed save."""
        self._model.save(path)

    def _list_available(self) -> list[AvailableDevice]:
        """Return the devices that can be added."""
        with _carry_on("list the available devices"):
            self._model.load_available_devices(self._core)
        return list(self._model.available_devices)

    def _initialize_device(self, dev: Device, *, reload: bool = False) -> None:
        """Initialize `dev` with its pre-init values, after reloading it if asked."""
        # as `Device.initialize`, but with the focus direction of a new stage
        if reload:
            dev.load(self._core, reload=True)
        for prop in dev.properties:
            if prop.is_pre_init and not prop.is_read_only:
                prop.apply_to_core(
                    self._core, then_update=False, on_err=self._raise_if_not_set
                )
        self._core.initializeDevice(dev.name)
        dev.initialized = True
        if all(d is not dev for d in self._model.devices):
            self._read_focus_direction(dev)
        dev.apply_to_core(self._core)

    def _raise_if_not_set(self, prop: Any, _: str, error: Exception) -> None:
        # a device may refuse its own initial value, e.g. "Undefined"
        if self._core.getProperty(prop.device_name, prop.name) != prop.value:
            raise error

    def _create_available_pane(self) -> AvailableDevicesPane:
        """Return the pane listing the devices that can be added."""
        return AvailableDevicesPane()

    def _create_setup_pane(self) -> DeviceSetupPane:
        """Return the pane setting up the selected device."""
        return DeviceSetupPane()

    # ------------------------- Qt events -------------------------

    def closeEvent(self, a0: QCloseEvent | None) -> None:
        if a0 is not None and not self._confirm_close():
            a0.ignore()
            return
        self._cancel_add()
        super().closeEvent(a0)

    def resizeEvent(self, a0: QResizeEvent | None) -> None:
        super().resizeEvent(a0)
        self._overlay.setGeometry(self.rect())

    def showEvent(self, a0: QShowEvent | None) -> None:
        super().showEvent(a0)
        if not self._dirty:
            self._mark_clean()  # what changed elsewhere meanwhile is no edit
        if not self._split_seeded:
            # not in __init__: at the default width, the minimum width of the
            # available devices would skew the sizes for good
            self._split_seeded = True
            width = self._splitter.width()
            total = sum(self._SPLIT)
            self._splitter.setSizes([width * part // total for part in self._SPLIT])
            self._details.setSizes([self._details.height() // 2] * 2)

    def hideEvent(self, a0: QHideEvent | None) -> None:
        # e.g. in another tab, where the core would have a device not initialized
        if a0 is not None and not a0.spontaneous():  # not if minimized
            self._cancel_add()
        super().hideEvent(a0)

    def changeEvent(self, a0: QEvent | None) -> None:
        super().changeEvent(a0)
        if a0 is not None and a0.type() in (
            QEvent.Type.PaletteChange,
            QEvent.Type.StyleChange,
        ):
            self._update_icons()
        if a0 is not None and a0.type() == QEvent.Type.StyleChange:
            self._update_spacing()

    def _update_spacing(self) -> None:
        """Space the buttons and the panes' content by the style's button margin."""
        # the layout spacing and margin of some styles are much larger
        spacing = self.style().pixelMetric(QStyle.PixelMetric.PM_ButtonMargin)
        self._buttons.layout().setContentsMargins(0, spacing, 0, 2 * spacing)
        for pane in (self._available, self._installed, self._setup, self._roles):
            pane.layout().setSpacing(spacing)
            pane.layout().setContentsMargins(spacing, spacing, spacing, spacing)

    def _update_icons(self) -> None:
        for button, icon in self._button_icons.items():
            set_button_icon(button, icon, self.palette())

    # ------------------------- Core events -------------------------

    def _disconnect(self) -> None:
        self._core.events.systemConfigurationLoaded.disconnect(
            self._on_system_config_loaded
        )

    def _on_system_config_loaded(self) -> None:
        if not (self._loading or self._has_core_state()):
            # gone, and their labels may now be those of other devices
            self._pending = self._pending_port = self._port_restore = None
            self._reload("Loading configuration…")

    def _has_core_state(self) -> bool:
        """Whether the core has the configuration of the model, as it was loaded.

        MMCore reports a load or an unload only afterwards, from another thread:
        that of this widget once it's done. Reading the core again would scan the
        adapters again, and forget the devices that failed to load.
        """
        devices: set[str] = set(self._core.getLoadedDevices())
        if not self._model.devices:
            return devices == {Keyword.CoreDevice}  # whatever file it had
        loaded = {d.name for d in self._model.devices if d not in self._failed}
        return (
            self._core.systemConfigurationFile() == self._model.config_file
            and devices == {Keyword.CoreDevice, *loaded}
        )

    # ------------------------- Refreshing -------------------------

    def _reload(self, message: str) -> None:
        with busy(self._overlay, message):
            self._cancel_add()
            file = self._core.systemConfigurationFile()
            if len(self._core.getLoadedDevices()) <= 1:  # only the Core
                file = None  # the core keeps it after unloading everything
            self._read_core(file or "")

    def _read_core(self, config_file: str) -> None:
        """Rebuild the model, loaded from `config_file`, from the core."""
        model = Microscope(config_file=config_file)
        # the available devices are listed below
        model.update_from_core(self._core, exclude=("available_devices",))
        for dev in model.devices:
            self._read_focus_direction(dev)
        self._set_model(model)
        self._refresh_all()
        self._mark_clean()

    def _read_focus_direction(self, dev: Device) -> None:
        # the model doesn't
        if dev.device_type is DeviceType.Stage:
            with _carry_on(f"read the focus direction of {dev.name!r}"):
                direction = self._core.getFocusDirection(dev.name)
                dev.focus_direction = FocusDirection(direction)

    def _set_model(self, model: Microscope) -> None:
        self._model = model
        # devices that are not loaded in the core, with the error
        self._failed: dict[Device, str] = {}
        # Core roles that no device fills since theirs failed
        self._vacant_roles: dict[str, Device] = {}
        # new labels, by the old one
        self._renamed: dict[str, str] = {}
        self._read_default_roles()

    def _load_each_device(self, path: str) -> None:
        """Load the devices of `path` that can be, unlike the core's all or nothing."""
        core = self._core
        # relative to the core's adapters otherwise, which it then found
        if (file := Path(path).expanduser()).is_file():
            path = str(file.resolve())
        else:
            path = core.systemConfigurationFile() or path
        if hasattr(core, "isPyDevice") and "#py " in Path(path).read_text():
            raise NotImplementedError("the model doesn't read Python devices")
        model = Microscope(config_file=path)
        with warnings.catch_warnings():
            # TODO: remove with pymmcore-plus > 0.19, which reads these lines
            warnings.filterwarnings("ignore", _PIXEL_SIZE_WARNING, RuntimeWarning)
            model.load_config(path)

        # the file has no types, and neither have the peripherals of a loaded hub
        types = {
            (d.library, d.adapter_name): d.device_type
            for d in self._model.available_devices
            if d.library_hub is None
        }
        self._clear_core()
        self._set_model(model)
        for dev in model.devices:
            key = (dev.library, dev.adapter_name)
            dev.device_type = types.get(key, dev.device_type)
        order = {DeviceType.Serial: 0, DeviceType.Hub: 1}
        for dev in sorted(model.devices, key=lambda d: order.get(d.device_type, 2)):
            self._load_device(dev)

        for group in model.config_groups.values():
            with _carry_on(f"define {group.name!r}"):
                group.apply_to_core(core, then_update=False)
        with _carry_on("define the pixel sizes"):
            model.pixel_size_group.apply_to_core(core, then_update=False)
        failed = {d.name: d for d in self._failed}
        for prop in model.core_device.properties:
            if prop.value in failed:
                self._vacant_roles[prop.name] = failed[prop.value]
            elif prop.value:
                with _carry_on(f"set the Core {prop.name}"):
                    core.setProperty(Keyword.CoreDevice, prop.name, prop.value)
        startup = model.config_groups.get(CFGGroup.System)
        if startup and (preset := startup.presets.get(CFGGroup.System_Startup)):
            for setting in preset.settings:
                with _carry_on(f"apply the startup setting {setting}"):
                    core.setProperty(*setting)
        with _carry_on("wait for the devices"):
            core.waitForSystem()
            core.updateSystemStateCache()

        self._read_default_roles()
        self._sync_roles()
        self._refresh_all()
        self._mark_clean()
        core.events.systemConfigurationLoaded.emit()

    def _clear_core(self) -> None:
        core = self._core
        with _carry_on("unload all devices"):
            core.unloadAllDevices()
        # these don't go with the devices
        for group in core.getAvailableConfigGroups():
            with _carry_on(f"delete config group {group!r}"):
                core.deleteConfigGroup(group)
        for pixel_config in core.getAvailablePixelSizeConfigs():
            with _carry_on(f"delete pixel size config {pixel_config!r}"):
                core.deletePixelSizeConfig(pixel_config)
        with _carry_on("reset auto shutter"):
            core.setAutoShutter(True)

    def _refresh_all(self) -> None:
        self._refresh_devices()
        self._refresh_roles()
        self._setup.show_empty()

    def _refresh_devices(self) -> None:
        self._refresh_available()
        self._refresh_installed()

    def _refresh_installed(self) -> None:
        self._installed.set_devices(self._model.devices, self._failed)

    def _refresh_available(self) -> None:
        self._available.set_devices(self._list_available())

    def _editable_values(self) -> tuple[object, ...]:
        """Return the values of all that can be edited here."""
        devices = [
            (
                (dev.name, dev.library, dev.adapter_name, dev.parent_label),
                [(p.name, p.value) for p in dev.properties if p.is_pre_init],
                dev.delay_ms,
                dev.focus_direction,
                # of a stage, pymmcore-plus has something else there
                dev.labels if dev.device_type is DeviceType.State else (),
            )
            # by label: a device removed and added again goes to the end
            for dev in sorted(self._model.devices, key=lambda d: d.name)
        ]
        return devices, self._default_roles.copy(), preset_settings(self._core)

    def _mark_clean(self) -> None:
        self._clean_values = self._editable_values()
        self._set_dirty(False)

    def _update_dirty(self) -> None:
        self._set_dirty(self._editable_values() != self._clean_values)

    def _set_dirty(self, dirty: bool) -> None:
        if dirty != self._dirty:
            self._dirty = dirty
            self.dirtyChanged.emit(dirty)

    # ------------------------- Selection -------------------------

    def _on_available_selected(self, dev: AvailableDevice | None) -> None:
        self._selected_available = dev
        if self._pending is not None:
            # A bare deselection is not the user picking something else. Picking
            # another device is the same as Cancel, which then shows that device.
            if dev is not None:
                self._cancel_add()
        elif dev is None:
            self._setup.show_empty()
        else:
            # only the list the setup pane is about shows a selection
            self._installed.clear_selection()
            self._show_available(dev)

    def _on_installed_selected(self, dev: Device | None) -> None:
        if dev is None:
            return
        self._cancel_add()
        self._available.clear_selection()
        self._show_installed(dev)

    def _show_available(self, dev: AvailableDevice) -> None:
        label = unique_label(dev.adapter_name, self._taken_labels())
        self._setup.show_available(dev, label)

    def _show_installed(self, dev: Device) -> None:
        port = self._device(dev.port) if dev.port else None
        error = self._failed.get(dev, "")
        self._setup.show_installed(dev, self._serial_devices(), port, error)

    def _taken_labels(self) -> set[str]:
        return {*(d.name for d in self._model.devices), *self._core.getLoadedDevices()}

    def _label_error(self, label: str) -> str:
        """Return why a device can't be given this `label`, or "" if it can."""
        if not label:
            return "Please provide a device label."
        if "," in label or label.lower() == "core":
            return f"{label!r} is not a valid device label."
        if label in self._taken_labels():
            return f"A device labelled {label!r} already exists."
        return ""

    def _device(self, label: str) -> Device | None:
        """Return the installed device with this `label`, if any."""
        return next((d for d in self._model.devices if d.name == label), None)

    def _serial_devices(self) -> list[Device]:
        """Return the serial devices that can be used, installed or not."""
        installed = [
            d for d in self._model.devices if d.device_type is DeviceType.Serial
        ]
        adapters = {(d.library, d.adapter_name) for d in installed}
        available = [
            d
            for d in self._model.available_serial_devices
            if (d.library, d.adapter_name) not in adapters
        ]
        return [*(d for d in installed if d not in self._failed), *available]

    # ------------------------- Adding -------------------------

    def _begin_add(self, label: str) -> None:
        """Load the selected device so its pre-init properties can be set."""
        if (av := self._selected_available) is None:
            return
        label = label.strip()
        if error := self._label_error(label):
            self._warn(error)
            return

        self._cancel_add()
        dev = Device(
            name=label,
            library=av.library,
            adapter_name=av.adapter_name,
            device_type=av.device_type,
            description=av.description,
        )
        try:
            dev.load(self._core)
            dev.update_from_core(self._core)
        except Exception as e:
            with _carry_on(f"unload {dev.name!r}"):
                dev.unload(self._core)
            self._warn(f"Failed to load {label!r}:\n\n{e}")
            return

        self._pending = dev
        if any(p.is_pre_init for p in dev.properties):
            self._show_pending(dev)
        else:
            self._finish_add()

    def _show_pending(self, dev: Device) -> None:
        self._setup.show_pending(dev, self._serial_devices(), self._pending_port)

    def _on_port_selected(self, prop: Property, name: str, library: str) -> None:
        """Load the chosen serial device so its settings can be configured.

        MMCore only accepts a *loaded* serial device as a "Port" value, so the
        port is loaded up front and initialized before the device that uses it.
        """
        if (dev := self._pending) is None:
            self._change_port(prop, name, library)
            return
        self._unload_pending_port()

        if name and library:
            # another device may already be using it
            installed = self._device(name)
            port = installed.replace() if installed else _serial_device(name, library)
            try:
                if name not in self._core.getLoadedDevices():
                    port.load(self._core)
                port.update_from_core(self._core)
                self._pending_port = port
            except Exception as e:
                self._warn(f"Failed to open port {name!r}:\n\n{e}")

        dev.port = name
        self._show_pending(dev)

    def _change_port(self, prop: Property, name: str, library: str) -> None:
        """Connect an installed device to another port, added if it's new."""
        if (dev := self._device(prop.device_name)) is None:
            return
        old = dev.port
        if library and self._device(name) is None:
            port = _serial_device(name, library)
            if not self._load_device(port):
                self._warn(f"Failed to open port {name!r}:\n\n{self._failed.pop(port)}")
                self._show_installed(dev)
                return
            # before the device that uses it, also in the file
            self._model.devices.insert(self._model.devices.index(dev), port)
        self._on_property_changed(prop, name)
        if self._remove_unused_ports({old}):
            self._update_presets()
            self._update_dirty()
        self._refresh_devices()
        self._show_installed(dev)

    def _unload_pending_port(self) -> None:
        """Drop a provisionally-loaded port device."""
        self._restore_port()
        port, self._pending_port = self._pending_port, None
        if port is None or port.name not in self._core.getLoadedDevices():
            return
        # not if it's installed, and may be in use
        if (installed := self._device(port.name)) is None or installed in self._failed:
            with _carry_on(f"unload {port.name!r}"):
                port.unload(self._core)

    def _add_pending_port(self, port: Device) -> Device | None:
        """Initialize the `port` of the pending device.

        Returns it if it's new, to add with the device once that is initialized.
        """
        core = self._core
        properties = [replace(prop) for prop in port.properties]
        if (installed := self._device(port.name)) is None:
            dev = port.replace(properties=properties)
        elif installed not in self._failed and all(
            core.getProperty(prop.device_name, prop.name) == prop.value
            for prop in properties
            if not prop.is_read_only
        ):
            return None  # don't reopen a port that other devices may be using
        else:
            dev = installed
            if self._port_restore is None:  # not those of a failed attempt
                self._port_restore = (dev, dev.properties)
            dev.properties = properties
        # its settings only take effect on a fresh initialization
        if dev.name in core.getLoadedDevices():
            dev.unload(core)
        if not self._load_device(dev):
            error = self._failed[dev]
            if installed is None:
                del self._failed[dev]
            else:
                self._restore_port()  # for the devices that use it
            raise RuntimeError(error)
        return dev if installed is None else None

    def _restore_port(self) -> None:
        """Open an installed port again with its settings from before the add."""
        if (restore := self._port_restore) is None:
            return
        self._port_restore = None
        port, properties = restore
        port.properties = properties
        self._load_device(port)  # listed as failed if it fails
        self._refresh_installed()
        self._update_dirty()

    def _finish_add(self) -> None:
        """Initialize the pending device and commit it to the model."""
        if (dev := self._pending) is None:
            return
        # before the device that uses it, which could otherwise fail or hang
        new_port = None
        if (port := self._pending_port) is not None:
            try:
                new_port = self._add_pending_port(port)
            except Exception as e:
                self._refresh_installed()
                self._update_dirty()
                self._warn(f"Failed to initialize port {port.name!r}:\n\n{e}")
                return
            self._refresh_installed()
            self._update_dirty()

        try:
            # reload first: a previous failed attempt can leave the device
            # half-initialized in the core
            self._initialize_device(dev, reload=True)
        except Exception as e:
            self._warn(f"Failed to initialize {dev.name!r}:\n\n{e}")
            if not any(p.is_pre_init for p in dev.properties):
                # nothing to change before a retry, which is to add it again
                self._cancel_add()
            return

        self._port_restore = None  # its new settings are those of the device
        # the port isn't kept for a device that is not added, as in Micro-Manager
        if new_port is not None:
            self._model.devices.append(new_port)
        self._model.devices.append(dev)
        self._pending = self._pending_port = None
        # before offering the peripherals, which a new hub makes available
        self._refresh_devices()
        self._sync_roles()
        self._update_dirty()
        if dev.device_type is DeviceType.Hub:
            self._add_peripherals(dev, asked=False)
        self._show_installed(dev)

    def _add_peripherals(self, hub: Device, *, asked: bool = True) -> None:
        """Offer to add the hub's remaining peripherals.

        If there are none, the user is told only if `asked` for them.
        """
        dlg = PeripheralsDialog(hub, self._model, self)
        if not dlg.has_peripherals():
            if asked:
                self._warn(
                    f"There are no available peripheral devices for {hub.name!r}."
                )
            return
        if not dlg.exec():
            return

        failures: dict[str, str] = {}
        for child in dlg.selected_peripherals():
            if error := self._label_error(child.name):
                failures[child.name] = error
                continue
            try:
                child.load(self._core)
                # sets the parent, before initializing
                child.apply_to_core(self._core, exclude=("delay_ms", "focus_direction"))
                if any(p.is_pre_init for p in child.properties):
                    if not PeripheralSetupDialog(child, self).exec():
                        child.unload(self._core)
                        continue
                self._initialize_device(child)
            except Exception as e:
                failures[child.name] = str(e)
                with _carry_on(f"unload {child.name!r}"):
                    child.unload(self._core)
                continue
            self._model.devices.append(child)
            self._update_dirty()

        self._refresh_devices()
        self._sync_roles()
        self._update_dirty()
        if failures:
            listing = "\n".join(f"  • {n}: {m}" for n, m in failures.items())
            self._warn(f"Some peripherals could not be added:\n\n{listing}")

    def _cancel_add(self) -> None:
        """Unload the pending device, if any."""
        if (dev := self._pending) is None:
            return
        self._pending = None
        self._unload_pending_port()
        with _carry_on(f"unload {dev.name!r}"):
            dev.unload(self._core)
        if self._selected_available is not None:
            self._show_available(self._selected_available)
        else:
            self._setup.show_empty()

    # ------------------------- Removing -------------------------

    def _on_remove_requested(self, dev: Device) -> None:
        # they would keep a port that is not in the file
        if users := [d.name for d in self._model.devices if d.port == dev.name]:
            self._warn(
                f"{dev.name!r} can't be removed, as it's the port of "
                f"{', '.join(map(repr, users))}. Remove them or change their port "
                "first."
            )
            return
        # removing a hub orphans its peripherals, so drop them too
        doomed = [d for d in self._model.devices if d.parent_label == dev.name]
        ports = self._ports_used_only_by([*doomed, dev])
        if not self._confirm_remove(dev, doomed, ports):
            return
        for victim in (*doomed, dev, *ports):  # they may need the hub to shut down
            self._remove_device(victim)
        self._update_presets()
        self._refresh_devices()
        self._sync_roles()
        self._update_dirty()
        self._setup.show_empty()

    def _ports_used_only_by(self, devices: list[Device]) -> list[Device]:
        """Return the installed serial devices that no other device uses.

        Micro-Manager keeps only the ports in use.
        """
        others = [d for d in self._model.devices if all(d is not g for g in devices)]
        unused = {d.port for d in devices} - {d.port for d in others}
        return [d for d in others if d.name in unused]

    def _confirm_remove(
        self, dev: Device, peripherals: list[Device], ports: list[Device]
    ) -> bool:
        """Ask before removing `dev`, saying what goes with it."""
        lines = [f"Remove {dev.name!r}?"]
        if peripherals:
            names = ", ".join(d.name for d in peripherals)
            lines.append(f"Its peripherals are removed too: {names}.")
        if ports:
            names = ", ".join(d.name for d in ports)
            lines.append(f"And the ports that no other device uses: {names}.")
        labels = {d.name for d in (dev, *peripherals, *ports)}
        groups = sorted(
            {
                group or "pixel sizes"
                for (group, _), settings in preset_settings(self._core).items()
                if any(setting[0] in labels for setting in settings)
            }
        )
        if groups:
            them = "them" if len(labels) > 1 else "it"
            lines.append(
                f"The presets of {', '.join(groups)} lose the settings of {them}, "
                f"which adding {them} again doesn't bring back."
            )
        buttons = QMessageBox.StandardButton
        reply = QMessageBox.question(
            self,
            "Remove device",
            "\n\n".join(lines),
            buttons.Yes | buttons.Cancel,
            buttons.Cancel,
        )
        return bool(reply == buttons.Yes)

    def _remove_device(self, dev: Device) -> None:
        # a label that was given again, or may be
        self._renamed = {
            old: new for old, new in self._renamed.items() if dev.name not in (old, new)
        }
        self._model.devices = [d for d in self._model.devices if d is not dev]
        if self._failed.pop(dev, None) is None:
            with _carry_on(f"unload {dev.name!r}"):
                dev.unload(self._core)
        self._pop_vacant_roles(dev)

    def _remove_unused_ports(self, labels: set[str | None]) -> bool:
        """Remove the serial devices of `labels` that no device uses anymore.

        Micro-Manager keeps only the ports in use. Returns whether any was removed.
        """
        unused = labels - {d.port for d in self._model.devices}
        ports = [d for d in self._model.devices if d.name in unused]
        for port in ports:
            self._remove_device(port)
        return bool(ports)

    # ------------------------- Editing -------------------------

    def _load_device(self, dev: Device, label: str = "") -> bool:
        """Load `dev` (again), with a new `label` if given, and initialize it.

        It keeps its settings. Returns False if it failed: `dev` is then not loaded.
        """
        core = self._core
        delay = dev.delay_ms
        hub = self._device(dev.parent_label) if dev.parent_label else None
        try:
            self._unload_device(dev)
            if label:
                _relabel(dev, label)
            if hub is not None and hub in self._failed:
                # MMCore would initialize it, with no hub
                raise RuntimeError(f"Its hub, {hub.name!r}, failed to initialize.")
            dev.load(core)
            dev.device_type = core.getDeviceType(dev.name)
            if dev.parent_label:
                core.setParentLabel(dev.name, dev.parent_label)
            self._initialize_device(dev)
        except Exception as e:
            self._failed[dev] = str(e) or repr(e)  # shown only if not empty
            dev.delay_ms = delay
            if dev.name in core.getLoadedDevices():
                with _carry_on(f"unload {dev.name!r}"):
                    dev.unload(core)
            return False

        self._failed.pop(dev, None)
        if dev.uses_delay:
            self._set_delay(dev, delay)
        for role in self._pop_vacant_roles(dev):
            if not self._core_role(role):
                with _carry_on(f"set the Core {role} device"):
                    core.setProperty(Keyword.CoreDevice, role, dev.name)
        return True

    def _unload_device(self, dev: Device) -> None:
        """Unload `dev`, if it's loaded, to load it again as it is now."""
        core = self._core
        if dev in self._failed or dev.name not in core.getLoadedDevices():
            return
        for role, *_ in CORE_ROLES:
            if self._core_role(role) == dev.name:
                self._vacant_roles[role] = dev
        # not those of when it was read, which loading would set again
        for prop in dev.properties:
            if not prop.is_pre_init:
                with _carry_on(f"read {prop.name!r} of {dev.name!r}"):
                    prop.value = core.getProperty(dev.name, prop.name)
        dev.unload(core)

    def _reload_device(self, dev: Device, label: str = "") -> list[str]:
        """Load `dev` as `_load_device` does, with its peripherals if it's a hub.

        They would otherwise keep using the hub they were initialized with. Returns
        what failed: without the hub, they are not loaded.
        """
        retry = dev in self._failed
        peripherals = [
            d
            for d in self._model.devices
            if d.parent_label == dev.name and (retry or d not in self._failed)
        ]
        for d in peripherals:  # they may need the hub to shut down
            with _carry_on(f"unload {d.name!r}"):
                self._unload_device(d)

        loaded = self._load_device(dev, label)
        errors = [] if loaded else [f"{dev.name!r}: {self._failed[dev]}"]
        for d in peripherals:
            d.parent_label = dev.name
            if not loaded:
                # MMCore would initialize it, with no hub
                self._failed[d] = f"Its hub, {dev.name!r}, failed to initialize."
            elif not self._load_device(d):
                errors.append(f"{d.name!r}: {self._failed[d]}")
        return errors

    def _pop_vacant_roles(self, dev: Device) -> list[str]:
        roles = [role for role, d in self._vacant_roles.items() if d is dev]
        for role in roles:
            del self._vacant_roles[role]
        return roles

    def _retry_device(self, dev: Device) -> None:
        """Load a device that failed to."""
        errors = self._reload_device(dev)
        self._refresh_devices()
        self._sync_roles()
        if self._dirty:
            self._update_dirty()
        else:
            self._mark_clean()  # loading what is in the file is no edit
        self._show_installed(dev)
        if errors:
            self._warn("Failed to initialize:\n\n" + "\n\n".join(errors))
        else:
            self.statusMessage.emit(f"Initialized {dev.name}")

    def _update_presets(self) -> None:
        """Make the presets follow the devices that were renamed or removed."""
        labels = self._taken_labels()

        def relabel(label: str) -> str | None:
            # unless the old label was given to another device
            new = label if label in labels else self._renamed.get(label)
            return new if new in labels else None

        with _carry_on("update the presets"):
            relabel_presets(self._core, relabel)

    def _set_delay(self, dev: Device, delay_ms: float) -> None:
        dev.delay_ms = delay_ms
        with _carry_on(f"set the delay of {dev.name!r}"):
            self._core.setDeviceDelayMs(dev.name, delay_ms)

    def _on_property_changed(self, prop: Property, value: str) -> None:
        prop.value = value
        dev = self._device(prop.device_name)
        if self._pending is not None or dev in self._failed:
            self._update_dirty()
            return  # applied when the device is initialized

        if prop.is_pre_init and dev is not None:
            # Pre-init values only take effect on a fresh initialization, which
            # also replaces the model's properties: `prop` may be an old one.
            dev.set_property(prop.name, value)
            errors = self._reload_device(dev)
            self._update_dirty()
            if errors:
                self._warn(f"Failed to set {prop.name!r}:\n\n" + "\n\n".join(errors))
                self._refresh_installed()
                self._sync_roles()
            return
        refused = False
        try:
            self._core.setProperty(prop.device_name, prop.name, value)
        except Exception as e:
            refused = True
            self._warn(f"Failed to set {prop.name!r}:\n\n{e}")
        with _carry_on(f"read {prop.name!r}"):
            prop.value = self._core.getProperty(prop.device_name, prop.name)
        # what is shown may be a device that uses this one, e.g. its port
        if refused and (shown := self._installed.selected_device()) is not None:
            self._show_installed(shown)

    def _rename_device(self, dev: Device, new_name: str) -> None:
        """Relabel an installed device.

        MMCore identifies devices by label, so the device is unloaded and loaded
        again under the new one, then references to the old one are repaired.
        """
        old_name = dev.name
        if error := self._label_error(new_name):
            self._warn(error)
            self._show_installed(dev)
            return

        errors: list[str] = []
        if dev in self._failed:
            _relabel(dev, new_name)
        else:
            errors += self._reload_device(dev, new_name)

        # peripherals point at their hub, and port users at their serial device
        for other in self._model.devices:
            if other.parent_label == old_name:
                other.parent_label = new_name
                with _carry_on(f"set the parent of {other.name!r}"):
                    self._core.setParentLabel(other.name, new_name)
            if other.port == old_name:
                other.port = new_name
                # it keeps the label of its port from when it was initialized
                if other not in self._failed:
                    errors += self._reload_device(other)

        for label, new in self._renamed.items():
            if new == old_name:
                self._renamed[label] = new_name
        self._renamed[old_name] = new_name
        for role, label in self._default_roles.items():
            if label == old_name:
                self._default_roles[role] = new_name
        self._update_presets()
        self._refresh_installed()
        self._sync_roles()
        self._update_dirty()
        self._show_installed(dev)
        if errors:
            self._warn(f"Failed to rename {old_name!r}:\n\n" + "\n\n".join(errors))
        else:
            self.statusMessage.emit(f"Renamed {old_name} to {new_name}")

    def _on_delay_changed(self, dev: Device, delay_ms: float) -> None:
        self._set_delay(dev, delay_ms)
        self._update_dirty()

    def _on_state_label_changed(self, dev: Device, state: int, label: str) -> None:
        """Rename one position of a state device (filter wheel, turret, ...)."""
        label = label.strip()
        if not label or dev.labels[state] == label:
            self._show_installed(dev)  # what was typed, which is not set
            return
        try:
            self._core.defineStateLabel(dev.name, state, label)
        except Exception as e:
            self._warn(f"Failed to set label for state {state}:\n\n{e}")
            self._show_installed(dev)
            return
        dev.set_label(state, label)
        self._update_dirty()
        self.statusMessage.emit(f"Renamed state {state} of {dev.name} to {label!r}")

    def _on_focus_direction_changed(
        self, dev: Device, direction: FocusDirection
    ) -> None:
        """Set which way positive motion of a focus stage moves the objective."""
        try:
            self._core.setFocusDirection(dev.name, direction)
        except Exception as e:
            self._warn(f"Failed to set the focus direction of {dev.name!r}:\n\n{e}")
            self._show_installed(dev)
            return
        dev.focus_direction = direction
        self._update_dirty()
        self.statusMessage.emit(
            f"Set the focus direction of {dev.name} to {direction.name}"
        )

    # ------------------------- Default devices -------------------------

    def _core_role(self, role: str) -> str:
        with suppress(Exception):
            return str(self._core.getProperty(Keyword.CoreDevice, role))
        return ""

    def _read_default_roles(self) -> None:
        self._default_roles = {
            role: self._core_role(role) for role in CoreRolesPane.ROLES
        }
        for role, dev in self._vacant_roles.items():
            self._default_roles[role] = dev.name

    def _role_candidates(self) -> dict[str, list[str]]:
        """The installed devices that can fill each Core role."""
        return {
            role: [
                d.name
                for d in self._model.devices
                if d.device_type is dev_type and d not in self._failed
            ]
            for role, _, dev_type in CORE_ROLES
        }

    def _refresh_roles(self) -> None:
        self._roles.set_roles(self._role_candidates(), self._default_roles)

    def _sync_roles(self) -> None:
        """Fill each role that is empty or names a device that is gone.

        MMCore only assigns default roles while loading a whole configuration
        (the last loaded device of each type), never as devices are added one at
        a time, so without this a new configuration has no camera at all. The
        same "last of its type" rule is what reloading the saved file would do.
        """
        for role, labels in self._role_candidates().items():
            if role in self._vacant_roles:
                continue  # until its device is fixed, or another one chosen
            if labels and self._core_role(role) not in labels:
                with _carry_on(f"set the Core {role} device"):
                    self._core.setProperty(Keyword.CoreDevice, role, labels[-1])
        installed = {d.name for d in self._model.devices}
        for role, *_ in CORE_ROLES:
            if self._default_roles[role] not in installed:
                self._default_roles[role] = self._core_role(role)
        self._refresh_roles()

    def _on_role_changed(self, role: str, label: str) -> None:
        try:
            self._core.setProperty(Keyword.CoreDevice, role, label)
        except Exception as e:
            self._warn(f"Failed to set {role}:\n\n{e}")
            self._refresh_roles()
            return
        self._vacant_roles.pop(role, None)
        self._default_roles[role] = label
        self._update_dirty()
        if role == self._roles.AUTO_SHUTTER:
            state = "Enabled" if label == "1" else "Disabled"
            self.statusMessage.emit(f"{state} Auto Shutter")
        else:
            self.statusMessage.emit(f"Set the default {role} device to {label}")

    # ------------------------- Messages -------------------------

    def _warn(self, message: str) -> None:
        QMessageBox.warning(self, "Hardware Setup", message)

    def _confirm_discard(self, question: str) -> bool:
        """Ask before throwing away unsaved edits."""
        self.commitEdits()
        if not self._dirty:
            return True
        reply = QMessageBox.question(
            self,
            "Unsaved changes",
            f"The configuration has unsaved changes.\n\n{question}",
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
        )
        return bool(reply == QMessageBox.StandardButton.Discard)

    def _confirm_close(self) -> bool:
        """Ask whether to save unsaved edits, returning False not to close."""
        self.commitEdits()
        if not self._dirty:
            return True
        buttons = QMessageBox.StandardButton
        reply = QMessageBox.question(
            self,
            "Unsaved changes",
            "The configuration has unsaved changes.\n\nSave them before closing?",
            buttons.Save | buttons.Discard | buttons.Cancel,
            buttons.Save,
        )
        if reply == buttons.Save:
            return self.saveConfig()
        return bool(reply == buttons.Discard)
