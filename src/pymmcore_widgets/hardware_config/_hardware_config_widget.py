"""Widget to edit the hardware loaded in the core."""

from __future__ import annotations

import logging
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

from pymmcore_plus import CMMCorePlus, DeviceType, FocusDirection, Keyword
from pymmcore_plus.model import Device, Microscope
from qtpy.QtCore import QEvent, Qt, Signal
from qtpy.QtWidgets import (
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
    AvailableDevicesPane,
    CoreRolesPane,
    InstalledDevicesPane,
    set_button_icon,
    unique_label,
)
from ._peripherals import PeripheralsDialog
from ._setup_pane import DeviceSetupPane

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from pymmcore_plus.model import AvailableDevice, Property
    from qtpy.QtGui import QCloseEvent, QResizeEvent, QShowEvent

CFG_FILTER = "Micro-Manager config (*.cfg);;All files (*)"

logger = logging.getLogger(__name__)


@contextmanager
def _carry_on(action: str) -> Iterator[None]:
    """Log, rather than raise, a failure of a best-effort hardware step."""
    try:
        yield
    except Exception as e:
        logger.warning("Failed to %s: %s", action, e)


class HardwareConfigWidget(QWidget):
    """Edit the hardware loaded in the core, and save it as a configuration file.

    It lists the devices of all the installed adapters, the ones loaded in the core
    with the settings they need, and the default device for each Core role.

    Adding, removing or renaming a device, and changing a property or a role, acts on
    the running core right away. Only saving the file is deferred: nothing restores
    the previous system. Closing the widget asks whether to save unsaved edits; if it
    is in another window, that window has to check `isDirty` when it is closed.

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
        none left.
    statusMessage : Signal(str)
        Emitted with a short message after an edit, e.g. for a status bar.

    Notes
    -----
    An application can subclass this widget and override `_confirm_load`,
    `_load_into_core`, `_confirm_save`, `_write_config`, `_list_available`,
    `_initialize_device` and `_create_available_pane`. The last one and
    `_list_available` are called while the widget is being created. Widgets added to
    `_available_layout` show below the available devices.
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
        self._model = Microscope()
        # device loaded into core but not yet initialized/committed to the model
        self._pending: Device | None = None
        # serial device backing the "Port" of the pending one
        self._pending_port: Device | None = None
        self._selected_available: AvailableDevice | None = None
        # not Microscope.is_dirty(), which is True even right after mark_clean()
        self._dirty = False
        # whether a configuration is being loaded or reset by this widget, which
        # then ignores the event that is emitted for it
        self._loading = False
        self._split_seeded = False

        self._available = self._create_available_pane()
        self._installed = InstalledDevicesPane()
        self._roles = CoreRolesPane()
        self._setup = DeviceSetupPane()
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
            button.clicked.connect(slot)
            buttons_layout.addWidget(button)
            self._button_icons[button] = icon
        buttons_layout.addStretch()
        unsaved_icon = QLabel()
        warning = QIconifyIcon("mdi:alert-circle-outline", color="orange")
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
        self._installed.removeRequested.connect(self._on_remove_requested)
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

        events = self._core.events
        events.systemConfigurationLoaded.connect(self._on_system_config_loaded)
        events.propertyChanged.connect(self._on_core_property_changed)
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

        Unsaved edits are discarded without asking. Returns False if the load was
        refused, and raises an exception if it failed.
        """
        if not self._confirm_load(path):
            return False
        self._cancel_add()
        self._loading = True
        try:
            with busy(self._overlay, f"Loading {Path(path).name}…"):
                self._load_into_core(path)
                self._read_core(path)
        finally:
            self._loading = False
        return True

    def promptSavePath(self) -> str:
        """Ask where to save, returning "" if the dialog was dismissed."""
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
        if (target := self._confirm_save(path)) is None:
            return False
        # edited on the core, here (the Core device) or elsewhere
        with _carry_on("read config groups from the core"):
            self._model.update_config_groups_from_core(self._core)
        with _carry_on("read pixel sizes from the core"):
            self._model.update_pixel_sizes_from_core(self._core)
        with _carry_on("read the Core device"):
            self._model.core_device.update_from_core(self._core)
        try:
            self._write_config(target)
        except Exception as e:
            self._warn(f"Failed to save {target}:\n\n{e}")
            return False
        self._model.config_file = target
        self._set_dirty(False)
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
        core = self._core
        self._cancel_add()
        self._loading = True
        try:
            with busy(self._overlay, message):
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
                self._model = Microscope()
                if before_scan is not None:
                    before_scan()
                self._refresh_all()
            self._set_dirty(False)
            core.events.systemConfigurationLoaded.emit()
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
        dev.initialize(self._core, reload=reload, apply_pre_init=True)

    def _create_available_pane(self) -> AvailableDevicesPane:
        """Return the pane listing the devices that can be added."""
        return AvailableDevicesPane()

    # ------------------------- Qt events -------------------------

    def closeEvent(self, a0: QCloseEvent | None) -> None:
        if a0 is not None and not self._confirm_close():
            a0.ignore()
            return
        super().closeEvent(a0)

    def resizeEvent(self, a0: QResizeEvent | None) -> None:
        super().resizeEvent(a0)
        self._overlay.setGeometry(self.rect())

    def showEvent(self, a0: QShowEvent | None) -> None:
        super().showEvent(a0)
        if not self._split_seeded:
            # not in __init__: at the default width, the minimum width of the
            # available devices would skew the sizes for good
            self._split_seeded = True
            width = self._splitter.width()
            total = sum(self._SPLIT)
            self._splitter.setSizes([width * part // total for part in self._SPLIT])
            self._details.setSizes([self._details.height() // 2] * 2)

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
        events = self._core.events
        events.systemConfigurationLoaded.disconnect(self._on_system_config_loaded)
        events.propertyChanged.disconnect(self._on_core_property_changed)

    def _on_system_config_loaded(self) -> None:
        if not self._loading:
            self._reload("Loading configuration…")

    def _on_core_property_changed(self, device: str, prop: str, _value: str) -> None:
        if device == Keyword.CoreDevice and prop in self._roles.ROLES:
            self._refresh_roles()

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
        self._model = model
        self._refresh_all()
        self._set_dirty(False)

    def _refresh_all(self) -> None:
        self._refresh_devices()
        self._refresh_roles()
        self._setup.show_empty()

    def _refresh_devices(self) -> None:
        self._refresh_available()
        self._installed.set_devices(self._model.devices)

    def _refresh_available(self) -> None:
        self._available.set_devices(self._list_available())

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
        self._setup.show_installed(dev, port)

    def _taken_labels(self) -> set[str]:
        return {*(d.name for d in self._model.devices), *self._core.getLoadedDevices()}

    def _device(self, label: str) -> Device | None:
        """Return the installed device with this `label`, if any."""
        return next((d for d in self._model.devices if d.name == label), None)

    # ------------------------- Adding -------------------------

    def _begin_add(self, label: str) -> None:
        """Load the selected device so its pre-init properties can be set."""
        if (av := self._selected_available) is None:
            return
        label = label.strip()
        if not label:
            self._warn("Please provide a device label.")
            return
        if label in self._taken_labels():
            self._warn(f"A device labelled {label!r} already exists.")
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
        serial_devices = list(self._model.available_serial_devices)
        self._setup.show_pending(dev, serial_devices, self._pending_port)

    def _on_port_selected(self, name: str, library: str) -> None:
        """Load the chosen serial device so its settings can be configured.

        MMCore only accepts a *loaded* serial device as a "Port" value, so the
        port is loaded up front and initialized before the device that uses it.
        """
        if (dev := self._pending) is None:
            return
        self._unload_pending_port()

        if name and library:
            # another device may already be using it
            if (port := self._device(name)) is None:
                port = Device(
                    name=name,
                    library=library,
                    adapter_name=name,
                    device_type=DeviceType.Serial,
                )
            try:
                if name not in self._core.getLoadedDevices():
                    port.load(self._core)
                port.update_from_core(self._core)
                self._pending_port = port
            except Exception as e:
                self._warn(f"Failed to open port {name!r}:\n\n{e}")

        dev.port = name
        self._show_pending(dev)

    def _unload_pending_port(self) -> None:
        """Drop a provisionally-loaded port device."""
        port, self._pending_port = self._pending_port, None
        if port is not None and self._device(port.name) is None:
            with _carry_on(f"unload {port.name!r}"):
                port.unload(self._core)

    def _add_pending_port(self, port: Device) -> None:
        """Configure the `port` of the pending device and add it, if it's new."""
        for prop in port.properties:
            if not prop.is_read_only:
                prop.apply_to_core(self._core, then_update=False)
        if self._device(port.name) is None:
            self._core.initializeDevice(port.name)
            port.initialized = True
            self._model.devices.append(port)

    def _finish_add(self) -> None:
        """Initialize the pending device and commit it to the model."""
        if (dev := self._pending) is None:
            return
        # before the device that uses it, which could otherwise fail or hang
        if (port := self._pending_port) is not None:
            try:
                self._add_pending_port(port)
            except Exception as e:
                self._warn(f"Failed to initialize port {port.name!r}:\n\n{e}")
                return
            self._pending_port = None

        try:
            # reload first: a previous failed attempt can leave the device
            # half-initialized in the core
            self._initialize_device(dev, reload=True)
        except Exception as e:
            self._warn(f"Failed to initialize {dev.name!r}:\n\n{e}")
            return

        self._model.devices.append(dev)
        self._pending = None
        self._set_dirty(True)
        # before offering the peripherals, which a new hub makes available
        self._refresh_devices()
        self._sync_roles()
        if dev.device_type is DeviceType.Hub:
            self._add_peripherals(dev)
        self._show_installed(dev)

    def _add_peripherals(self, hub: Device) -> None:
        """Offer to add the hub's remaining peripherals."""
        dlg = PeripheralsDialog(hub, self._model, self)
        if not dlg.has_peripherals():
            self._warn(f"There are no available peripheral devices for {hub.name!r}.")
            return
        if not dlg.exec():
            return

        failures: dict[str, str] = {}
        for child in dlg.selected_peripherals():
            try:
                child.load(self._core)
                # sets the parent, before initializing
                child.apply_to_core(self._core)
                self._initialize_device(child)
            except Exception as e:
                failures[child.name] = str(e)
                with _carry_on(f"unload {child.name!r}"):
                    child.unload(self._core)
                continue
            self._model.devices.append(child)
            self._set_dirty(True)

        self._refresh_devices()
        self._sync_roles()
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
        # removing a hub orphans its peripherals, so drop them too
        doomed = [d for d in self._model.devices if d.parent_label == dev.name]
        for victim in (dev, *doomed):
            self._model.devices = [d for d in self._model.devices if d is not victim]
            with _carry_on(f"unload {victim.name!r}"):
                victim.unload(self._core)
        self._set_dirty(True)
        self._refresh_devices()
        self._sync_roles()
        self._setup.show_empty()

    # ------------------------- Editing -------------------------

    @contextmanager
    def _settings_kept(self, dev: Device) -> Iterator[None]:
        """Restore what `dev` loses when it's unloaded and loaded again."""
        roles = [role for role, *_ in CORE_ROLES if self._core_role(role) == dev.name]
        delay = dev.delay_ms
        yield
        # it may have been renamed
        if dev.uses_delay:
            self._set_delay(dev, delay)
        for role in roles:
            with _carry_on(f"set the Core {role} device"):
                self._core.setProperty(Keyword.CoreDevice, role, dev.name)

    def _set_delay(self, dev: Device, delay_ms: float) -> None:
        dev.delay_ms = delay_ms
        with _carry_on(f"set the delay of {dev.name!r}"):
            self._core.setDeviceDelayMs(dev.name, delay_ms)

    def _on_property_changed(self, prop: Property, value: str) -> None:
        prop.value = value
        self._set_dirty(True)
        if self._pending is not None:
            return  # applied when the pending device is initialized

        try:
            if prop.is_pre_init and (dev := self._device(prop.device_name)):
                # Pre-init values only take effect on a fresh initialization, which
                # also replaces the model's properties: `prop` may be an old one.
                dev.set_property(prop.name, value)
                with self._settings_kept(dev):
                    self._initialize_device(dev, reload=True)
            else:
                prop.apply_to_core(self._core)
        except Exception as e:
            self._warn(f"Failed to set {prop.name!r}:\n\n{e}")

    def _rename_device(self, dev: Device, new_name: str) -> None:
        """Relabel an installed device.

        MMCore identifies devices by label, so the device is unloaded and loaded
        again under the new one, then references to the old one are repaired.
        """
        old_name = dev.name
        if new_name in self._taken_labels():
            self._warn(f"A device labelled {new_name!r} already exists.")
            self._show_installed(dev)
            return

        try:
            with self._settings_kept(dev):
                with _carry_on(f"unload {dev.name!r}"):
                    dev.unload(self._core)
                dev.name = new_name
                for prop in dev.properties:
                    prop.device_name = new_name
                dev.load(self._core)
                if dev.parent_label:
                    self._core.setParentLabel(dev.name, dev.parent_label)
                self._initialize_device(dev)
        except Exception as e:
            self._warn(f"Failed to rename {old_name!r}:\n\n{e}")
            self._reload("Reloading after failed rename…")
            return

        # peripherals point at their hub, and port users at their serial device
        for other in self._model.devices:
            if other.parent_label == old_name:
                other.parent_label = new_name
                with _carry_on(f"set the parent of {other.name!r}"):
                    self._core.setParentLabel(other.name, new_name)
            if other.port == old_name:
                other.port = new_name

        self._set_dirty(True)
        self._installed.set_devices(self._model.devices)
        self._sync_roles()
        self._show_installed(dev)
        self.statusMessage.emit(f"Renamed {old_name} to {new_name}")

    def _on_delay_changed(self, dev: Device, delay_ms: float) -> None:
        self._set_delay(dev, delay_ms)
        self._set_dirty(True)

    def _on_state_label_changed(self, dev: Device, state: int, label: str) -> None:
        """Rename one position of a state device (filter wheel, turret, ...)."""
        label = label.strip()
        if not label or dev.labels[state] == label:
            return
        try:
            self._core.defineStateLabel(dev.name, state, label)
        except Exception as e:
            self._warn(f"Failed to set label for state {state}:\n\n{e}")
            self._show_installed(dev)
            return
        dev.set_label(state, label)
        self._set_dirty(True)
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
        self._set_dirty(True)
        self.statusMessage.emit(
            f"Set the focus direction of {dev.name} to {direction.name}"
        )

    # ------------------------- Default devices -------------------------

    def _core_role(self, role: str) -> str:
        with suppress(Exception):
            return str(self._core.getProperty(Keyword.CoreDevice, role))
        return ""

    def _role_candidates(self) -> dict[str, list[str]]:
        """The installed devices that can fill each Core role."""
        return {
            role: [d.name for d in self._model.devices if d.device_type is dev_type]
            for role, _, dev_type in CORE_ROLES
        }

    def _refresh_roles(self) -> None:
        current = {role: self._core_role(role) for role in self._roles.ROLES}
        self._roles.set_roles(self._role_candidates(), current)

    def _sync_roles(self) -> None:
        """Fill each role that is empty or names a device that is gone.

        MMCore only assigns default roles while loading a whole configuration
        (the last loaded device of each type), never as devices are added one at
        a time, so without this a new configuration has no camera at all. The
        same "last of its type" rule is what reloading the saved file would do.
        """
        for role, labels in self._role_candidates().items():
            if labels and self._core_role(role) not in labels:
                with _carry_on(f"set the Core {role} device"):
                    self._core.setProperty(Keyword.CoreDevice, role, labels[-1])
        self._refresh_roles()

    def _on_role_changed(self, role: str, label: str) -> None:
        try:
            self._core.setProperty(Keyword.CoreDevice, role, label)
        except Exception as e:
            self._warn(f"Failed to set {role}:\n\n{e}")
            self._refresh_roles()
            return
        self._set_dirty(True)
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
