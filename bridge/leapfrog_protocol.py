"""Camera control messages, as used by the Baby Care app for the LF925.

Requests use an even or odd IOCtrl code and the camera answers with the next
one. Integers are little-endian.
"""

from __future__ import annotations

import struct
from typing import Any

GET_NIGHT_VISION = 0x713
SET_NIGHT_VISION = 0x715
SET_PARAMS = 0x731
PLAY_SOUND = 0x735
GET_PARAMS = 0x7BA
SET_BRIGHTNESS = 0x7C8
GET_BRIGHTNESS = 0x7CA
SET_LIGHT_TIMER = 0x7CC
GET_LIGHT_TIMER = 0x7CE
SET_LIGHT = 0x7D4
GET_LIGHT = 0x7D6
SET_PARKING = 0x7D8
GET_PARKING = 0x7DA
PTZ = 0x1001
# Sent by the camera when anyone changes a setting.
CHANGED = 0x7AC

NIGHT_VISION = {"black_white": 0, "color": 3}
SOUNDS = (
    "play_all",
    "melody_1",
    "melody_2",
    "melody_3",
    "melody_4",
    "melody_5",
    "white_noise",
    "crickets",
    "stream",
    "birds",
    "heartbeat",
)
STOP_SOUND = -1
VOLUME_MIN, VOLUME_MAX = 1, 5
# Seconds. 0 plays or shines until it is turned off.
TIMERS = (0, 900, 1800, 3600)
LIGHT_PRESETS = {
    "red": 1,
    "orange": 2,
    "yellow": 3,
    "green": 4,
    "light_blue": 5,
    "purple": 6,
    "white": 7,
    "rainbow": 16,
    "sun": 17,
    "ocean": 18,
}
CUSTOM_COLOR = 32
DIRECTIONS = {"up": 1, "down": 2, "left": 3, "right": 6}
PTZ_STOP = 0
PTZ_SPEED = 8

# Requests that read the full state, with their payloads.
STATE_REQUESTS = {
    GET_NIGHT_VISION: bytes(8),
    GET_PARAMS: bytes(4),
    GET_LIGHT: bytes(4),
    GET_BRIGHTNESS: bytes(4),
    GET_LIGHT_TIMER: bytes(4),
    GET_PARKING: bytes(4),
}

# The first integer of CHANGED: which request reads the changed setting.
_CHANGED_REQUESTS = {
    0x01: GET_PARAMS,
    0x0A: GET_NIGHT_VISION,
    0x0B: GET_PARKING,
    0x0C: GET_LIGHT,
    0x0D: GET_BRIGHTNESS,
    0x0E: GET_LIGHT_TIMER,
    0x14: GET_PARAMS,
    0x15: GET_PARAMS,
}

_PRESET_NAMES = {code: name for name, code in LIGHT_PRESETS.items()}
_NIGHT_VISION_NAMES = {code: name for name, code in NIGHT_VISION.items()}


def night_vision(mode: str) -> bytes:
    return struct.pack("<iB3x", 0, NIGHT_VISION[mode])


def play_sound(sound: str | None) -> bytes:
    return struct.pack("<ii", 0, STOP_SOUND if sound is None else SOUNDS.index(sound))


def params(current: bytes, *, volume: int | None = None, timer: int | None = None) -> bytes:
    """Build SET_PARAMS from a GET_PARAMS response, changing only what is given.

    The message also carries settings this bridge doesn't manage, and the two
    messages order the fields differently.
    """
    old_timer, unknown_1, old_volume, unknown_2, unknown_3 = struct.unpack_from("<5i", current, 12)
    return struct.pack(
        "<6i",
        0,
        old_timer if timer is None else timer,
        old_volume if volume is None else volume,
        unknown_1,
        unknown_2,
        unknown_3,
    )


def light(pattern: int, rgb: tuple[int, int, int] = (0, 0, 0)) -> bytes:
    return struct.pack("<4B4x", pattern, *rgb)


def brightness(level: int, *, auto: bool) -> bytes:
    return struct.pack("<2B2x", 0 if auto else 1, level)


def light_timer(seconds: int) -> bytes:
    return struct.pack("<3i", seconds > 0, seconds, 0)


def parking(parked: bool) -> bytes:
    return struct.pack("<B3x", parked)


def ptz(control: int) -> bytes:
    return struct.pack("<2B6x", control, PTZ_SPEED)


def changed(data: bytes) -> int | None:
    """Return the request that reads what a CHANGED message is about."""
    return _CHANGED_REQUESTS.get(int.from_bytes(data[:4], "little"))


def parse(code: int, data: bytes) -> dict[str, Any]:
    """Return the state fields carried by a camera message."""
    try:
        if code == GET_NIGHT_VISION + 1:
            if struct.unpack_from("<i", data)[0] != 0:
                return {}
            return {"night_vision": _NIGHT_VISION_NAMES.get(data[4])}
        if code == PLAY_SOUND + 1:
            return {"sound": _sound(struct.unpack_from("<i", data, 4)[0])}
        if code == GET_PARAMS + 1:
            sound, timer, volume = struct.unpack_from("<4xi4xi4xi", data)
            return {"sound": _sound(sound), "sound_timer": timer, "volume": volume}
        if code == GET_LIGHT + 1:
            pattern = data[0]
            rgb = list(struct.unpack_from("<3B", data, 1))
            return {
                "light_on": pattern != 0,
                "light_preset": _PRESET_NAMES.get(pattern),
                "light_rgb": rgb if any(rgb) else None,
            }
        if code == GET_BRIGHTNESS + 1:
            return {"light_auto_brightness": data[0] == 0, "light_brightness": data[1]}
        if code == GET_LIGHT_TIMER + 1:
            enabled, seconds = struct.unpack_from("<2i", data)
            return {"light_timer": seconds if enabled else 0}
        if code == GET_PARKING + 1:
            return {"parked": data[0] & 3 != 0}
    except (IndexError, struct.error):
        pass
    return {}


def _sound(index: int) -> str | None:
    return SOUNDS[index] if 0 <= index < len(SOUNDS) else None
