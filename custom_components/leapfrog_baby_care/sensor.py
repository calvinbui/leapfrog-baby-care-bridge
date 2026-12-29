"""Room temperature and humidity."""

from __future__ import annotations

from typing import override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LeapFrogConfigEntry, LeapFrogCoordinator
from .entity import LeapFrogEntity

PARALLEL_UPDATES = 0

SENSORS = (
    SensorEntityDescription(
        key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
    ),
    SensorEntityDescription(
        key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: LeapFrogConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        LeapFrogSensor(coordinator, camera_id, description)
        for camera_id in coordinator.data
        for description in SENSORS
    )


class LeapFrogSensor(LeapFrogEntity, SensorEntity):
    """A reading from the camera."""

    def __init__(
        self, coordinator: LeapFrogCoordinator, camera_id: str, description: SensorEntityDescription
    ) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, camera_id, description.key)
        self.entity_description = description

    @property
    @override
    def native_value(self) -> float | None:
        """Return the latest reading."""
        return self._state.get(self.entity_description.key)
