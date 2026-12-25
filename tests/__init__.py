"""Tests of the provider in this repository."""

from pathlib import Path
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestServer

# the domain of the provider, which names its folder
DOMAIN = "nrk_radio"
REPOSITORY = Path(__file__).parents[1]

# the path of the endpoint NrkAuth exchanges a browser session on
SESSION_PATH = "/_auth/web/session/token/refresh"
# the shape NRK's session endpoint answers a valid cookie with
LOGGED_IN: dict[str, Any] = {
    "authState": "loggedIn",
    "accessToken": "token-1",
    "userInfo": {"sub": "user-1", "name": "User One"},
    "expiresIn": 3600,
}


class FakeSessionEndpoint:
    """A stand-in for NRK's session endpoint that a test reconfigures per case."""

    def __init__(self) -> None:
        """Serve a logged-in session until the test reconfigures the answers."""
        self.status = 200
        self.payload: Any = dict(LOGGED_IN)
        # answers for one exact Cookie header, checked before the default payload
        self.by_cookie: dict[str, Any] = {}
        self.requests: list[str] = []
        self.server = TestServer(web.Application())
        self.server.app.router.add_post(SESSION_PATH, self._handle)

    async def _handle(self, request: web.Request) -> web.Response:
        """Answer with the payload configured for the request's cookie header."""
        cookie = request.headers.get("cookie", "")
        self.requests.append(cookie)
        payload = self.by_cookie.get(cookie, self.payload)
        return web.json_response(payload, status=self.status)

    @property
    def request_count(self) -> int:
        """Return how many session requests arrived."""
        return len(self.requests)

    def url(self) -> str:
        """Return the endpoint url to point NrkAuth at."""
        return str(self.server.make_url(SESSION_PATH))
