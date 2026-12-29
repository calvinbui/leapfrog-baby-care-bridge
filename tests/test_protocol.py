"""Message layouts recovered from the Baby Care app."""

import struct

import pytest

import leapfrog_protocol as protocol


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (protocol.night_vision("color"), "0000000003000000"),
        (protocol.play_sound("white_noise"), "0000000006000000"),
        (protocol.play_sound(None), "00000000ffffffff"),
        (protocol.light(32, (1, 2, 255)), "200102ff00000000"),
        (protocol.brightness(50, auto=False), "01320000"),
        (protocol.brightness(50, auto=True), "00320000"),
        (protocol.light_timer(900), "010000008403000000000000"),
        (protocol.light_timer(0), "000000000000000000000000"),
        (protocol.parking(True), "01000000"),
        (protocol.sleep_profile(True), "01000000"),
        (protocol.leds(True), "0000000000000000"),
        (protocol.leds(False), "0000000001000000"),
        (protocol.sound_detection(bytes((0, 1)), True), "01010000000000000000000000000000"),
        (protocol.sound_sensitivity("high"), "03000000"),
        (protocol.video_quality("720p"), "0000000001000000"),
        (protocol.ptz(protocol.DIRECTIONS["right"]), "0608000000000000"),
    ],
)
def test_requests(payload, expected):
    assert payload.hex() == expected


def test_params_keep_unmanaged_settings():
    current = struct.pack("<10i", 21, 2, 45, 900, 77, 3, 1, 88, 0, 0)
    assert struct.unpack("<6i", protocol.params(current, volume=5)) == (0, 900, 5, 77, 1, 88)
    assert struct.unpack("<6i", protocol.params(current, timer=0)) == (0, 0, 3, 77, 1, 88)


def test_motion_detection_and_recording_depend_on_each_other():
    on = bytes.fromhex("4b0000000101000000000000")
    off = bytes.fromhex("000000000001000000000000")
    assert protocol.motion_detection(on, level="low").hex() == "190000000101000000000000"
    assert protocol.motion_detection(on, level="off") == off
    assert protocol.motion_detection(on, recording=False).hex() == "4b0000000001000000000000"
    assert protocol.motion_detection(off, recording=True).hex() == "320000000101000000000000"
    assert protocol.motion_detection(off, level="high").hex() == "4b0000000001000000000000"


def test_temperature_alert_changes_only_what_is_given():
    current = struct.pack("<3i", 0, 288, 177)
    assert struct.unpack("<3i", protocol.temperature_alert(current, on=True)) == (1, 288, 177)
    assert struct.unpack("<3i", protocol.temperature_alert(current, minimum=20)) == (0, 288, 200)


def test_parse_live_capture():
    """Responses from an LF925HD."""
    params = "18000000060000004c0000000000000001000000020000004b00000000000000"
    assert protocol.parse(0x7BB, bytes.fromhex(params)) == {
        "sound": "white_noise",
        "sound_timer": 0,
        "volume": 2,
    }
    # The app showed 25.7 °C and 51% at the time.
    params = "19000000ffffffff4e0000000000000001000000010000004b000000010000000100000006023300"
    assert protocol.parse(0x7BB, bytes.fromhex(params)) == {
        "temperature": 25.6,
        "humidity": 51,
        "sound": None,
        "sound_timer": 0,
        "volume": 1,
    }
    assert protocol.parse(0x7D7, bytes.fromhex("01a0140a01000000")) == {
        "light_on": True,
        "light_preset": "red",
        "light_rgb": [160, 20, 10],
    }
    assert protocol.parse(0x7CB, bytes.fromhex("01070000")) == {
        "light_auto_brightness": False,
        "light_brightness": 7,
    }
    assert protocol.parse(0x7CF, bytes(12)) == {"light_timer": 0}
    assert protocol.parse(0x710, bytes.fromhex("0000000001000000")) == {"leds": False}
    assert protocol.parse(0x7A5, bytes.fromhex("4b0000000100000000000000")) == {
        "motion_detection": "high",
        "motion_recording": True,
    }
    assert protocol.parse(0x7B1, bytes.fromhex("01000000000000000000000000000000")) == {
        "sound_detection": True
    }
    assert protocol.parse(0x7DF, bytes.fromhex("01000000")) == {"sound_sensitivity": "low"}
    assert protocol.parse(0x74C, bytes.fromhex("0000000020010000b1000000")) == {
        "temperature_alert": False,
        "temperature_maximum": 29,
        "temperature_minimum": 18,
    }
    assert protocol.parse(0x75B, bytes.fromhex("01000000")) == {"parent_viewer": True}
    assert protocol.parse(0x75B, bytes(4)) == {"parent_viewer": False}
    assert protocol.parse(0x323, bytes.fromhex("000000000134fa76")) == {"video_quality": "720p"}


def test_parse():
    current = struct.pack("<9i4B", 21, 2, 70, 900, 77, 3, 1, 88, 0, 4, 5, 45, 0)
    assert protocol.parse(0x7BB, current) == {
        "temperature": 21.4,
        "humidity": 45,
        "sound": "melody_2",
        "sound_timer": 900,
        "volume": 3,
    }
    assert protocol.parse(0x7D7, bytes((32, 1, 2, 255))) == {
        "light_on": True,
        "light_preset": None,
        "light_rgb": [1, 2, 255],
    }
    assert protocol.parse(0x714, bytes.fromhex("0100000003")) == {}
    assert protocol.parse(0x7E8, bytes.fromhex("01000000")) == {"sleep_profile": True}


@pytest.mark.parametrize(
    "code",
    [
        0x714,
        0x736,
        0x7BB,
        0x7D7,
        0x7CB,
        0x7CF,
        0x7DB,
        0x7E8,
        0x710,
        0x7A5,
        0x7B1,
        0x7DF,
        0x74C,
        0x323,
        0x75B,
        0x9999,
    ],
)
def test_parse_ignores_short_messages(code):
    assert protocol.parse(code, b"") == {}
