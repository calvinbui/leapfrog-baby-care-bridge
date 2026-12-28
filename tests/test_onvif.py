"""The ONVIF devices, through the client library Home Assistant uses."""

import asyncio
import os
import socket

import onvif
import pytest
from aiohttp import ClientSession, web
from zeep.exceptions import Fault

import leapfrog_control
import leapfrog_onvif

LEFT, RIGHT, UP, DOWN, STOP = (f"{code:02x}08000000000000" for code in (3, 6, 1, 2, 0))
WSDL = f"{os.path.dirname(onvif.__file__)}/wsdl/"


@pytest.fixture
async def device(bridge):
    device = leapfrog_onvif.Device(bridge.cameras["1"], "UID", 0, "viewer", "se<cret")
    runner = web.AppRunner(device.app())
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    device.port = runner.addresses[0][1]
    while not bridge.cameras["1"].online:
        await asyncio.sleep(0.01)
    yield device
    await runner.cleanup()


@pytest.fixture
async def client(device):
    client = onvif.ONVIFCamera("127.0.0.1", device.port, "viewer", "se<cret", WSDL)
    await client.update_xaddrs()
    yield client
    await client.close()


@pytest.fixture
async def ptz(client):
    return await client.create_ptz_service()


def moves(sent):
    return [payload for code, payload in sent if code == 0x1001]


def velocity(x, y):
    return {"ProfileToken": "main", "Velocity": {"PanTilt": {"x": x, "y": y}}}


async def test_describes_the_camera(device, client):
    management = await client.create_devicemgmt_service()
    assert (await management.GetDeviceInformation()).Model == "LF925HD"
    assert (await management.GetNetworkInterfaces())[0].Info.HwAddress == device.mac

    media = await client.create_media_service()
    profile = (await media.GetProfiles())[0]
    assert profile.VideoEncoderConfiguration.Encoding == "H264"
    assert profile.VideoEncoderConfiguration.Resolution.Width == 1280
    assert profile.PTZConfiguration.DefaultContinuousPanTiltVelocitySpace
    uri = await media.GetStreamUri(
        {
            "ProfileToken": profile.token,
            "StreamSetup": {"Stream": "RTP-Unicast", "Transport": {"Protocol": "RTSP"}},
        }
    )
    assert uri.Uri == "rtsp://127.0.0.1:8554/leapfrog_1"


async def test_stream_can_be_replaced(bridge):
    uri = "rtsp://restream:8554/cot?a&b"
    device = leapfrog_onvif.Device(bridge.cameras["1"], "UID", 0, "", "", stream_uri=uri)
    assert "<tt:Uri>rtsp://restream:8554/cot?a&amp;b</tt:Uri>" in await device._stream_uri(None, None)


async def test_serial_can_be_set(bridge):
    def serial(value):
        return leapfrog_onvif.Device(bridge.cameras["1"], "UID", 0, "", "", value).serial

    assert serial("old:1984") == "old:1984"
    assert serial("") == serial("") != "old:1984"


async def test_identity_lasts_and_differs(bridge):
    def mac(uid):
        return leapfrog_onvif.Device(bridge.cameras["1"], uid, 0, "", "").mac

    assert mac("A") == mac("A") != mac("B")
    # Locally administered and unicast.
    assert int(mac("A")[:2], 16) & 3 == 2


async def test_rejects_wrong_password(device, sent):
    client = onvif.ONVIFCamera("127.0.0.1", device.port, "viewer", "wrong", WSDL)
    await client.update_xaddrs()
    ptz = await client.create_ptz_service()
    sent.clear()
    with pytest.raises(Fault) as error:
        await ptz.ContinuousMove(velocity(1, 0))
    await client.close()
    assert error.value.subcodes[0].localname == "NotAuthorized"
    assert not moves(sent)


@pytest.mark.parametrize(
    ("x", "y", "expected"),
    [(-1, 0, LEFT), (0.4, 0.3, RIGHT), (0.2, 0.9, UP), (0, -0.1, DOWN)],
)
async def test_moves_until_stopped(ptz, sent, x, y, expected):
    sent.clear()
    await ptz.ContinuousMove(velocity(x, y))
    assert (await ptz.GetStatus({"ProfileToken": "main"})).MoveStatus.PanTilt == "MOVING"
    await ptz.Stop({"ProfileToken": "main", "PanTilt": True, "Zoom": False})
    assert moves(sent) == [expected, STOP]


async def test_zero_velocity_stops(ptz, sent):
    sent.clear()
    await ptz.ContinuousMove(velocity(1, 0))
    await ptz.ContinuousMove(velocity(0, 0))
    assert moves(sent) == [RIGHT, STOP]


async def test_joystick_updates_do_not_restart_the_motor(ptz, sent):
    sent.clear()
    for x in (0.3, 0.6, 1):
        await ptz.ContinuousMove(velocity(x, 0.1))
    await ptz.ContinuousMove(velocity(0.1, 1))
    await ptz.Stop({"ProfileToken": "main"})
    assert moves(sent) == [RIGHT, STOP, UP, STOP]


async def test_timeout_ends_the_move(ptz, sent):
    sent.clear()
    await ptz.ContinuousMove(velocity(1, 0) | {"Timeout": "PT0.05S"})
    await asyncio.sleep(0.2)
    assert moves(sent) == [RIGHT, STOP]


async def test_late_stop_spares_the_next_move(bridge, device, sent, monkeypatch):
    monkeypatch.setattr(leapfrog_control, "PTZ_STEP", 0.1)
    camera = bridge.cameras["1"]
    sent.clear()
    await camera.move("left", hold=True)
    stop = asyncio.create_task(camera.stop_moving())
    await asyncio.sleep(0.01)
    await camera.move("up", hold=True)
    await stop
    assert camera.moving
    await camera.stop_moving()
    assert moves(sent) == [LEFT, STOP, UP, STOP]


@pytest.mark.parametrize(
    "body", ["", "<nope", "<a/>", '<Envelope><Body><Reboot xmlns="x"/></Body></Envelope>']
)
async def test_errors_are_soap(device, body):
    async with (
        ClientSession() as session,
        session.post(f"http://127.0.0.1:{device.port}/anything", data=body) as response,
    ):
        assert response.status == 400
        assert response.content_type == "application/soap+xml"
        assert "Fault>" in await response.text()


async def test_answers_discovery(device, monkeypatch):
    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: leapfrog_onvif.Discovery([device]), local_addr=("127.0.0.1", 0)
    )
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.setblocking(False)
        client.connect(transport.get_extra_info("sockname"))
        probe = (
            '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" xmlns:w="urn:w" xmlns:d="urn:d">'
            "<e:Header><w:MessageID>uuid:42</w:MessageID></e:Header><e:Body><d:Probe>"
            "<d:Types>dn:{}</d:Types></d:Probe></e:Body></e:Envelope>"
        )
        client.send(b"noise")
        client.send(probe.format("Printer").encode())
        client.send(probe.format("NetworkVideoTransmitter").encode())
        async with asyncio.timeout(2):
            reply = (await asyncio.get_running_loop().sock_recv(client, 65535)).decode()
    transport.close()
    assert "RelatesTo>uuid:42<" in reply
    assert f"http://127.0.0.1:{device.port}/onvif/device_service" in reply
