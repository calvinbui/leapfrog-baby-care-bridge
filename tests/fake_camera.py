"""Stand in for leapfrog_native in control mode."""

import struct
import sys

state = {
    0x714: bytes.fromhex("0000000000000000"),
    0x7BB: struct.pack("<9i4B", 21, -1, 70, 900, 77, 3, 1, 88, 0, 4, 5, 45, 0),
    0x7D7: bytes(8),
    0x7CB: bytes((0, 40, 0, 0)),
    0x7CF: struct.pack("<3i", 1, 0, 0),
    0x7DB: bytes(4),
    0x7E8: bytes(4),
    0x710: bytes.fromhex("0000000001000000"),
    0x7A5: bytes.fromhex("4b0000000101000000000000"),
    0x7B1: bytes.fromhex("0101") + bytes(14),
    0x7DF: bytes.fromhex("01000000"),
    0x74C: struct.pack("<3i", 0, 288, 177),
    0x323: bytes.fromhex("0000000001000000"),
    0x75B: bytes.fromhex("01000000"),
}


def params(**changes):
    names = ["celsius", "sound", "fahrenheit", "timer", "x", "volume", "tracking", "y", "a", "b"]
    values = dict(zip(names, struct.unpack("<10i", state[0x7BB]), strict=True)) | changes
    state[0x7BB] = struct.pack("<10i", *values.values())


print("ready", flush=True)
for line in sys.stdin:
    code_text, _, payload_text = line.strip().partition(" ")
    code, data = int(code_text, 16), bytes.fromhex(payload_text)
    print("camera got", line.strip(), file=sys.stderr, flush=True)
    if code == 0x715:
        state[0x714] = bytes(4) + data[4:5] + bytes(3)
    elif code == 0x731:
        _, timer, volume, x, tracking, y = struct.unpack("<6i", data)
        params(timer=timer, volume=volume, x=x, tracking=tracking, y=y)
    elif code == 0x735:
        params(sound=struct.unpack("<ii", data)[1])
    elif code == 0x7C8:
        state[0x7CB] = data
    elif code == 0x7CC:
        state[0x7CF] = data
    elif code == 0x7D4:
        state[0x7D7] = data
    elif code == 0x7D8:
        state[0x7DB] = data
    elif code == 0x7E5:
        state[0x7E8] = data
        params(sound=6 if data[0] else -1)
    elif code == 0x711:
        state[0x710] = data
    elif code == 0x7A6:
        state[0x7A5] = data
    elif code == 0x7B2:
        state[0x7B1] = data
    elif code == 0x7DC:
        state[0x7DF] = data
    elif code == 0x74D:
        state[0x74C] = data
    elif code == 0x320:
        # The parent viewer is on, unless 480p or 360p is asked for.
        accepted = data[4] in (3, 4)
        state[0x321] = bytes(8) if accepted else b"\xff" * 4 + bytes(4)
        if accepted:
            state[0x323] = data[:4] + bytes((5 if data[4] == 4 else data[4],)) + data[5:]
    elif code == 0x1001:
        continue
    elif code == 0xF001:
        # Not a camera message: ignore the next request.
        next(sys.stdin)
        continue
    elif code == 0xF000:
        # Not a camera message: pretend the app turned the light on.
        state[0x7D7] = bytes.fromhex("01a0140a01000000")
        print("7ac 0c0000000a14a00100000000000000000000010000000000", flush=True)
        continue
    answer = 0x710 if code == 0x709 else code + 1
    print(f"{answer:x} {state.get(answer, bytes(8)).hex()}", flush=True)
