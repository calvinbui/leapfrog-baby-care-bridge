"""Present a camera as an ONVIF device, for video recorders such as UniFi Protect.

Covers what a recorder needs to add a camera, find its RTSP stream and move it.
Each camera is a separate device on its own port.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import hmac
import logging
import os
import re
import socket
import struct
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from aiohttp import ClientError, ClientSession, ClientTimeout, web

if TYPE_CHECKING:
    from leapfrog_control import Camera

_LOGGER = logging.getLogger("leapfrog-control")

DEVICE = "http://www.onvif.org/ver10/device/wsdl"
MEDIA = "http://www.onvif.org/ver10/media/wsdl"
PTZ = "http://www.onvif.org/ver20/ptz/wsdl"
SERVICES = {DEVICE: "device", MEDIA: "media", PTZ: "ptz"}
PREFIXES = {DEVICE: "tds", MEDIA: "trt", PTZ: "tptz"}
# Clients need these to work out how to log in.
PUBLIC = {"GetSystemDateAndTime", "GetCapabilities", "GetServices", "GetServiceCapabilities"}

WIDTH, HEIGHT = 1280, 720
VELOCITY_SPACE = "http://www.onvif.org/ver10/tptz/PanTiltSpaces/VelocityGenericSpace"
DISCOVERY_GROUP, DISCOVERY_PORT = "239.255.255.250", 3702

ENVELOPE = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"'
    f' xmlns:tds="{DEVICE}" xmlns:trt="{MEDIA}" xmlns:tptz="{PTZ}"'
    ' xmlns:tt="http://www.onvif.org/ver10/schema" xmlns:ter="http://www.onvif.org/ver10/error">'
    "<s:Body>{}</s:Body></s:Envelope>"
)

MULTICAST = (
    "<tt:Multicast><tt:Address><tt:Type>IPv4</tt:Type><tt:IPv4Address>0.0.0.0</tt:IPv4Address></tt:Address>"
    "<tt:Port>0</tt:Port><tt:TTL>1</tt:TTL><tt:AutoStart>false</tt:AutoStart></tt:Multicast>"
    "<tt:SessionTimeout>PT60S</tt:SessionTimeout>"
)
VIDEO_SOURCE = (
    "<tt:Name>Video source</tt:Name><tt:UseCount>1</tt:UseCount><tt:SourceToken>video</tt:SourceToken>"
    f'<tt:Bounds x="0" y="0" width="{WIDTH}" height="{HEIGHT}"/>'
)
VIDEO_ENCODER = (
    "<tt:Name>Video encoder</tt:Name><tt:UseCount>1</tt:UseCount><tt:Encoding>H264</tt:Encoding>"
    f"<tt:Resolution><tt:Width>{WIDTH}</tt:Width><tt:Height>{HEIGHT}</tt:Height></tt:Resolution>"
    "<tt:Quality>5</tt:Quality><tt:RateControl><tt:FrameRateLimit>20</tt:FrameRateLimit>"
    "<tt:EncodingInterval>1</tt:EncodingInterval><tt:BitrateLimit>1024</tt:BitrateLimit></tt:RateControl>"
    "<tt:H264><tt:GovLength>10</tt:GovLength><tt:H264Profile>High</tt:H264Profile></tt:H264>" + MULTICAST
)
VIDEO_ENCODER_OPTIONS = (
    "<tt:QualityRange><tt:Min>5</tt:Min><tt:Max>5</tt:Max></tt:QualityRange><tt:H264>"
    f"<tt:ResolutionsAvailable><tt:Width>{WIDTH}</tt:Width><tt:Height>{HEIGHT}</tt:Height>"
    "</tt:ResolutionsAvailable><tt:GovLengthRange><tt:Min>10</tt:Min><tt:Max>10</tt:Max></tt:GovLengthRange>"
    "<tt:FrameRateRange><tt:Min>1</tt:Min><tt:Max>20</tt:Max></tt:FrameRateRange>"
    "<tt:EncodingIntervalRange><tt:Min>1</tt:Min><tt:Max>1</tt:Max></tt:EncodingIntervalRange>"
    "<tt:H264ProfilesSupported>High</tt:H264ProfilesSupported></tt:H264>"
)
AUDIO_SOURCE = (
    "<tt:Name>Audio source</tt:Name><tt:UseCount>1</tt:UseCount><tt:SourceToken>audio</tt:SourceToken>"
)
AUDIO_ENCODER = (
    "<tt:Name>Audio encoder</tt:Name><tt:UseCount>1</tt:UseCount><tt:Encoding>AAC</tt:Encoding>"
    "<tt:Bitrate>48</tt:Bitrate><tt:SampleRate>48</tt:SampleRate>" + MULTICAST
)
PTZ_CONFIGURATION = (
    "<tt:Name>PTZ</tt:Name><tt:UseCount>1</tt:UseCount><tt:NodeToken>ptz</tt:NodeToken>"
    f"<tt:DefaultContinuousPanTiltVelocitySpace>{VELOCITY_SPACE}</tt:DefaultContinuousPanTiltVelocitySpace>"
    "<tt:DefaultPTZTimeout>PT10S</tt:DefaultPTZTimeout>"
)
PTZ_SPACES = (
    f"<tt:ContinuousPanTiltVelocitySpace><tt:URI>{VELOCITY_SPACE}</tt:URI>"
    "<tt:XRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:XRange>"
    "<tt:YRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:YRange></tt:ContinuousPanTiltVelocitySpace>"
)
PTZ_NODE = (
    f"<tt:Name>PTZ</tt:Name><tt:SupportedPTZSpaces>{PTZ_SPACES}</tt:SupportedPTZSpaces>"
    "<tt:MaximumNumberOfPresets>0</tt:MaximumNumberOfPresets><tt:HomeSupported>false</tt:HomeSupported>"
)


class Fault(Exception):
    """A SOAP fault to send back."""

    def __init__(self, reason: str, subcode: str, *, sender: bool = True) -> None:
        super().__init__(reason)
        self.subcode = subcode
        self.sender = sender


class Device:
    """One camera's ONVIF services."""

    def __init__(
        self,
        camera: Camera,
        uid: str,
        port: int,
        username: str,
        password: str,
        serial: str = "",
        stream_uri: str = "",
    ) -> None:
        # Recorders tell cameras apart by MAC address or serial number, so derive lasting ones.
        digest = hashlib.sha256(uid.encode()).digest()
        self.mac = bytes((digest[0] & 0xFC | 0x02, *digest[1:6])).hex(":").upper()
        self.serial = serial or self.mac.replace(":", "")
        self.uuid = uuid.UUID(bytes=digest[:16], version=4)
        self.port = port
        self.name = f"LeapFrog camera {camera.number}"
        self._camera = camera
        self._stream = stream_uri
        self._username = username
        self._password = password
        # Only logged-in clients are told this path.
        self._snapshot = hmac.new(password.encode(), b"snapshot", hashlib.sha256).hexdigest()
        self._audio = os.environ.get("LEAPFROG_DISABLE_AUDIO") != "1"
        self._actions: dict[tuple[str, str], Callable[[web.Request, ElementTree.Element], Awaitable[str]]] = {
            (DEVICE, "GetSystemDateAndTime"): self._date_and_time,
            (DEVICE, "GetDeviceInformation"): self._information,
            (DEVICE, "GetCapabilities"): self._capabilities,
            (DEVICE, "GetServices"): self._services,
            (DEVICE, "GetNetworkInterfaces"): self._network_interfaces,
            (MEDIA, "GetStreamUri"): self._stream_uri,
            (MEDIA, "GetSnapshotUri"): self._snapshot_uri,
            (PTZ, "GetStatus"): self._status,
            (PTZ, "ContinuousMove"): self._continuous_move,
            (PTZ, "Stop"): self._stop,
        }
        self._replies = self._fixed_replies()

    def app(self) -> web.Application:
        app = web.Application(client_max_size=65536)
        app.router.add_get(f"/snapshot/{self._snapshot}.jpg", self._get_snapshot)
        app.router.add_post("/{path:.*}", self._handle)
        return app

    def _fixed_replies(self) -> dict[tuple[str, str], str]:
        profile = (
            "<tt:Name>Main</tt:Name>"
            f'<tt:VideoSourceConfiguration token="video_source">{VIDEO_SOURCE}</tt:VideoSourceConfiguration>'
        )
        if self._audio:
            profile += (
                '<tt:AudioSourceConfiguration token="audio_source">'
                f"{AUDIO_SOURCE}</tt:AudioSourceConfiguration>"
            )
        profile += (
            f'<tt:VideoEncoderConfiguration token="video_encoder">{VIDEO_ENCODER}'
            "</tt:VideoEncoderConfiguration>"
        )
        if self._audio:
            profile += (
                '<tt:AudioEncoderConfiguration token="audio_encoder">'
                f"{AUDIO_ENCODER}</tt:AudioEncoderConfiguration>"
            )
        profile += f'<tt:PTZConfiguration token="ptz">{PTZ_CONFIGURATION}</tt:PTZConfiguration>'

        scopes = "".join(
            f"<tds:Scopes><tt:ScopeDef>Fixed</tt:ScopeDef><tt:ScopeItem>{scope}</tt:ScopeItem></tds:Scopes>"
            for scope in self.scopes
        )
        replies = {
            (DEVICE, "GetScopes"): scopes,
            (DEVICE, "GetServiceCapabilities"): (
                "<tds:Capabilities><tds:Network/>"
                '<tds:Security UsernameToken="true" HttpDigest="false"/><tds:System/></tds:Capabilities>'
            ),
            (MEDIA, "GetServiceCapabilities"): (
                '<trt:Capabilities SnapshotUri="true"><trt:ProfileCapabilities MaximumNumberOfProfiles="1"/>'
                '<trt:StreamingCapabilities RTP_RTSP_TCP="true"/></trt:Capabilities>'
            ),
            (MEDIA, "GetProfiles"): f'<trt:Profiles token="main" fixed="true">{profile}</trt:Profiles>',
            (MEDIA, "GetProfile"): f'<trt:Profile token="main" fixed="true">{profile}</trt:Profile>',
            (MEDIA, "GetVideoSources"): (
                '<trt:VideoSources token="video"><tt:Framerate>20</tt:Framerate><tt:Resolution>'
                f"<tt:Width>{WIDTH}</tt:Width><tt:Height>{HEIGHT}</tt:Height></tt:Resolution>"
                "</trt:VideoSources>"
            ),
            (MEDIA, "GetAudioSources"): (
                '<trt:AudioSources token="audio"><tt:Channels>1</tt:Channels></trt:AudioSources>'
                if self._audio
                else ""
            ),
            (MEDIA, "GetVideoEncoderConfigurationOptions"): (
                f"<trt:Options>{VIDEO_ENCODER_OPTIONS}</trt:Options>"
            ),
            (PTZ, "GetServiceCapabilities"): '<tptz:Capabilities MoveStatus="true"/>',
            (PTZ, "GetNodes"): f'<tptz:PTZNode token="ptz">{PTZ_NODE}</tptz:PTZNode>',
            (PTZ, "GetNode"): f'<tptz:PTZNode token="ptz">{PTZ_NODE}</tptz:PTZNode>',
            (PTZ, "GetConfigurations"): (
                f'<tptz:PTZConfiguration token="ptz">{PTZ_CONFIGURATION}</tptz:PTZConfiguration>'
            ),
            (PTZ, "GetConfiguration"): (
                f'<tptz:PTZConfiguration token="ptz">{PTZ_CONFIGURATION}</tptz:PTZConfiguration>'
            ),
            (PTZ, "GetConfigurationOptions"): (
                f"<tptz:PTZConfigurationOptions><tt:Spaces>{PTZ_SPACES}</tt:Spaces><tt:PTZTimeout>"
                "<tt:Min>PT0.5S</tt:Min><tt:Max>PT10S</tt:Max></tt:PTZTimeout></tptz:PTZConfigurationOptions>"
            ),
            (PTZ, "GetPresets"): "",
        }
        for kind, token, body, present in (
            ("VideoSource", "video_source", VIDEO_SOURCE, True),
            ("VideoEncoder", "video_encoder", VIDEO_ENCODER, True),
            ("AudioSource", "audio_source", AUDIO_SOURCE, self._audio),
            ("AudioEncoder", "audio_encoder", AUDIO_ENCODER, self._audio),
        ):
            name = f"Get{kind}Configuration"
            replies[MEDIA, f"{name}s"] = (
                f'<trt:Configurations token="{token}">{body}</trt:Configurations>' if present else ""
            )
            if present:
                replies[MEDIA, name] = f'<trt:Configuration token="{token}">{body}</trt:Configuration>'
        return replies

    @property
    def scopes(self) -> list[str]:
        root = "onvif://www.onvif.org"
        return [
            f"{root}/type/video_encoder",
            f"{root}/type/ptz",
            f"{root}/Profile/Streaming",
            f"{root}/hardware/LF925HD",
            f"{root}/name/{self.name.replace(' ', '%20')}",
        ]

    async def _handle(self, request: web.Request) -> web.Response:
        """Answer in SOAP whatever happens. UniFi Protect can't read anything else."""
        action = "unreadable request"
        try:
            try:
                root = ElementTree.fromstring(await request.read())
            except ElementTree.ParseError:
                raise Fault("Invalid XML", "ter:WellFormed") from None
            body = root.find("{*}Body")
            if body is None or not len(body):
                raise Fault("No action", "ter:WellFormed")
            namespace, _, action = body[0].tag.rpartition("}")
            namespace = namespace.lstrip("{")
            if action not in PUBLIC and not self._logged_in(root):
                raise Fault("Sender not authorized", "ter:NotAuthorized")
            key = (namespace, action)
            if key in self._actions:
                reply = await self._actions[key](request, body[0])
            elif key in self._replies:
                reply = self._replies[key]
            else:
                raise Fault("Optional action not implemented", "ter:ActionNotSupported", sender=False)
        except Fault as fault:
            _LOGGER.info("onvif %s: %s from %s: %s", self._camera.number, action, request.remote, fault)
            code = "Sender" if fault.sender else "Receiver"
            text = (
                f"<s:Fault><s:Code><s:Value>s:{code}</s:Value><s:Subcode><s:Value>{fault.subcode}</s:Value>"
                f'</s:Subcode></s:Code><s:Reason><s:Text xml:lang="en">{escape(str(fault))}</s:Text>'
                "</s:Reason></s:Fault>"
            )
            status = 400 if fault.sender else 500
        else:
            _LOGGER.debug("onvif %s: %s from %s", self._camera.number, action, request.remote)
            prefix = PREFIXES[namespace]
            text = f"<{prefix}:{action}Response>{reply}</{prefix}:{action}Response>"
            status = 200
        return web.Response(
            text=ENVELOPE.format(text), status=status, content_type="application/soap+xml", charset="utf-8"
        )

    def _logged_in(self, root: ElementTree.Element) -> bool:
        token = root.find("{*}Header/{*}Security/{*}UsernameToken")
        if token is None:
            return False
        password = token.find("{*}Password")
        if password is None:
            return False
        expected = self._password.encode()
        if password.get("Type", "").endswith("#PasswordDigest"):
            try:
                nonce = base64.b64decode(token.findtext("{*}Nonce", ""))
            except binascii.Error:
                return False
            created = token.findtext("{*}Created", "").encode()
            expected = base64.b64encode(hashlib.sha1(nonce + created + expected).digest())
        given = (password.text or "").strip().encode()
        username = token.findtext("{*}Username", "").strip().encode()
        return hmac.compare_digest(username, self._username.encode()) & hmac.compare_digest(given, expected)

    def _url(self, request: web.Request, service: str) -> str:
        """Point back to the address the client used."""
        return escape(f"http://{request.host}/onvif/{service}_service")

    async def _date_and_time(self, _request: web.Request, _action: ElementTree.Element) -> str:
        now = datetime.now(UTC)
        time = (
            f"<tt:Time><tt:Hour>{now.hour}</tt:Hour><tt:Minute>{now.minute}</tt:Minute>"
            f"<tt:Second>{now.second}</tt:Second></tt:Time><tt:Date><tt:Year>{now.year}</tt:Year>"
            f"<tt:Month>{now.month}</tt:Month><tt:Day>{now.day}</tt:Day></tt:Date>"
        )
        return (
            "<tds:SystemDateAndTime><tt:DateTimeType>NTP</tt:DateTimeType>"
            "<tt:DaylightSavings>false</tt:DaylightSavings><tt:TimeZone><tt:TZ>UTC0</tt:TZ></tt:TimeZone>"
            f"<tt:UTCDateTime>{time}</tt:UTCDateTime><tt:LocalDateTime>{time}</tt:LocalDateTime>"
            "</tds:SystemDateAndTime>"
        )

    async def _information(self, _request: web.Request, _action: ElementTree.Element) -> str:
        return (
            "<tds:Manufacturer>LeapFrog</tds:Manufacturer><tds:Model>LF925HD</tds:Model>"
            "<tds:FirmwareVersion>1.0.0</tds:FirmwareVersion>"
            f"<tds:SerialNumber>{escape(self.serial)}</tds:SerialNumber>"
            "<tds:HardwareId>LF925HD</tds:HardwareId>"
        )

    async def _capabilities(self, request: web.Request, _action: ElementTree.Element) -> str:
        return (
            f"<tds:Capabilities><tt:Device><tt:XAddr>{self._url(request, 'device')}</tt:XAddr></tt:Device>"
            f"<tt:Media><tt:XAddr>{self._url(request, 'media')}</tt:XAddr><tt:StreamingCapabilities>"
            "<tt:RTPMulticast>false</tt:RTPMulticast><tt:RTP_TCP>false</tt:RTP_TCP>"
            "<tt:RTP_RTSP_TCP>true</tt:RTP_RTSP_TCP></tt:StreamingCapabilities></tt:Media>"
            f"<tt:PTZ><tt:XAddr>{self._url(request, 'ptz')}</tt:XAddr></tt:PTZ></tds:Capabilities>"
        )

    async def _services(self, request: web.Request, _action: ElementTree.Element) -> str:
        return "".join(
            f"<tds:Service><tds:Namespace>{namespace}</tds:Namespace>"
            f"<tds:XAddr>{self._url(request, service)}</tds:XAddr>"
            "<tds:Version><tt:Major>2</tt:Major><tt:Minor>5</tt:Minor></tds:Version></tds:Service>"
            for namespace, service in SERVICES.items()
        )

    async def _network_interfaces(self, request: web.Request, _action: ElementTree.Element) -> str:
        assert request.transport
        address = request.transport.get_extra_info("sockname")[0]
        return (
            '<tds:NetworkInterfaces token="eth0"><tt:Enabled>true</tt:Enabled><tt:Info>'
            f"<tt:Name>eth0</tt:Name><tt:HwAddress>{self.mac}</tt:HwAddress><tt:MTU>1500</tt:MTU></tt:Info>"
            "<tt:IPv4><tt:Enabled>true</tt:Enabled><tt:Config><tt:Manual>"
            f"<tt:Address>{address}</tt:Address><tt:PrefixLength>24</tt:PrefixLength></tt:Manual>"
            "<tt:DHCP>false</tt:DHCP></tt:Config></tt:IPv4></tds:NetworkInterfaces>"
        )

    def _media_uri(self, uri: str) -> str:
        return (
            f"<trt:MediaUri><tt:Uri>{escape(uri)}</tt:Uri><tt:InvalidAfterConnect>false"
            "</tt:InvalidAfterConnect><tt:InvalidAfterReboot>false</tt:InvalidAfterReboot>"
            "<tt:Timeout>PT0S</tt:Timeout></trt:MediaUri>"
        )

    async def _stream_uri(self, request: web.Request, _action: ElementTree.Element) -> str:
        if self._stream:
            return self._media_uri(self._stream)
        stream = self._camera.as_dict()["stream"]
        host = re.sub(r":\d+$", "", request.host)
        return self._media_uri(f"rtsp://{host}:{stream['port']}/{stream['name']}")

    async def _snapshot_uri(self, request: web.Request, _action: ElementTree.Element) -> str:
        return self._media_uri(f"http://{request.host}/snapshot/{self._snapshot}.jpg")

    async def _get_snapshot(self, _request: web.Request) -> web.Response:
        port = os.environ.get("LEAPFROG_API_PORT", "1984")
        name = self._camera.as_dict()["stream"]["name"]
        try:
            async with (
                ClientSession(timeout=ClientTimeout(total=15), raise_for_status=True) as session,
                session.get(f"http://127.0.0.1:{port}/api/frame.jpeg", params={"src": name}) as response,
            ):
                return web.Response(body=await response.read(), content_type="image/jpeg")
        except (ClientError, TimeoutError):
            raise web.HTTPBadGateway from None

    async def _status(self, _request: web.Request, _action: ElementTree.Element) -> str:
        status = "MOVING" if self._camera.moving else "IDLE"
        return (
            f"<tptz:PTZStatus><tt:MoveStatus><tt:PanTilt>{status}</tt:PanTilt></tt:MoveStatus>"
            f"<tt:UtcTime>{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}</tt:UtcTime></tptz:PTZStatus>"
        )

    async def _continuous_move(self, _request: web.Request, action: ElementTree.Element) -> str:
        """Move in the stronger direction. The camera has one speed and no diagonals."""
        velocity = action.find("{*}Velocity/{*}PanTilt")
        try:
            x = float(velocity.get("x", 0)) if velocity is not None else 0.0
            y = float(velocity.get("y", 0)) if velocity is not None else 0.0
        except ValueError:
            raise Fault("Invalid velocity", "ter:InvalidArgVal") from None
        if not x and not y:
            await self._camera.stop_moving()
            return ""
        if not self._camera.online:
            raise Fault("Camera offline", "ter:Action", sender=False)
        if abs(x) >= abs(y):
            direction = "right" if x > 0 else "left"
        else:
            direction = "up" if y > 0 else "down"
        await self._camera.move(direction, hold=True, limit=_seconds(action.findtext("{*}Timeout", "")))
        return ""

    async def _stop(self, _request: web.Request, action: ElementTree.Element) -> str:
        if action.findtext("{*}PanTilt", "true").strip() not in ("false", "0"):
            await self._camera.stop_moving()
        return ""


def _seconds(duration: str) -> float | None:
    """Read the part of an XML duration that a move can use."""
    match = re.fullmatch(r"PT(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?", duration.strip())
    if not match or not any(match.groups()):
        return None
    return int(match[1] or 0) * 60 + float(match[2] or 0)


class Discovery(asyncio.DatagramProtocol):
    """Answer recorders looking for cameras on the local network."""

    def __init__(self, devices: list[Device]) -> None:
        self._devices = devices
        self._transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[Any, ...]) -> None:
        try:
            root = ElementTree.fromstring(data)
        except ElementTree.ParseError:
            return
        probe = root.find("{*}Body/{*}Probe")
        if probe is None:
            return
        types = probe.findtext("{*}Types", "").strip()
        if types and "NetworkVideoTransmitter" not in types and "Device" not in types:
            return
        message_id = root.findtext("{*}Header/{*}MessageID", "").strip()
        # Find which of this host's addresses the sender can reach.
        with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect(addr)
            host = route.getsockname()[0]
            assert self._transport
            for device in self._devices:
                self._transport.sendto(self._match(device, host, message_id).encode(), addr)

    def _match(self, device: Device, host: str, message_id: str) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"'
            ' xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing"'
            ' xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"'
            f' xmlns:dn="http://www.onvif.org/ver10/network/wsdl" xmlns:tds="{DEVICE}"><s:Header>'
            f"<a:MessageID>urn:uuid:{uuid.uuid4()}</a:MessageID><a:RelatesTo>{escape(message_id)}</a:RelatesTo>"
            "<a:To>http://schemas.xmlsoap.org/ws/2004/08/addressing/role/anonymous</a:To>"
            "<a:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/ProbeMatches</a:Action></s:Header>"
            "<s:Body><d:ProbeMatches><d:ProbeMatch><a:EndpointReference>"
            f"<a:Address>urn:uuid:{device.uuid}</a:Address></a:EndpointReference>"
            "<d:Types>dn:NetworkVideoTransmitter tds:Device</d:Types>"
            f"<d:Scopes>{' '.join(device.scopes)}</d:Scopes>"
            f"<d:XAddrs>http://{host}:{device.port}/onvif/device_service</d:XAddrs>"
            "<d:MetadataVersion>1</d:MetadataVersion></d:ProbeMatch></d:ProbeMatches></s:Body></s:Envelope>"
        )


async def start_discovery(devices: list[Device]) -> asyncio.DatagramTransport | None:
    """Listen for probes. Cameras can still be added by address without it."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("", DISCOVERY_PORT))
        group = struct.pack("=4sL", socket.inet_aton(DISCOVERY_GROUP), socket.INADDR_ANY)
        listener.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, group)
        listener.setblocking(False)
    except OSError as err:
        listener.close()
        _LOGGER.warning("onvif: discovery is off: %s", err)
        return None
    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: Discovery(devices), sock=listener
    )
    return transport
