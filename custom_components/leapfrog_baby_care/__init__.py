"""The LeapFrog Baby Care integration."""

from __future__ import annotations

import probatio
from homeassistant.components.camera import DOMAIN as CAMERA_DOMAIN
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import async_register_platform_entity_service
from homeassistant.helpers.typing import ConfigType

from .api import BridgeClient
from .const import DOMAIN, PLATFORMS
from .coordinator import LeapFrogConfigEntry, LeapFrogCoordinator

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the PTZ action."""
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        "ptz",
        entity_domain=CAMERA_DOMAIN,
        schema={
            probatio.Required("direction"): probatio.In(["left", "right", "up", "down", "stop"]),
            probatio.Optional("hold", default=False): cv.boolean,
        },
        func="async_ptz",
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: LeapFrogConfigEntry) -> bool:
    """Set up a bridge."""
    client = BridgeClient(
        async_get_clientsession(hass),
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data[CONF_TOKEN],
    )
    coordinator = entry.runtime_data = LeapFrogCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_create_background_task(hass, coordinator.async_listen(), "leapfrog_baby_care_listen")
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LeapFrogConfigEntry) -> bool:
    """Unload a bridge."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
