"""Live video."""

from __future__ import annotations

from typing import override

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.ffmpeg import async_get_image
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from yarl import URL

from .coordinator import LeapFrogConfigEntry, LeapFrogCoordinator
from .entity import LeapFrogEntity

# One action at a time, so a stop can never overtake its move.
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant, entry: LeapFrogConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Set up the cameras."""
    coordinator = entry.runtime_data
    async_add_entities(LeapFrogCamera(coordinator, camera_id) for camera_id in coordinator.data)


class LeapFrogCamera(LeapFrogEntity, Camera):
    """The camera's video and sound."""

    _attr_name = None
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, coordinator: LeapFrogCoordinator, camera_id: str) -> None:
        """Initialise the camera."""
        super().__init__(coordinator, camera_id, "camera")
        Camera.__init__(self)

    @property
    @override
    def is_on(self) -> bool:
        """Return whether there is video. A parked camera sends none."""
        return not self._state.get("parked")

    @override
    async def stream_source(self) -> str:
        """Return the RTSP address."""
        stream = self.coordinator.data[self._camera_id].stream
        return str(
            URL.build(
                scheme="rtsp",
                host=self.coordinator.config_entry.data[CONF_HOST],
                port=stream["port"],
                path=f"/{stream['name']}",
                user=stream["username"],
                password=stream["password"],
            )
        )

    async def async_ptz(self, direction: str, hold: bool) -> None:
        """Move one step, or until told to stop when holding."""
        if direction == "stop":
            await self._command("stop_moving")
        else:
            await self._command("move", direction=direction, hold=hold)

    @override
    async def async_camera_image(self, width: int | None = None, height: int | None = None) -> bytes | None:
        """Return a still image."""
        return await async_get_image(self.hass, await self.stream_source(), width=width, height=height)
