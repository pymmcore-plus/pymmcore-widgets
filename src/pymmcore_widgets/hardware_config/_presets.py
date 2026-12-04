"""Update of the presets that refer to devices that were renamed or removed."""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from pymmcore_plus import Keyword
from pymmcore_plus.model import ConfigGroup, PixelSizeGroup

from pymmcore_widgets._util import block_core

from ._panes import CORE_ROLES

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from pymmcore_plus import CMMCorePlus
    from pymmcore_plus.model import Setting

ROLES = frozenset(role for role, *_ in CORE_ROLES)


# of a pixel size, with the MMCore functions that the model doesn't call
_PIXEL_SIZE_FIELDS = {
    "angle_dxdz": "PixelSizedxdz",
    "angle_dydz": "PixelSizedydz",
    "optimalz_um": "PixelSizeOptimalZUm",
}


def read_pixel_sizes(core: CMMCorePlus) -> PixelSizeGroup:
    """Return the pixel sizes of the core."""
    group = PixelSizeGroup.create_from_core(core)
    for preset in group.presets.values():
        for field, name in _PIXEL_SIZE_FIELDS.items():
            if getter := getattr(core, f"get{name}", None):  # not in old versions
                setattr(preset, field, getter(preset.name))
    return group


# the lines of a configuration file with them, which the model doesn't read
_PIXEL_SIZE_COMMANDS = {
    "PixelSizeAngle_dxdz": "angle_dxdz",
    "PixelSizeAngle_dydz": "angle_dydz",
    "PixelSizeOptimalZ_Um": "optimalz_um",
}
# of the model, for each of them
PIXEL_SIZE_WARNING = f"Command '({'|'.join(_PIXEL_SIZE_COMMANDS)})' not implemented"


def read_pixel_size_lines(path: str, group: PixelSizeGroup) -> None:
    """Set what the model doesn't read of the pixel sizes in the file `path`."""
    for line in Path(path).read_text().splitlines():
        command, *args = line.strip().split(",")
        if (field := _PIXEL_SIZE_COMMANDS.get(command)) and len(args) == 2:
            if (preset := group.presets.get(args[0])) is not None:
                with suppress(ValueError):
                    setattr(preset, field, float(args[1]))


def define_pixel_sizes(core: CMMCorePlus, group: PixelSizeGroup) -> None:
    """Define the pixel sizes of `group` in the core."""
    group.apply_to_core(core, then_update=False)
    for preset in group.presets.values():
        for field, name in _PIXEL_SIZE_FIELDS.items():
            if setter := getattr(core, f"set{name}", None):
                setter(preset.name, getattr(preset, field))


def preset_settings(
    core: CMMCorePlus,
) -> dict[tuple[str | None, str], set[tuple[str, str, str]]]:
    """Return the settings of each preset, by group (None for pixel sizes) and name.

    They are not in order, which MMCore changes when a state label is redefined.
    """
    settings: dict[tuple[str | None, str], set[tuple[str, str, str]]] = {
        (group, preset): set(core.getConfigData(group, preset))
        for group in core.getAvailableConfigGroups()
        for preset in core.getAvailableConfigs(group)
    }
    for preset in core.getAvailablePixelSizeConfigs():
        settings[None, preset] = set(core.getPixelSizeConfigData(preset))
    return settings


def relabel_presets(core: CMMCorePlus, relabel: Callable[[str], str | None]) -> None:
    """Replace the device labels in the core's config groups and pixel sizes.

    `relabel` returns the label that replaces the one it's given, or None to drop
    its settings. A preset or a group left without settings is deleted.
    """
    _relabel_groups(core, relabel)
    _relabel_pixel_sizes(core, relabel)


def _relabel_groups(core: CMMCorePlus, relabel: Callable[[str], str | None]) -> None:
    current = {
        name: {preset.name: preset.settings for preset in group.presets.values()}
        for name, group in ConfigGroup.all_config_groups(core).items()
    }
    edited = {
        group: {name: _relabelled(s, relabel) for name, s in presets.items()}
        for group, presets in current.items()
    }
    deleted = {
        group
        for group, presets in current.items()
        if any(presets.values()) and not any(edited[group].values())
    }
    for presets in edited.values():
        for name, settings in presets.items():
            # MMCore refuses a channel group that doesn't exist
            presets[name] = [
                s
                for s in settings
                if s[:2] != (Keyword.CoreDevice, Keyword.CoreChannelGroup)
                or s.property_value not in deleted
            ]

    events = core.events
    emptied: list[tuple[str, str]] = []
    redefined: dict[str, tuple[str, Setting]] = {}
    # only tell about the result: other widgets react to each change
    with block_core(events):
        for group, presets in current.items():
            if group in deleted:
                core.deleteConfigGroup(group)
                continue
            for name, before in presets.items():
                if (settings := edited[group][name]) == before:
                    continue
                core.deleteConfig(group, name)
                for setting in settings:
                    core.defineConfig(group, name, *setting)
                if settings:
                    redefined[group] = (name, settings[-1])
                else:
                    emptied.append((group, name))

    for group in deleted:
        events.configGroupDeleted.emit(group)
    for group, name in emptied:
        events.configDeleted.emit(group, name)
    for group, (name, setting) in redefined.items():
        events.configDefined.emit(group, name, *setting)


def _relabel_pixel_sizes(
    core: CMMCorePlus, relabel: Callable[[str], str | None]
) -> None:
    changed = []
    for preset in read_pixel_sizes(core).presets.values():
        if (settings := _relabelled(preset.settings, relabel)) != preset.settings:
            preset.settings = settings
            changed.append(preset)
    if not changed:
        return
    with block_core(core.events):
        for preset in changed:
            core.deletePixelSizeConfig(preset.name)
        kept = {preset.name: preset for preset in changed if preset.settings}
        define_pixel_sizes(core, PixelSizeGroup(presets=kept))
    core.events.pixelSizeChanged.emit(core.getPixelSizeUm())


def _relabelled(
    settings: Iterable[Setting], relabel: Callable[[str], str | None]
) -> list[Setting]:
    """Return `settings` with their labels replaced, without the dropped ones."""
    result: list[Setting] = []
    for s in settings:
        # the value of a Core role is a label too
        is_role = s.device_name == Keyword.CoreDevice and s.property_name in ROLES
        field = "property_value" if is_role else "device_name"
        if not (label := getattr(s, field)):  # a role that nothing fills
            result.append(s)
        elif (new := relabel(label)) is not None:
            result.append(s._replace(**{field: new}))
    return result
