"""Whether the parent viewer is connected."""

from __future__ import annotations

from typing import override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LeapFrogConfigEntry, LeapFrogCoordinator
from .entity import LeapFrogEntity

PARALLEL_UPDATES = 0

BINARY_SENSORS = (
    BinarySensorEntityDescription(
        key="parent_viewer",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: LeapFrogConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up the binary sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        LeapFrogBinarySensor(coordinator, camera_id, description)
        for camera_id in coordinator.data
        for description in BINARY_SENSORS
    )


class LeapFrogBinarySensor(LeapFrogEntity, BinarySensorEntity):
    """A yes or no reading from the camera."""

    def __init__(
        self, coordinator: LeapFrogCoordinator, camera_id: str, description: BinarySensorEntityDescription
    ) -> None:
        """Initialise the binary sensor."""
        super().__init__(coordinator, camera_id, description.key)
        self.entity_description = description

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the latest reading."""
        return self._state.get(self.entity_description.key)
