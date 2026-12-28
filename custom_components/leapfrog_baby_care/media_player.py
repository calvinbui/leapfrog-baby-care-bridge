"""Melodies and soothing sounds."""

from __future__ import annotations

from typing import override

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LeapFrogConfigEntry
from .entity import LeapFrogEntity

PARALLEL_UPDATES = 0
VOLUME_STEPS = 5
SOUNDS = {
    "Play all melodies": "play_all",
    "Melody 1": "melody_1",
    "Melody 2": "melody_2",
    "Melody 3": "melody_3",
    "Melody 4": "melody_4",
    "Melody 5": "melody_5",
    "White noise": "white_noise",
    "Crickets": "crickets",
    "Stream": "stream",
    "Birds": "birds",
    "Heartbeat": "heartbeat",
}
SOUND_NAMES = {sound: name for name, sound in SOUNDS.items()}


async def async_setup_entry(
    hass: HomeAssistant, entry: LeapFrogConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up the players."""
    coordinator = entry.runtime_data
    async_add_entities(LeapFrogSounds(coordinator, camera_id, "sounds") for camera_id in coordinator.data)


class LeapFrogSounds(LeapFrogEntity, MediaPlayerEntity):
    """The camera's built-in sounds."""

    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_source_list = list(SOUNDS)
    _attr_volume_step = 1 / VOLUME_STEPS
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.SELECT_SOURCE
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_STEP
    )
    _last_sound = "play_all"

    @property
    @override
    def state(self) -> MediaPlayerState:
        """Return whether a sound is playing."""
        return MediaPlayerState.PLAYING if self._state.get("sound") else MediaPlayerState.IDLE

    @property
    @override
    def source(self) -> str | None:
        """Return the sound that is playing."""
        return SOUND_NAMES.get(self._state.get("sound") or "")

    @property
    @override
    def media_title(self) -> str | None:
        """Return the sound that is playing."""
        return self.source

    @property
    @override
    def volume_level(self) -> float | None:
        """Return the volume. The camera's quietest step is still audible."""
        volume = self._state.get("volume")
        return None if volume is None else volume / VOLUME_STEPS

    @override
    async def async_select_source(self, source: str) -> None:
        """Play a sound."""
        self._last_sound = SOUNDS[source]
        await self._command("play", sound=self._last_sound)

    @override
    async def async_media_play(self) -> None:
        """Play the last chosen sound."""
        await self._command("play", sound=self._last_sound)

    @override
    async def async_media_stop(self) -> None:
        """Stop the sound."""
        await self._command("stop")

    @override
    async def async_set_volume_level(self, volume: float) -> None:
        """Set the volume to the nearest step."""
        await self._command("volume", level=max(1, round(volume * VOLUME_STEPS)))
