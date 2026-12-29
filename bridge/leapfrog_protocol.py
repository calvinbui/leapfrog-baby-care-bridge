"""Camera control messages, as used by the Baby Care app for the LF925.

Requests use an even or odd IOCtrl code and the camera answers with the next
one. Integers are little-endian.
"""

from __future__ import annotations

import struct
from typing import Any

SET_VIDEO_QUALITY = 0x320
GET_VIDEO_QUALITY = 0x322
GET_LEDS = 0x709
SET_LEDS = 0x711
GET_NIGHT_VISION = 0x713
SET_NIGHT_VISION = 0x715
SET_PARAMS = 0x731
PLAY_SOUND = 0x735
GET_TEMPERATURE_ALERT = 0x74B
SET_TEMPERATURE_ALERT = 0x74D
GET_PARENT_VIEWER = 0x75A
GET_MOTION_DETECTION = 0x7A4
SET_MOTION_DETECTION = 0x7A6
GET_SOUND_DETECTION = 0x7B0
SET_SOUND_DETECTION = 0x7B2
GET_PARAMS = 0x7BA
SET_BRIGHTNESS = 0x7C8
GET_BRIGHTNESS = 0x7CA
SET_LIGHT_TIMER = 0x7CC
GET_LIGHT_TIMER = 0x7CE
SET_LIGHT = 0x7D4
GET_LIGHT = 0x7D6
SET_PARKING = 0x7D8
GET_PARKING = 0x7DA
SET_SOUND_SENSITIVITY = 0x7DC
GET_SOUND_SENSITIVITY = 0x7DE
SET_SLEEP_PROFILE = 0x7E5
GET_SLEEP_PROFILE = 0x7E7
PTZ = 0x1001
# Sent by the camera when anyone changes a setting.
CHANGED = 0x7AC
# Responses that aren't the next code.
_RESPONSES = {GET_LEDS: 0x710}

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
    "shh",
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
MOTION_LEVELS = {"off": 0, "low": 25, "medium": 50, "high": 75}
SOUND_LEVELS = {"low": 1, "medium": 2, "high": 3}
VIDEO_QUALITIES = {"1080p": 2, "720p": 1, "480p": 3, "360p": 4}
# Degrees Celsius.
TEMPERATURE_MIN, TEMPERATURE_MAX = 10, 40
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
    GET_SLEEP_PROFILE: bytes(4),
    GET_LEDS: bytes(8),
    GET_MOTION_DETECTION: bytes(4),
    GET_SOUND_DETECTION: bytes(4),
    GET_SOUND_SENSITIVITY: bytes(8),
    GET_TEMPERATURE_ALERT: bytes(4),
    GET_VIDEO_QUALITY: bytes(8),
    GET_PARENT_VIEWER: bytes(4),
}

# The first integer of CHANGED: which request reads the changed setting.
_CHANGED_REQUESTS = {
    0x01: GET_PARAMS,
    0x02: GET_TEMPERATURE_ALERT,
    0x08: GET_LEDS,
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
_MOTION_NAMES = {code: name for name, code in MOTION_LEVELS.items()}
_SOUND_LEVEL_NAMES = {code: name for name, code in SOUND_LEVELS.items()}
# 360p is set as 4 but reads back as 5.
_QUALITY_NAMES = {code: name for name, code in VIDEO_QUALITIES.items()} | {5: "360p"}


def response(code: int) -> int:
    """Return the code of the camera's answer to a request."""
    return _RESPONSES.get(code, code + 1)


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


def sleep_profile(on: bool) -> bytes:
    return struct.pack("<B3x", on)


def leds(on: bool) -> bytes:
    return struct.pack("<iB3x", 0, not on)


def motion_detection(current: bytes, *, level: str | None = None, recording: bool | None = None) -> bytes:
    """Build SET_MOTION_DETECTION from a GET_MOTION_DETECTION response.

    As in the app, recording needs detection: turning detection off stops
    recording, and turning recording on starts detection.
    """
    sensitivity, old_recording, tracking = struct.unpack_from("<i2B", current)
    if level is not None:
        sensitivity = MOTION_LEVELS[level]
    if recording is None:
        recording = bool(old_recording) and sensitivity > 0
    elif recording and not sensitivity:
        sensitivity = MOTION_LEVELS["medium"]
    return struct.pack("<i2B6x", sensitivity, recording, tracking)


def sound_detection(current: bytes, on: bool) -> bytes:
    """Build SET_SOUND_DETECTION, keeping the cry detection setting beside it."""
    return struct.pack("<2B14x", on, current[1])


def sound_sensitivity(level: str) -> bytes:
    return struct.pack("<B3x", SOUND_LEVELS[level])


def temperature_alert(
    current: bytes, *, on: bool | None = None, maximum: int | None = None, minimum: int | None = None
) -> bytes:
    """Build SET_TEMPERATURE_ALERT from a GET_TEMPERATURE_ALERT response, changing only what is given."""
    old_on, old_maximum, old_minimum = struct.unpack_from("<3i", current)
    return struct.pack(
        "<3i",
        old_on if on is None else on,
        old_maximum if maximum is None else maximum * 10,
        old_minimum if minimum is None else minimum * 10,
    )


def video_quality(quality: str) -> bytes:
    return struct.pack("<iB3x", 0, VIDEO_QUALITIES[quality])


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
            # The third integer is the temperature in Fahrenheit.
            temperature, sound, timer, volume = struct.unpack_from("<2i4xi4xi", data)
            state = {"sound": _sound(sound), "sound_timer": timer, "volume": volume}
            if len(data) > 38:
                state["temperature"] = temperature + data[36] / 10
                state["humidity"] = data[38]
            return state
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
        if code == GET_SLEEP_PROFILE + 1:
            return {"sleep_profile": data[0] != 0}
        if code == response(GET_LEDS):
            return {"leds": data[4] == 0}
        if code == GET_MOTION_DETECTION + 1:
            sensitivity, recording = struct.unpack_from("<iB", data)
            return {"motion_detection": _MOTION_NAMES.get(sensitivity), "motion_recording": recording != 0}
        if code == GET_SOUND_DETECTION + 1:
            return {"sound_detection": data[0] != 0}
        if code == GET_SOUND_SENSITIVITY + 1:
            return {"sound_sensitivity": _SOUND_LEVEL_NAMES.get(data[0])}
        if code == GET_TEMPERATURE_ALERT + 1:
            on, maximum, minimum = struct.unpack_from("<3i", data)
            # The camera keeps whole degrees Fahrenheit, so 17 °C comes back as 17.2.
            return {
                "temperature_alert": on != 0,
                "temperature_maximum": round(maximum / 10),
                "temperature_minimum": round(minimum / 10),
            }
        if code == GET_PARENT_VIEWER + 1:
            return {"parent_viewer": struct.unpack_from("<i", data)[0] != 0}
        if code == GET_VIDEO_QUALITY + 1:
            return {"video_quality": _QUALITY_NAMES.get(data[4])}
    except (IndexError, struct.error):
        pass
    return {}


def _sound(index: int) -> str | None:
    return SOUNDS[index] if 0 <= index < len(SOUNDS) else None
