"""Night light."""

from __future__ import annotations

from typing import Any, override

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    EFFECT_OFF,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.color import brightness_to_value, value_to_brightness

from .coordinator import LeapFrogConfigEntry
from .entity import LeapFrogEntity

PARALLEL_UPDATES = 0
BRIGHTNESS_SCALE = (1, 100)
EFFECTS = ["rainbow", "sun", "ocean"]
# Used when the camera names a preset without its colour.
PRESET_COLORS = {
    "red": (255, 0, 0),
    "orange": (255, 128, 0),
    "yellow": (255, 255, 0),
    "green": (0, 255, 0),
    "light_blue": (0, 191, 255),
    "purple": (160, 32, 240),
    "white": (255, 255, 255),
}


async def async_setup_entry(
    hass: HomeAssistant, entry: LeapFrogConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up the lights."""
    coordinator = entry.runtime_data
    async_add_entities(LeapFrogLight(coordinator, camera_id, "night_light") for camera_id in coordinator.data)


class LeapFrogLight(LeapFrogEntity, LightEntity):
    """The camera's night light."""

    _attr_color_mode = ColorMode.RGB
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_supported_features = LightEntityFeature.EFFECT
    _attr_effect_list = [EFFECT_OFF, *EFFECTS]

    @property
    @override
    def is_on(self) -> bool | None:
        """Return whether the light is on."""
        return self._state.get("light_on")

    @property
    @override
    def brightness(self) -> int | None:
        """Return the brightness."""
        level = self._state.get("light_brightness")
        return None if level is None else value_to_brightness(BRIGHTNESS_SCALE, level)

    @property
    @override
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the colour."""
        if rgb := self._state.get("light_rgb"):
            return (rgb[0], rgb[1], rgb[2])
        return PRESET_COLORS.get(self._state.get("light_preset") or "")

    @property
    @override
    def effect(self) -> str | None:
        """Return the effect."""
        preset = self._state.get("light_preset")
        return preset if preset in EFFECTS else EFFECT_OFF

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on, keeping whatever isn't given."""
        arguments: dict[str, Any] = {}
        if (rgb := kwargs.get(ATTR_RGB_COLOR)) is not None:
            arguments["rgb"] = list(rgb)
        elif (effect := kwargs.get(ATTR_EFFECT)) is not None:
            arguments["preset"] = "white" if effect == EFFECT_OFF else effect
        if (brightness := kwargs.get(ATTR_BRIGHTNESS)) is not None:
            arguments["brightness"] = max(1, round(brightness_to_value(BRIGHTNESS_SCALE, brightness)))
        await self._command("light", on=True, **arguments)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        await self._command("light", on=False)
