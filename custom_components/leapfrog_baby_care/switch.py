"""Parking and automatic night light brightness."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, override

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LeapFrogConfigEntry, LeapFrogCoordinator
from .entity import LeapFrogEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class LeapFrogSwitchDescription(SwitchEntityDescription):
    """Describe a switch."""

    state_key: str
    command: str
    argument: str


SWITCHES = (
    LeapFrogSwitchDescription(key="parking", state_key="parked", command="park", argument="parked"),
    LeapFrogSwitchDescription(
        key="night_light_auto_brightness",
        entity_category=EntityCategory.CONFIG,
        state_key="light_auto_brightness",
        command="light_auto_brightness",
        argument="on",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: LeapFrogConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up the switches."""
    coordinator = entry.runtime_data
    async_add_entities(
        LeapFrogSwitch(coordinator, camera_id, description)
        for camera_id in coordinator.data
        for description in SWITCHES
    )


class LeapFrogSwitch(LeapFrogEntity, SwitchEntity):
    """A camera setting that is on or off."""

    entity_description: LeapFrogSwitchDescription

    def __init__(
        self, coordinator: LeapFrogCoordinator, camera_id: str, description: LeapFrogSwitchDescription
    ) -> None:
        """Initialise the switch."""
        super().__init__(coordinator, camera_id, description.key)
        self.entity_description = description

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the setting is on."""
        return self._state.get(self.entity_description.state_key)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the setting on."""
        await self._command(self.entity_description.command, **{self.entity_description.argument: True})

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the setting off."""
        await self._command(self.entity_description.command, **{self.entity_description.argument: False})
