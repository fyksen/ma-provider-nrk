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
        # answers for one exact nrk-auth-v2 value, checked before the default payload
        self.by_cookie: dict[str, Any] = {}
        # answers an nrk-auth-h cookie the endpoint handed out itself points back at,
        # the way NRK trusts its own nrk-auth-h above the pasted nrk-auth-v2
        self.by_auth_h: dict[str, Any] = {}
        self.requests: list[str] = []
        self.server = TestServer(web.Application())
        self.server.app.router.add_post(SESSION_PATH, self._handle)

    async def _handle(self, request: web.Request) -> web.Response:
        """Answer as NRK does: with the account of the cookies the request carries."""
        header = request.headers.get("cookie", "")
        self.requests.append(header)
        cookies = {
            name.strip(): value.strip()
            for name, _, value in (part.partition("=") for part in header.split(";"))
            if name.strip()
        }
        # a jar that kept a cookie of the endpoint's own rides one account's
        # identity along into the next account's request, like at the real NRK
        payload = self.by_auth_h.get(cookies.get("nrk-auth-h", ""))
        if payload is None:
            payload = self.by_cookie.get(cookies.get("nrk-auth-v2", ""), self.payload)
        response = web.json_response(payload, status=self.status)
        sub = (payload.get("userInfo") or {}).get("sub")
        if isinstance(sub, str) and sub:
            auth_h = f"h-{sub}"
            self.by_auth_h[auth_h] = payload
            response.set_cookie("nrk-auth-h", auth_h)
        return response

    @property
    def request_count(self) -> int:
        """Return how many session requests arrived."""
        return len(self.requests)

    def url(self) -> str:
        """Return the endpoint url to point NrkAuth at."""
        # a hostname, not the raw IP: aiohttp's cookie jar keeps no cookies for IP
        # hosts, and the tests rely on it keeping the ones this endpoint hands out
        return str(self.server.make_url(SESSION_PATH)).replace("127.0.0.1", "localhost")


class FakePsapi:
    """A stand-in for psapi.nrk.no that a test fills per case."""

    def __init__(self) -> None:
        """Serve nothing until the test seeds the series, episodes and progress."""
        self.series: dict[str, Any] = {}
        self.episodes: dict[str, list[dict[str, Any]]] = {}
        # listening progress per user id: the answer each account's instance gets
        self.progress: dict[str, list[dict[str, Any]]] = {}
        self.server = TestServer(web.Application())
        self.server.app.router.add_get("/radio/catalog/podcast/{series}", self._get_series)
        self.server.app.router.add_get(
            "/radio/catalog/podcast/{series}/episodes", self._get_episodes
        )
        self.server.app.router.add_get("/radio/userdata/{user}/favourites", self._get_favourites)
        self.server.app.router.add_get("/radio/userdata/{user}/progress", self._get_progress)

    async def _get_series(self, request: web.Request) -> web.Response:
        """Answer with the series payload the test seeded."""
        return web.json_response(self.series.get(request.match_info["series"], {}))

    async def _get_episodes(self, request: web.Request) -> web.Response:
        """Answer with the episode listing the test seeded."""
        entries = self.episodes.get(request.match_info["series"], [])
        return web.json_response({"_embedded": {"episodes": entries}, "_links": {}})

    async def _get_favourites(self, request: web.Request) -> web.Response:
        """Answer with an empty favourites list."""
        return web.json_response({"favourites": [], "_links": {}})

    async def _get_progress(self, request: web.Request) -> web.Response:
        """Answer with the listening progress of the asking account."""
        entries = self.progress.get(request.match_info["user"], [])
        return web.json_response({"progresses": entries, "_links": {}})

    def url(self) -> str:
        """Return the base url to point NrkApi at."""
        return str(self.server.make_url("/")).rstrip("/")


def progress_entry(series_id: str, episode_id: str, state: str, timecode: str) -> dict[str, Any]:
    """Return one listening progress entry, the shape the progress listing carries."""
    return {
        "id": f"{series_id}|{episode_id}",
        "seriesId": series_id,
        "contentId": episode_id,
        "registeredAt": "2026-12-25T15:35:15Z",
        "progress": state,
        "inProgress": {"time": timecode},
    }
