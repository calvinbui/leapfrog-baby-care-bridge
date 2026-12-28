"""Base entity for LeapFrog Baby Care."""

from __future__ import annotations

from typing import Any, override

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import LeapFrogCoordinator


class LeapFrogEntity(CoordinatorEntity[LeapFrogCoordinator]):
    """An entity on one camera."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: LeapFrogCoordinator, camera_id: str, key: str) -> None:
        """Initialise the entity."""
        super().__init__(coordinator)
        self._camera_id = camera_id
        self._attr_translation_key = key
        device_id = f"{coordinator.config_entry.entry_id}_{camera_id}"
        self._attr_unique_id = f"{device_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            manufacturer="LeapFrog",
            translation_key="camera",
            translation_placeholders={"number": camera_id},
        )

    @property
    @override
    def available(self) -> bool:
        """Return whether the bridge and camera are connected."""
        return super().available and self.coordinator.data[self._camera_id].online

    @property
    def _state(self) -> dict[str, Any]:
        return self.coordinator.data[self._camera_id].state

    async def _command(self, command: str, **arguments: Any) -> None:
        await self.coordinator.async_command(self._camera_id, command, **arguments)
