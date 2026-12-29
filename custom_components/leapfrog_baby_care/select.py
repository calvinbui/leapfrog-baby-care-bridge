"""Sounds, night vision mode, timers, detection and video quality."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, override

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LeapFrogConfigEntry, LeapFrogCoordinator
from .entity import LeapFrogEntity
from .media_player import SOUNDS

PARALLEL_UPDATES = 0
TIMERS = {"non_stop": 0, "15_minutes": 900, "30_minutes": 1800, "60_minutes": 3600}
LEVELS = {"off": "off", "low": "low", "medium": "medium", "high": "high"}
QUALITIES = {"1080p": "1080p", "720p": "720p", "480p": "480p", "360p": "360p"}


@dataclass(frozen=True, kw_only=True)
class LeapFrogSelectDescription(SelectEntityDescription):
    """Describe a select."""

    state_key: str
    command: str
    argument: str
    values: Mapping[str, Any]


SOUND = LeapFrogSelectDescription(
    key="sound",
    state_key="sound",
    command="play",
    argument="sound",
    values={"off": None, **{sound: sound for sound in SOUNDS.values()}},
)
SOUND_DETECTION = LeapFrogSelectDescription(
    key="sound_detection",
    entity_category=EntityCategory.CONFIG,
    state_key="sound_sensitivity",
    command="sound_detection",
    argument="level",
    values=LEVELS,
)
SELECTS = (
    LeapFrogSelectDescription(
        key="night_vision",
        state_key="night_vision",
        command="night_vision",
        argument="mode",
        values={"color": "color", "black_white": "black_white"},
    ),
    LeapFrogSelectDescription(
        key="sound_timer",
        entity_category=EntityCategory.CONFIG,
        state_key="sound_timer",
        command="sound_timer",
        argument="seconds",
        values=TIMERS,
    ),
    LeapFrogSelectDescription(
        key="night_light_timer",
        entity_category=EntityCategory.CONFIG,
        state_key="light_timer",
        command="light_timer",
        argument="seconds",
        values=TIMERS,
    ),
    LeapFrogSelectDescription(
        key="motion_detection",
        entity_category=EntityCategory.CONFIG,
        state_key="motion_detection",
        command="motion_detection",
        argument="level",
        values=LEVELS,
    ),
    LeapFrogSelectDescription(
        key="video_quality",
        entity_category=EntityCategory.CONFIG,
        state_key="video_quality",
        command="video_quality",
        argument="quality",
        values=QUALITIES,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: LeapFrogConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up the selects."""
    coordinator = entry.runtime_data
    async_add_entities(
        LeapFrogSelect(coordinator, camera_id, description)
        for camera_id in coordinator.data
        for description in SELECTS
    )
    async_add_entities(LeapFrogSoundSelect(coordinator, camera_id, SOUND) for camera_id in coordinator.data)
    async_add_entities(
        LeapFrogSoundDetectionSelect(coordinator, camera_id, SOUND_DETECTION)
        for camera_id in coordinator.data
    )


class LeapFrogSelect(LeapFrogEntity, SelectEntity):
    """A camera setting with fixed choices."""

    entity_description: LeapFrogSelectDescription

    def __init__(
        self, coordinator: LeapFrogCoordinator, camera_id: str, description: LeapFrogSelectDescription
    ) -> None:
        """Initialise the select."""
        super().__init__(coordinator, camera_id, description.key)
        self.entity_description = description
        self._attr_options = list(description.values)

    @property
    @override
    def current_option(self) -> str | None:
        """Return the current choice."""
        current = self._state.get(self.entity_description.state_key)
        return next(
            (name for name, value in self.entity_description.values.items() if value == current), None
        )

    @override
    async def async_select_option(self, option: str) -> None:
        """Change the setting."""
        description = self.entity_description
        await self._command(description.command, **{description.argument: description.values[option]})


class LeapFrogSoundSelect(LeapFrogSelect):
    """The sound that is playing."""

    @override
    async def async_select_option(self, option: str) -> None:
        """Play a sound or stop."""
        if option == "off":
            await self._command("stop")
        else:
            await super().async_select_option(option)


class LeapFrogSoundDetectionSelect(LeapFrogSelect):
    """Sound detection, which the camera keeps apart from its sensitivity."""

    @property
    @override
    def current_option(self) -> str | None:
        """Return the sensitivity, or off."""
        return "off" if self._state.get("sound_detection") is False else super().current_option
