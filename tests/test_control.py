"""The control API."""

import asyncio
import os
import signal

import pytest
from aiohttp import ClientSession

import leapfrog_control

from .conftest import TOKEN


@pytest.fixture
async def api(bridge):
    async with ClientSession(
        f"http://127.0.0.1:{bridge.port}", headers={"Authorization": f"Bearer {TOKEN}"}
    ) as session:
        while not bridge.cameras["1"].online:
            await asyncio.sleep(0.01)
        yield session


async def test_rejects_bad_token(bridge):
    async with ClientSession(f"http://127.0.0.1:{bridge.port}") as session:
        assert (await session.get("/api/cameras")).status == 401
        assert (await session.get("/api/cameras", headers={"Authorization": "Bearer nope"})).status == 401


@pytest.mark.parametrize(
    ("path", "arguments", "status"),
    [
        ("9/stop", {}, 404),
        ("1/explode", {}, 404),
        ("1/volume", {}, 400),
        ("1/volume", {"level": 6}, 400),
        ("1/volume", {"level": True}, 400),
        ("1/play", {"sound": "metal"}, 400),
        ("1/light", {"on": True, "rgb": [0, 0, 256]}, 400),
        ("1/stop", {"extra": 1}, 400),
        ("1/temperature_alert", {"maximum": 41}, 400),
        ("1/motion_detection", {"level": "extreme"}, 400),
        ("1/stop", [], 400),
    ],
)
async def test_rejects_bad_commands(api, sent, path, arguments, status):
    sent.clear()
    assert (await api.post(f"/api/cameras/{path}", json=arguments)).status == status
    assert not sent


async def test_overlay_readings(bridge, tmp_path, monkeypatch):
    monkeypatch.setattr(leapfrog_control, "READINGS_FILE", str(tmp_path / "{}.txt"))
    camera = bridge.cameras["1"]
    while not camera.online:
        await asyncio.sleep(0.01)
    leapfrog_control.write_readings(camera)
    assert (tmp_path / "1.txt").read_text(encoding="utf-8") == "21.4°C  45%\n"
    monkeypatch.setenv("LEAPFROG_OVERLAY", "1")
    camera._set_online(False)
    assert (tmp_path / "1.txt").read_text(encoding="utf-8") == "\n"


async def test_video_quality_restarts_the_stream(api, bridge, tmp_path, monkeypatch):
    monkeypatch.setattr(leapfrog_control, "STREAM_PID_FILE", str(tmp_path / "{}.pid"))
    monkeypatch.setattr(leapfrog_control, "STREAM_START_TIME", 0.5)
    stream = await asyncio.create_subprocess_exec("sleep", "60")
    (tmp_path / "1.pid").write_text(f"{stream.pid}\n")
    try:
        response = await api.post("/api/cameras/1/video_quality", json={"quality": "1080p"})
        assert response.status == 409
        assert stream.returncode is None
        response = await api.post("/api/cameras/1/video_quality", json={"quality": "360p"})
        assert (await response.json())["state"]["video_quality"] == "360p"
        assert stream.returncode is None  # Still starting.
        assert await asyncio.wait_for(stream.wait(), 5) == -signal.SIGTERM
    finally:
        if stream.returncode is None:
            stream.kill()
    response = await api.post("/api/cameras/1/video_quality", json={"quality": "480p"})
    assert response.status == 200


@pytest.mark.parametrize(("started", "restarts"), [("before", 0), ("during", 1)])
def test_quality_returns_after_the_parent_viewer(tmp_path, monkeypatch, started, restarts):
    monkeypatch.setattr(leapfrog_control, "STREAM_PID_FILE", str(tmp_path / "{}.pid"))
    camera = leapfrog_control.Camera("1", {}, lambda _: None)
    calls = []
    monkeypatch.setattr(camera, "_restart_stream", lambda: calls.append(1))
    viewer = {True: b"75b 01000000\n", False: b"75b 00000000\n"}
    quality = {"1080p": b"323 0000000002000000\n", "720p": b"323 0000000001000000\n"}
    pid = tmp_path / "1.pid"
    pid.write_text("1\n")
    if started == "before":
        os.utime(pid, (1000, 1000))
    for line in (viewer[False], quality["1080p"], viewer[True], quality["720p"], viewer[False]):
        camera._receive(line)
    assert not calls
    camera._receive(quality["1080p"])
    camera._receive(viewer[True])
    assert len(calls) == restarts


async def test_refused_changes(api, bridge, sent):
    response = await api.post("/api/cameras/1/video_quality", json={"quality": "1080p"})
    assert response.status == 409
    assert "parent viewer" in await response.text()
    sent.clear()
    response = await api.post("/api/cameras/1/temperature_alert", json={"minimum": 30})
    assert response.status == 409
    assert [code for code, _ in sent] == [0x74B]


async def test_move_always_stops(api, sent):
    sent.clear()
    assert (await api.post("/api/cameras/1/move", json={"direction": "left"})).status == 200
    assert sent == [(0x1001, "0308000000000000"), (0x1001, "0008000000000000")]


async def test_hold_repeats_until_stopped(api, bridge, sent, monkeypatch):
    monkeypatch.setattr(leapfrog_control, "PTZ_REPEAT", 0.02)
    sent.clear()
    await api.post("/api/cameras/1/move", json={"direction": "up", "hold": True})
    await asyncio.sleep(0.1)
    await api.post("/api/cameras/1/stop_moving")
    moves = [payload for code, payload in sent if code == 0x1001]
    assert len(moves) > 2
    assert set(moves[:-1]) == {"0108000000000000"}
    assert moves[-1] == "0008000000000000"


async def test_hold_stops_by_itself(api, bridge, sent, monkeypatch):
    monkeypatch.setattr(leapfrog_control, "PTZ_HOLD_LIMIT", 0.05)
    sent.clear()
    await api.post("/api/cameras/1/move", json={"direction": "up", "hold": True})
    await asyncio.sleep(0.2)
    assert [payload for _, payload in sent] == ["0108000000000000", "0008000000000000"]


async def test_websocket_pushes_changes(api):
    async with api.ws_connect("/api/ws") as socket:
        assert (await socket.receive_json())["state"]["parked"] is False
        await api.post("/api/cameras/1/park", json={"parked": True})
        async with asyncio.timeout(5):
            while not (await socket.receive_json())["state"]["parked"]:
                pass


async def test_follows_changes_from_the_app(api, bridge):
    camera = bridge.cameras["1"]
    assert not camera.state["light_on"]
    camera._send(0xF000, b"")
    async with asyncio.timeout(2):
        while not camera.state["light_on"]:
            await asyncio.sleep(0.01)
    assert camera.state["light_preset"] == "red"


async def test_repeats_an_ignored_request(api, bridge, sent, monkeypatch):
    monkeypatch.setattr(leapfrog_control, "RESPONSE_TIMEOUT", 0.2)
    bridge.cameras["1"]._send(0xF001, b"")
    sent.clear()
    assert (await api.post("/api/cameras/1/stop")).status == 200
    assert [code for code, _ in sent] == [0x735, 0x735, 0x7BA]


async def test_light_restores_last_color(api, sent):
    await api.post("/api/cameras/1/light", json={"on": True, "rgb": [1, 2, 3]})
    await api.post("/api/cameras/1/light", json={"on": False})
    sent.clear()
    response = await api.post("/api/cameras/1/light", json={"on": True})
    assert (await response.json())["state"]["light_rgb"] == [1, 2, 3]
    assert sent[0] == (0x7D4, "2001020300000000")


async def test_recovers_when_the_session_dies(api, bridge, monkeypatch):
    monkeypatch.setattr(leapfrog_control, "RETRY_MIN", 0.01)
    camera = bridge.cameras["1"]
    camera._process.kill()
    async with asyncio.timeout(10):
        while camera.online:
            await asyncio.sleep(0.01)
        assert (await api.post("/api/cameras/1/stop")).status == 503
        while not camera.online:
            await asyncio.sleep(0.01)
