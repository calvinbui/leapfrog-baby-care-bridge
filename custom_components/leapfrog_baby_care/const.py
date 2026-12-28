"""Constants for LeapFrog Baby Care."""

from homeassistant.const import Platform

DOMAIN = "leapfrog_baby_care"
DEFAULT_PORT = 8555

PLATFORMS = [
    Platform.CAMERA,
    Platform.LIGHT,
    Platform.MEDIA_PLAYER,
    Platform.SELECT,
    Platform.SWITCH,
]
