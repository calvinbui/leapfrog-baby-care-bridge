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
        (protocol.ptz(protocol.DIRECTIONS["right"]), "0608000000000000"),
    ],
)
def test_requests(payload, expected):
    assert payload.hex() == expected


def test_params_keep_unmanaged_settings():
    current = struct.pack("<10i", 21, 2, 45, 900, 77, 3, 1, 88, 0, 0)
    assert struct.unpack("<6i", protocol.params(current, volume=5)) == (0, 900, 5, 77, 1, 88)
    assert struct.unpack("<6i", protocol.params(current, timer=0)) == (0, 0, 3, 77, 1, 88)


def test_parse_live_capture():
    """Responses from an LF925HD."""
    params = "18000000060000004c0000000000000001000000020000004b00000000000000"
    assert protocol.parse(0x7BB, bytes.fromhex(params)) == {
        "sound": "white_noise",
        "sound_timer": 0,
        "volume": 2,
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


def test_parse():
    current = struct.pack("<10i", 21, 2, 45, 900, 77, 3, 1, 88, 0, 0)
    assert protocol.parse(0x7BB, current) == {"sound": "melody_2", "sound_timer": 900, "volume": 3}
    assert protocol.parse(0x7D7, bytes((32, 1, 2, 255))) == {
        "light_on": True,
        "light_preset": None,
        "light_rgb": [1, 2, 255],
    }
    assert protocol.parse(0x714, bytes.fromhex("0100000003")) == {}


@pytest.mark.parametrize("code", [0x714, 0x736, 0x7BB, 0x7D7, 0x7CB, 0x7CF, 0x7DB, 0x9999])
def test_parse_ignores_short_messages(code):
    assert protocol.parse(code, b"") == {}
