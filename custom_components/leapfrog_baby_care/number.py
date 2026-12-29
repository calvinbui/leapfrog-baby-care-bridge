"""Temperature detection limits."""

from __future__ import annotations

from typing import override

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberEntityDescription
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LeapFrogConfigEntry, LeapFrogCoordinator
from .entity import LeapFrogEntity

PARALLEL_UPDATES = 0

# Each key is both the bridge's state key and, without the prefix, the command's argument.
NUMBERS = tuple(
    NumberEntityDescription(
        key=key,
        device_class=NumberDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        native_min_value=10,
        native_max_value=40,
        native_step=1,
    )
    for key in ("temperature_maximum", "temperature_minimum")
)


async def async_setup_entry(
    hass: HomeAssistant, entry: LeapFrogConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up the numbers."""
    coordinator = entry.runtime_data
    async_add_entities(
        LeapFrogNumber(coordinator, camera_id, description)
        for camera_id in coordinator.data
        for description in NUMBERS
    )


class LeapFrogNumber(LeapFrogEntity, NumberEntity):
    """A temperature limit."""

    def __init__(
        self, coordinator: LeapFrogCoordinator, camera_id: str, description: NumberEntityDescription
    ) -> None:
        """Initialise the number."""
        super().__init__(coordinator, camera_id, description.key)
        self.entity_description = description

    @property
    @override
    def native_value(self) -> int | None:
        """Return the limit."""
        return self._state.get(self.entity_description.key)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Change the limit."""
        argument = self.entity_description.key.removeprefix("temperature_")
        await self._command("temperature_alert", **{argument: round(value)})
