"""Night vision mode and timers."""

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

PARALLEL_UPDATES = 0
TIMERS = {"non_stop": 0, "15_minutes": 900, "30_minutes": 1800, "60_minutes": 3600}


@dataclass(frozen=True, kw_only=True)
class LeapFrogSelectDescription(SelectEntityDescription):
    """Describe a select."""

    state_key: str
    command: str
    argument: str
    values: Mapping[str, Any]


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
