"""HTTP and WebSocket API for the camera controls.

Runs one native control session per camera, separate from the media sessions,
so a fault here can't interrupt the video.

    GET  /api/cameras
    GET  /api/ws                      every camera, then each change
    POST /api/cameras/<n>/<command>   JSON arguments, see COMMANDS

Also runs the ONVIF devices, which move cameras through the same sessions.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import os
import signal
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import WSCloseCode, WSMsgType, web

import leapfrog_onvif as onvif
import leapfrog_protocol as protocol

_LOGGER = logging.getLogger("leapfrog-control")

NATIVE_COMMAND = ("chroot", "/chroot", "/data/local/tmp/leapfrog_native")
# Written by leapfrog-bridge.sh.
STREAM_PID_FILE = "/tmp/leapfrog-stream-{}.pid"
# Seconds. go2rtc takes a minute to notice a stream that stops while it starts.
STREAM_START_TIME = 20.0
# The camera switches to this while the parent viewer is connected.
VIEWER_QUALITY = "720p"
# Read by the overlay in leapfrog-bridge.sh.
READINGS_FILE = "/tmp/leapfrog-readings-{}.txt"
RESPONSE_TIMEOUT = 2.0
ATTEMPTS = 3
READY_TIMEOUT = 90.0
POLL_INTERVAL = 30.0
# Seconds. The app repeats a held direction every second.
PTZ_STEP = 0.5
PTZ_REPEAT = 1.0
PTZ_HOLD_LIMIT = 10.0
RETRY_MIN, RETRY_MAX = 5.0, 120.0


class Offline(Exception):
    """The camera has no control session or didn't answer."""


class Refused(Exception):
    """The camera won't make a change."""


class Camera:
    """A camera's control session and last known state."""

    def __init__(self, number: str, env: dict[str, str], on_change: Callable[[Camera], None]) -> None:
        self.number = number
        self.online = False
        self.state: dict[str, Any] = {}
        self._env = env
        self._on_change = on_change
        self._process: asyncio.subprocess.Process | None = None
        self._waiters: dict[int, asyncio.Future[bytes]] = {}
        self._changed: asyncio.Queue[int] = asyncio.Queue()
        self._lock = asyncio.Lock()
        self._last_light = (protocol.LIGHT_PRESETS["white"], (0, 0, 0))
        self._stream_restart: asyncio.TimerHandle | None = None
        self._viewer_since: float | None = None
        self._move: asyncio.Task[None] | None = None
        self._move_control = 0
        self._move_started = self._move_ends = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.number,
            "online": self.online,
            "stream": stream_info(self.number),
            "state": self.state,
        }

    async def run(self) -> None:
        """Keep a session open until cancelled."""
        delay = RETRY_MIN
        while True:
            was_online = await self._run_session()
            delay = RETRY_MIN if was_online else min(delay * 2, RETRY_MAX)
            _LOGGER.warning("camera %s: control session ended, retrying in %.0fs", self.number, delay)
            await asyncio.sleep(delay)

    async def _run_session(self) -> bool:
        process = self._process = await asyncio.create_subprocess_exec(
            *NATIVE_COMMAND,
            env={**os.environ, **self._env},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=None if _LOGGER.isEnabledFor(logging.DEBUG) else asyncio.subprocess.DEVNULL,
        )
        assert process.stdout
        poll: asyncio.Task[None] | None = None
        try:
            async with asyncio.timeout(READY_TIMEOUT):
                while (line := await process.stdout.readline()) != b"ready\n":
                    if not line:
                        return False
            poll = asyncio.create_task(self._poll())
            while line := await process.stdout.readline():
                self._receive(line)
        except TimeoutError:
            _LOGGER.warning("camera %s: no control session within %.0fs", self.number, READY_TIMEOUT)
        finally:
            if poll:
                poll.cancel()
            for waiter in self._waiters.values():
                waiter.cancel()
            await self._end_move()
            was_online = self.online
            self._set_online(False)
            await self._stop(process)
        return was_online

    async def _stop(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            async with asyncio.timeout(3):
                await process.wait()
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()

    async def _poll(self) -> None:
        """Read what the camera says has changed, and everything now and then."""
        assert self._process
        misses = 0
        codes = set(protocol.STATE_REQUESTS)
        while True:
            try:
                await self.refresh(*codes)
            except Offline:
                misses += 1
                if misses == 3:
                    _LOGGER.warning("camera %s: not answering, reconnecting", self.number)
                    self._process.terminate()
                    return
            else:
                misses = 0
                self._set_online(True)
            try:
                async with asyncio.timeout(POLL_INTERVAL):
                    codes = {await self._changed.get()}
                while not self._changed.empty():
                    codes.add(self._changed.get_nowait())
            except TimeoutError:
                codes = set(protocol.STATE_REQUESTS)

    def _set_online(self, online: bool) -> None:
        if online != self.online:
            self.online = online
            _LOGGER.info("camera %s: %s", self.number, "online" if online else "offline")
            self._on_change(self)

    def _receive(self, line: bytes) -> None:
        code_text, _, payload_text = line.decode().strip().partition(" ")
        code, payload = int(code_text, 16), bytes.fromhex(payload_text)
        _LOGGER.debug("camera %s: received %#x %s", self.number, code, payload_text)
        if code == protocol.CHANGED and (request := protocol.changed(payload)):
            self._changed.put_nowait(request)
        state = {**self.state, **protocol.parse(code, payload)}
        if state != self.state:
            previous, self.state = self.state, state
            self._follow_viewer(previous)
            if self.online:
                self._on_change(self)
        if (waiter := self._waiters.get(code)) and not waiter.done():
            waiter.set_result(payload)

    def _send(self, code: int, payload: bytes) -> None:
        if not self._process or not self._process.stdin or self._process.stdin.is_closing():
            raise Offline
        _LOGGER.debug("camera %s: sending %#x %s", self.number, code, payload.hex())
        self._process.stdin.write(f"{code:x} {payload.hex()}\n".encode())

    async def _request(self, code: int, payload: bytes) -> bytes:
        """Send a request and return its response. Callers hold the lock.

        The camera sometimes ignores a request that closely follows another.
        Every request with a response is safe to repeat.
        """
        for _ in range(ATTEMPTS - 1):
            with contextlib.suppress(TimeoutError):
                return await self._attempt(code, payload)
        try:
            return await self._attempt(code, payload)
        except TimeoutError as err:
            raise Offline from err

    async def _attempt(self, code: int, payload: bytes) -> bytes:
        waiter = self._waiters[protocol.response(code)] = asyncio.get_running_loop().create_future()
        try:
            self._send(code, payload)
            async with asyncio.timeout(RESPONSE_TIMEOUT):
                return await waiter
        except asyncio.CancelledError:
            if waiter.cancelled() and not asyncio.current_task().cancelling():  # type: ignore[union-attr]
                raise Offline from None
            raise
        finally:
            self._waiters.pop(protocol.response(code), None)

    async def refresh(self, *codes: int) -> None:
        for code in codes:
            async with self._lock:
                await self._request(code, protocol.STATE_REQUESTS[code])

    async def _apply(self, code: int, payload: bytes, read_back: int) -> None:
        async with self._lock:
            await self._request(code, payload)
        await self.refresh(read_back)

    async def night_vision(self, mode: str) -> None:
        await self._apply(protocol.SET_NIGHT_VISION, protocol.night_vision(mode), protocol.GET_NIGHT_VISION)

    async def play(self, sound: str) -> None:
        await self._apply(protocol.PLAY_SOUND, protocol.play_sound(sound), protocol.GET_PARAMS)

    async def stop(self) -> None:
        await self._apply(protocol.PLAY_SOUND, protocol.play_sound(None), protocol.GET_PARAMS)

    async def volume(self, level: int) -> None:
        await self._set_params(volume=level)

    async def sound_timer(self, seconds: int) -> None:
        await self._set_params(timer=seconds)

    async def _set_params(self, **changes: int) -> None:
        async with self._lock:
            current = await self._read(protocol.GET_PARAMS)
            await self._request(protocol.SET_PARAMS, protocol.params(current, **changes))
        await self.refresh(protocol.GET_PARAMS)

    async def light(
        self,
        on: bool,
        preset: str | None = None,
        rgb: list[int] | None = None,
        brightness: int | None = None,
    ) -> None:
        self._remember_light()
        if on:
            if rgb is not None:
                self._last_light = (protocol.CUSTOM_COLOR, (rgb[0], rgb[1], rgb[2]))
            elif preset is not None:
                self._last_light = (protocol.LIGHT_PRESETS[preset], (0, 0, 0))
            if brightness is not None:
                await self.light_brightness(brightness)
            if rgb is not None or preset is not None or not self.state.get("light_on"):
                await self._apply(protocol.SET_LIGHT, protocol.light(*self._last_light), protocol.GET_LIGHT)
        else:
            await self._apply(protocol.SET_LIGHT, protocol.light(0), protocol.GET_LIGHT)

    def _remember_light(self) -> None:
        """Keep the current colour, so turning on again restores it."""
        if not self.state.get("light_on"):
            return
        if preset := self.state.get("light_preset"):
            self._last_light = (protocol.LIGHT_PRESETS[preset], (0, 0, 0))
        elif rgb := self.state.get("light_rgb"):
            self._last_light = (protocol.CUSTOM_COLOR, (rgb[0], rgb[1], rgb[2]))

    async def light_brightness(self, level: int) -> None:
        await self._apply(
            protocol.SET_BRIGHTNESS, protocol.brightness(level, auto=False), protocol.GET_BRIGHTNESS
        )

    async def light_auto_brightness(self, on: bool) -> None:
        level = self.state.get("light_brightness", 50)
        await self._apply(
            protocol.SET_BRIGHTNESS, protocol.brightness(level, auto=on), protocol.GET_BRIGHTNESS
        )

    async def light_timer(self, seconds: int) -> None:
        await self._apply(protocol.SET_LIGHT_TIMER, protocol.light_timer(seconds), protocol.GET_LIGHT_TIMER)

    async def park(self, parked: bool) -> None:
        await self._apply(protocol.SET_PARKING, protocol.parking(parked), protocol.GET_PARKING)

    async def sleep_profile(self, on: bool) -> None:
        """Start or stop the camera's own mix of light and sound for sleep."""
        await self._apply(protocol.SET_SLEEP_PROFILE, protocol.sleep_profile(on), protocol.GET_SLEEP_PROFILE)
        await self.refresh(protocol.GET_PARAMS, protocol.GET_LIGHT, protocol.GET_BRIGHTNESS)

    async def leds(self, on: bool) -> None:
        await self._apply(protocol.SET_LEDS, protocol.leds(on), protocol.GET_LEDS)

    async def motion_detection(self, level: str) -> None:
        await self._change_motion(level=level)

    async def motion_recording(self, on: bool) -> None:
        await self._change_motion(recording=on)

    async def _change_motion(self, **changes: Any) -> None:
        async with self._lock:
            current = await self._read(protocol.GET_MOTION_DETECTION)
            await self._request(protocol.SET_MOTION_DETECTION, protocol.motion_detection(current, **changes))
        await self.refresh(protocol.GET_MOTION_DETECTION)

    async def sound_detection(self, level: str) -> None:
        async with self._lock:
            if level != "off":
                await self._request(protocol.SET_SOUND_SENSITIVITY, protocol.sound_sensitivity(level))
            current = await self._read(protocol.GET_SOUND_DETECTION)
            await self._request(
                protocol.SET_SOUND_DETECTION, protocol.sound_detection(current, level != "off")
            )
        await self.refresh(protocol.GET_SOUND_DETECTION, protocol.GET_SOUND_SENSITIVITY)

    async def temperature_alert(
        self, on: bool | None = None, maximum: int | None = None, minimum: int | None = None
    ) -> None:
        async with self._lock:
            current = await self._read(protocol.GET_TEMPERATURE_ALERT)
            payload = protocol.temperature_alert(current, on=on, maximum=maximum, minimum=minimum)
            limits = protocol.parse(protocol.response(protocol.GET_TEMPERATURE_ALERT), payload)
            if limits["temperature_minimum"] >= limits["temperature_maximum"]:
                raise Refused("the minimum temperature must be below the maximum")
            await self._request(protocol.SET_TEMPERATURE_ALERT, payload)
        await self.refresh(protocol.GET_TEMPERATURE_ALERT)

    async def video_quality(self, quality: str) -> None:
        async with self._lock:
            answer = await self._request(protocol.SET_VIDEO_QUALITY, protocol.video_quality(quality))
        if any(answer[:4]):
            raise Refused(
                "the camera refused. It can't change quality while it streams to the parent viewer, "
                "so turn the parent viewer off and try again"
            )
        await self.refresh(protocol.GET_VIDEO_QUALITY)
        self._restart_stream()

    def _follow_viewer(self, previous: dict[str, Any]) -> None:
        """Restore the quality of video that started while the parent viewer was connected."""
        if self.state.get("parent_viewer"):
            if not previous.get("parent_viewer"):
                # It may have connected at any time since the last poll, or long before the first.
                self._viewer_since = time.time() - POLL_INTERVAL if "parent_viewer" in previous else 0.0
        elif self._viewer_since is not None and self.state.get("video_quality") not in (None, VIEWER_QUALITY):
            since, self._viewer_since = self._viewer_since, None
            with contextlib.suppress(FileNotFoundError):
                if os.stat(STREAM_PID_FILE.format(self.number)).st_mtime >= since:
                    _LOGGER.info(
                        "camera %s: restarting the video at %s", self.number, self.state["video_quality"]
                    )
                    self._restart_stream()

    def _restart_stream(self) -> None:
        """Stop the video, which go2rtc starts again. A running stream keeps its old quality."""
        if self._stream_restart:
            self._stream_restart.cancel()
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):
            with open(STREAM_PID_FILE.format(self.number)) as file:
                pid = int(file.read())
                started = os.fstat(file.fileno()).st_mtime
            wait = started + STREAM_START_TIME - time.time()
            if wait > 0:
                self._stream_restart = asyncio.get_running_loop().call_later(wait, self._restart_stream)
            else:
                os.kill(pid, signal.SIGTERM)

    async def _read(self, code: int) -> bytes:
        """Return a setting. Callers hold the lock."""
        return await self._request(code, protocol.STATE_REQUESTS[code])

    @property
    def moving(self) -> bool:
        return self._move is not None and not self._move.done()

    async def move(self, direction: str, hold: bool = False, limit: float | None = None) -> None:
        """Move one step, or until stop_moving or the limit in seconds when holding."""
        control = protocol.DIRECTIONS[direction]
        seconds = PTZ_HOLD_LIMIT if limit is None else min(limit, PTZ_HOLD_LIMIT)
        seconds = max(PTZ_STEP, seconds) if hold else PTZ_STEP
        now = asyncio.get_running_loop().time()
        if hold and self.moving and control == self._move_control:
            # Joysticks repeat themselves. Restarting the motor each time would stutter.
            self._move_ends = now + seconds
            return
        await self._end_move()
        self._move_control = control
        self._move_started, self._move_ends = now, now + seconds
        self._move = asyncio.create_task(self._keep_moving(control))
        if not hold:
            # Another move may cancel this one, which isn't an error.
            await asyncio.wait({move := self._move})
            if not move.cancelled():
                move.result()

    async def stop_moving(self) -> None:
        """End a held move, which always lasts at least one step."""
        move = self._move
        if self.moving:
            moved = asyncio.get_running_loop().time() - self._move_started
            await asyncio.sleep(max(0, PTZ_STEP - moved))
        if self._move is move:  # Otherwise a newer move has replaced it.
            await self._end_move()

    async def _end_move(self) -> None:
        if self._move:
            self._move.cancel()
            await asyncio.gather(self._move, return_exceptions=True)
            self._move = None

    async def _keep_moving(self, control: int) -> None:
        """Repeat a direction, then stop. The camera sends no response to either."""
        loop = asyncio.get_running_loop()
        try:
            while (left := self._move_ends - loop.time()) > 0:
                self._send(protocol.PTZ, protocol.ptz(control))
                await asyncio.sleep(min(left, PTZ_REPEAT))
        finally:
            with contextlib.suppress(Offline):
                self._send(protocol.PTZ, protocol.ptz(protocol.PTZ_STOP))


def _one_of(*allowed: Any) -> Callable[[Any], bool]:
    return lambda value: any(type(value) is type(item) and value == item for item in allowed)


def _integer(low: int, high: int) -> Callable[[Any], bool]:
    return lambda value: type(value) is int and low <= value <= high


_is_temperature = _integer(protocol.TEMPERATURE_MIN, protocol.TEMPERATURE_MAX)


def _is_bool(value: Any) -> bool:
    return isinstance(value, bool)


def _is_rgb(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 3 and all(map(_integer(0, 255), value))


# Command: (method, required arguments, optional arguments)
COMMANDS: dict[str, tuple[Callable[..., Awaitable[None]], dict[str, Any], dict[str, Any]]] = {
    "night_vision": (Camera.night_vision, {"mode": _one_of(*protocol.NIGHT_VISION)}, {}),
    "play": (Camera.play, {"sound": _one_of(*protocol.SOUNDS)}, {}),
    "stop": (Camera.stop, {}, {}),
    "volume": (Camera.volume, {"level": _integer(protocol.VOLUME_MIN, protocol.VOLUME_MAX)}, {}),
    "sound_timer": (Camera.sound_timer, {"seconds": _one_of(*protocol.TIMERS)}, {}),
    "light": (
        Camera.light,
        {"on": _is_bool},
        {"preset": _one_of(*protocol.LIGHT_PRESETS), "rgb": _is_rgb, "brightness": _integer(0, 100)},
    ),
    "light_auto_brightness": (Camera.light_auto_brightness, {"on": _is_bool}, {}),
    "light_timer": (Camera.light_timer, {"seconds": _one_of(*protocol.TIMERS)}, {}),
    "park": (Camera.park, {"parked": _is_bool}, {}),
    "sleep_profile": (Camera.sleep_profile, {"on": _is_bool}, {}),
    "leds": (Camera.leds, {"on": _is_bool}, {}),
    "motion_detection": (Camera.motion_detection, {"level": _one_of(*protocol.MOTION_LEVELS)}, {}),
    "motion_recording": (Camera.motion_recording, {"on": _is_bool}, {}),
    "sound_detection": (Camera.sound_detection, {"level": _one_of("off", *protocol.SOUND_LEVELS)}, {}),
    "temperature_alert": (
        Camera.temperature_alert,
        {},
        {"on": _is_bool, "maximum": _is_temperature, "minimum": _is_temperature},
    ),
    "video_quality": (Camera.video_quality, {"quality": _one_of(*protocol.VIDEO_QUALITIES)}, {}),
    "move": (Camera.move, {"direction": _one_of(*protocol.DIRECTIONS)}, {"hold": _is_bool}),
    "stop_moving": (Camera.stop_moving, {}, {}),
}


class Server:
    """The API and the cameras behind it."""

    def __init__(self, token: str) -> None:
        self.cameras: dict[str, Camera] = {}
        self._token = token.encode()
        self._clients: dict[web.WebSocketResponse, asyncio.Queue[dict[str, Any]]] = {}

    def add_camera(self, number: str, env: dict[str, str]) -> None:
        self.cameras[number] = Camera(number, env, self._publish)

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._authenticate], client_max_size=4096)
        app.router.add_get("/api/cameras", self._get_cameras)
        app.router.add_get("/api/ws", self._websocket)
        app.router.add_post("/api/cameras/{number}/{command}", self._command)
        app.cleanup_ctx.append(self._sessions)
        app.on_shutdown.append(self._disconnect)
        return app

    async def _disconnect(self, _app: web.Application) -> None:
        """Close the WebSockets, which would otherwise hold up shutdown."""
        for socket in list(self._clients):
            await socket.close(code=WSCloseCode.GOING_AWAY)

    async def _sessions(self, _app: web.Application) -> Any:
        tasks = [asyncio.create_task(camera.run()) for camera in self.cameras.values()]
        yield
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    @web.middleware
    async def _authenticate(self, request: web.Request, handler: Any) -> web.StreamResponse:
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme != "Bearer" or not hmac.compare_digest(token.encode(), self._token):
            raise web.HTTPUnauthorized
        return await handler(request)

    def _publish(self, camera: Camera) -> None:
        if os.environ.get("LEAPFROG_OVERLAY") == "1":
            write_readings(camera)
        for queue in self._clients.values():
            queue.put_nowait(camera.as_dict())

    async def _get_cameras(self, _request: web.Request) -> web.Response:
        return web.json_response([camera.as_dict() for camera in self.cameras.values()])

    async def _websocket(self, request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse(heartbeat=30)
        await socket.prepare(request)
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        for camera in self.cameras.values():
            queue.put_nowait(camera.as_dict())
        self._clients[socket] = queue

        async def send() -> None:
            while True:
                await socket.send_json(await queue.get())

        sender = asyncio.create_task(send())
        try:
            async for message in socket:
                if message.type is WSMsgType.ERROR:
                    break
        finally:
            self._clients.pop(socket, None)
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError, ConnectionError):
                await sender
        return socket

    async def _command(self, request: web.Request) -> web.Response:
        camera = self.cameras.get(request.match_info["number"])
        command = COMMANDS.get(request.match_info["command"])
        if not camera or not command:
            raise web.HTTPNotFound
        method, required, optional = command
        try:
            arguments = await request.json() if request.can_read_body else {}
        except json.JSONDecodeError:
            raise web.HTTPBadRequest(text="invalid JSON") from None
        checks = {**required, **optional}
        if (
            not isinstance(arguments, dict)
            or not required.keys() <= arguments.keys() <= checks.keys()
            or not all(checks[name](value) for name, value in arguments.items())
        ):
            raise web.HTTPBadRequest(text="invalid arguments")
        if not camera.online:
            raise web.HTTPServiceUnavailable(text="camera offline")
        try:
            await method(camera, **arguments)
        except Offline:
            raise web.HTTPGatewayTimeout(text="camera did not answer") from None
        except Refused as err:
            raise web.HTTPConflict(text=str(err)) from None
        return web.json_response(camera.as_dict())


def stream_info(number: str) -> dict[str, Any]:
    """Describe the camera's RTSP stream, which is on this host."""
    return {
        "port": int(os.environ.get("LEAPFROG_RTSP_PORT", "8554")),
        "name": f"leapfrog_{number}",
        "username": os.environ.get("LEAPFROG_RTSP_USERNAME") or None,
        "password": os.environ.get("LEAPFROG_RTSP_PASSWORD") or None,
    }


def camera_env(number: str) -> dict[str, str]:
    """Map a camera's numbered settings to the names the native bridge reads."""

    def setting(name: str, default: str = "") -> str:
        return os.environ.get(f"LEAPFROG_{number}_{name}", default)

    return {
        "LEAPFROG_CONTROL": "1",
        "LEAPFROG_UID": setting("UID"),
        "LEAPFROG_PASSWORD": setting("PASSWORD"),
        "LEAPFROG_CONNECT_TOKEN": setting("CONNECT_TOKEN"),
        "LEAPFROG_CAMERA_IP": setting("CAMERA_IP"),
        "LEAPFROG_INIT_WAIT_MS": setting("INIT_WAIT_MS", os.environ.get("LEAPFROG_INIT_WAIT_MS", "3000")),
        "LEAPFROG_LICENSE_KEY_FILE": os.environ.get(
            "LEAPFROG_LICENSE_KEY_FILE", "/data/local/tmp/LICENSE_KEY.txt"
        ),
    }


def write_readings(camera: Camera) -> None:
    """Give the overlay the room's temperature and humidity, or nothing if they are out of date."""
    text = ""
    if camera.online and "temperature" in camera.state:
        text = f"{camera.state['temperature']:.1f}°C  {camera.state['humidity']}%"
    path = READINGS_FILE.format(camera.number)
    # ffmpeg reads the file for every picture, so it must never see part of it.
    with open(f"{path}.new", "w", encoding="utf-8") as file:
        file.write(f"{text}\n")
    os.replace(f"{path}.new", path)


def onvif_devices(server: Server) -> list[onvif.Device]:
    """Build a device for each camera with an ONVIF port. The entrypoint checks the settings."""
    username = os.environ.get("LEAPFROG_ONVIF_USERNAME") or os.environ.get("LEAPFROG_RTSP_USERNAME", "")
    password = os.environ.get("LEAPFROG_ONVIF_PASSWORD") or os.environ.get("LEAPFROG_RTSP_PASSWORD", "")
    return [
        onvif.Device(
            camera,
            os.environ[f"LEAPFROG_{number}_UID"],
            int(port),
            username,
            password,
            os.environ.get(f"LEAPFROG_{number}_ONVIF_MAC", ""),
        )
        for number, camera in server.cameras.items()
        if (port := os.environ.get(f"LEAPFROG_{number}_ONVIF_PORT"))
    ]


async def serve(server: Server, devices: list[onvif.Device], port: int | None) -> None:
    """Run until told to stop. Without a port, the control API stays closed."""
    stop = asyncio.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(number, stop.set)
    listeners = [(server.app(), port), *((device.app(), device.port) for device in devices)]
    runners = [(web.AppRunner(app), port) for app, port in listeners]
    discovery = None
    try:
        for runner, listen in runners:
            await runner.setup()
            if listen:
                await web.TCPSite(runner, port=listen).start()
        if devices:
            discovery = await onvif.start_discovery(devices)
        for device in devices:
            _LOGGER.info("onvif: %s on port %d, MAC address %s", device.name, device.port, device.mac)
        await stop.wait()
    finally:
        if discovery:
            discovery.close()
        await asyncio.gather(*(runner.cleanup() for runner, _ in runners))


def main() -> None:
    debug = os.environ.get("LEAPFROG_EXEC_LOG_LEVEL") in ("debug", "trace")
    logging.basicConfig(level=logging.DEBUG if debug else logging.INFO, format="[control] %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    token = os.environ.get("LEAPFROG_CONTROL_TOKEN", "")
    server = Server(token)
    for number in sys.argv[1:]:
        if token or os.environ.get(f"LEAPFROG_{number}_ONVIF_PORT"):
            server.add_camera(number, camera_env(number))
    port = int(os.environ.get("LEAPFROG_CONTROL_PORT", "8555")) if token else None
    asyncio.run(serve(server, onvif_devices(server), port))


if __name__ == "__main__":
    main()
