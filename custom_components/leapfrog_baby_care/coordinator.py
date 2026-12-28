"""Coordinator for LeapFrog Baby Care."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, override

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import BridgeAuthError, BridgeClient, BridgeError, Camera
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
RECONNECT_DELAY = 10

type LeapFrogConfigEntry = ConfigEntry[LeapFrogCoordinator]


class LeapFrogCoordinator(DataUpdateCoordinator[dict[str, Camera]]):
    """Hold the state the bridge pushes."""

    config_entry: LeapFrogConfigEntry

    def __init__(self, hass: HomeAssistant, entry: LeapFrogConfigEntry, client: BridgeClient) -> None:
        """Initialise the coordinator."""
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN)
        self._client = client

    @override
    async def _async_update_data(self) -> dict[str, Camera]:
        try:
            return await self._client.cameras()
        except BridgeAuthError as err:
            raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="invalid_auth") from err
        except BridgeError as err:
            raise UpdateFailed(str(err)) from err

    async def async_listen(self) -> None:
        """Follow the bridge until the entry unloads."""
        while True:
            try:
                async for camera in self._client.listen():
                    self._set_camera(camera)
                self.async_set_update_error(BridgeError("connection closed"))
            except BridgeAuthError:
                self.config_entry.async_start_reauth(self.hass)
                self.async_set_update_error(BridgeError("invalid token"))
                return
            except BridgeError as err:
                self.async_set_update_error(err)
            await asyncio.sleep(RECONNECT_DELAY)

    async def async_command(self, camera_id: str, command: str, **arguments: Any) -> None:
        """Run a camera command."""
        try:
            camera = await self._client.command(camera_id, command, **arguments)
        except BridgeError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        self._set_camera(camera)

    def _set_camera(self, camera: Camera) -> None:
        self.async_set_updated_data({**self.data, camera.id: camera})
