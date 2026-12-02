"""Widget to edit the hardware loaded in the core."""

from __future__ import annotations

import logging
from contextlib import contextmanager, suppress
from typing import TYPE_CHECKING

from pymmcore_plus import CMMCorePlus, DeviceType, Keyword
from pymmcore_plus.model import Device, Microscope
from qtpy.QtCore import Qt
from qtpy.QtWidgets import (
    QMessageBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from pymmcore_widgets._busy import BusyOverlay, busy

from ._panes import (
    CORE_ROLES,
    AvailableDevicesPane,
    InstalledDevicesPane,
    unique_label,
)
from ._peripherals import PeripheralsDialog
from ._setup_pane import DeviceSetupPane

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pymmcore_plus.model import AvailableDevice, Property
    from qtpy.QtGui import QResizeEvent, QShowEvent

logger = logging.getLogger(__name__)


@contextmanager
def _carry_on(action: str) -> Iterator[None]:
    """Log, rather than raise, a failure of a best-effort hardware step."""
    try:
        yield
    except Exception as e:
        logger.warning("Failed to %s: %s", action, e)


class HardwareConfigWidget(QWidget):
    """Edit the hardware loaded in the core.

    Adding or removing a device, and changing a property, acts on the running core
    right away: nothing restores the previous system.
    """

    # relative widths of the panes
    _SPLIT = (2, 3)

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
        self._split_seeded = False

        self._available = self._create_available_pane()
        self._installed = InstalledDevicesPane()
        self._setup = DeviceSetupPane()
        self._overlay = BusyOverlay(self)

        available = QWidget()
        self._available_layout = QVBoxLayout(available)
        self._available_layout.setContentsMargins(0, 0, 0, 0)
        self._available_layout.addWidget(self._available, 1)

        details = QSplitter(Qt.Orientation.Vertical)
        details.addWidget(self._installed)
        details.addWidget(self._setup)
        details.setSizes([500, 500])

        # available devices | installed devices over settings | default devices
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.addWidget(available)
        self._splitter.addWidget(details)
        for i, stretch in enumerate(self._SPLIT):
            self._splitter.setStretchFactor(i, stretch)

        layout = QVBoxLayout(self)
        layout.addWidget(self._splitter, 1)

        self._available.deviceSelected.connect(self._on_available_selected)
        self._installed.deviceSelected.connect(self._on_installed_selected)
        self._installed.removeRequested.connect(self._on_remove_requested)
        self._setup.addRequested.connect(self._begin_add)
        self._setup.addConfirmed.connect(self._finish_add)
        self._setup.addCancelled.connect(self._cancel_add)
        self._setup.peripheralsRequested.connect(self._add_peripherals)
        self._setup.propertyChanged.connect(self._on_property_changed)
        self._setup.portSelected.connect(self._on_port_selected)

        events = self._core.events
        events.systemConfigurationLoaded.connect(self._on_system_config_loaded)
        self.destroyed.connect(self._disconnect)

        self.reloadModel()

    # ------------------------- Public API -------------------------

    @property
    def model(self) -> Microscope:
        """The configuration being edited."""
        return self._model

    def reloadModel(self) -> None:
        """Rebuild the configuration from the current state of the core."""
        self._reload("Scanning device adapters…")

    # --------------------- Hooks for subclasses ---------------------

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

    # ------------------------- Core events -------------------------

    def _disconnect(self) -> None:
        events = self._core.events
        events.systemConfigurationLoaded.disconnect(self._on_system_config_loaded)

    def _on_system_config_loaded(self) -> None:
        self._reload("Loading configuration…")

    # ------------------------- Refreshing -------------------------

    def _reload(self, message: str) -> None:
        with busy(self._overlay, message):
            self._cancel_add()
            # the model doesn't keep the file the core was loaded from
            self._read_core(self._core.systemConfigurationFile() or "")

    def _read_core(self, config_file: str) -> None:
        """Rebuild the model, loaded from `config_file`, from the core."""
        model = Microscope(config_file=config_file)
        # the available devices are listed below
        model.update_from_core(self._core, exclude=("available_devices",))
        self._model = model
        self._refresh_all()

    def _refresh_all(self) -> None:
        self._refresh_devices()
        self._setup.show_empty()

    def _refresh_devices(self) -> None:
        self._refresh_available()
        self._installed.set_devices(self._model.devices)

    def _refresh_available(self) -> None:
        self._available.set_devices(self._list_available())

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

    # ------------------------- Messages -------------------------

    def _warn(self, message: str) -> None:
        QMessageBox.warning(self, "Hardware Setup", message)
