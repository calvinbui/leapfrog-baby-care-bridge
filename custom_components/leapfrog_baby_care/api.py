"""Client for the bridge's control API."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout, WSMsgType, WSServerHandshakeError
from yarl import URL

# The bridge can wait for several camera answers within one command.
TIMEOUT = ClientTimeout(total=30)


class BridgeError(Exception):
    """The bridge can't be reached or refused a request."""


class BridgeAuthError(BridgeError):
    """The bridge rejected the token."""


@dataclass(frozen=True)
class Camera:
    """A camera as last reported by the bridge."""

    id: str
    online: bool
    stream: dict[str, Any]
    state: dict[str, Any] = field(default_factory=dict)


class BridgeClient:
    """Talk to one bridge."""

    def __init__(self, session: ClientSession, host: str, port: int, token: str) -> None:
        """Initialise the client."""
        self._session = session
        self._url = URL.build(scheme="http", host=host, port=port, path="/api/")
        self._headers = {"Authorization": f"Bearer {token}"}

    async def cameras(self) -> dict[str, Camera]:
        """Return every camera."""
        return {item["id"]: Camera(**item) for item in await self._request("GET", "cameras")}

    async def command(self, camera_id: str, command: str, **arguments: Any) -> Camera:
        """Run a camera command and return the camera's new state."""
        return Camera(**await self._request("POST", f"cameras/{camera_id}/{command}", arguments))

    async def _request(self, method: str, path: str, json: dict[str, Any] | None = None) -> Any:
        try:
            async with self._session.request(
                method, self._url.join(URL(path)), headers=self._headers, json=json, timeout=TIMEOUT
            ) as response:
                if response.status == 401:
                    raise BridgeAuthError("invalid token")
                if response.status >= 400:
                    raise BridgeError(await response.text())
                return await response.json()
        except (ClientError, TimeoutError, ValueError) as err:
            raise BridgeError(str(err) or type(err).__name__) from err

    async def listen(self) -> AsyncIterator[Camera]:
        """Yield every camera, then each change until the connection drops."""
        try:
            async with self._session.ws_connect(
                self._url.join(URL("ws")), headers=self._headers, heartbeat=30
            ) as socket:
                async for message in socket:
                    if message.type is WSMsgType.TEXT:
                        yield Camera(**message.json())
        except WSServerHandshakeError as err:
            if err.status == 401:
                raise BridgeAuthError("invalid token") from err
            raise BridgeError(str(err)) from err
        except (ClientError, TimeoutError, ValueError) as err:
            raise BridgeError(str(err) or type(err).__name__) from err
