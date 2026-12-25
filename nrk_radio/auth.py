"""NRK account authentication through a browser session cookie."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aiohttp import ClientError, DummyCookieJar
from music_assistant_models.errors import (
    LoginFailed,
    MusicAssistantError,
    RateLimited,
    ResourceTemporarilyUnavailable,
    RetriesExhausted,
)

from music_assistant.helpers.aiohttp_client import create_clientsession
from music_assistant.helpers.throttle_retry import parse_retry_after, throttle_with_retries

if TYPE_CHECKING:
    from aiohttp import ClientSession

    from music_assistant.helpers.throttle_retry import ThrottlerManager
    from music_assistant.mass import MusicAssistant

# The endpoint the NRK Radio web client uses to turn a browser session into an
# access token. It needs no client secret, which keeps account support out of
# NRK's app-only OAuth clients.
NRK_SESSION_ENDPOINT = "https://radio.nrk.no/_auth/web/session/token/refresh"

# Cookies NRK's web client keeps for an authenticated browser session. The
# provider accepts a full Cookie header, so it does not need to know which of
# these NRK currently considers authoritative.
AUTH_COOKIE_NAMES = (
    "nrk-auth-v2",
    "nrk-auth-h",
    "nrk-user-sid",
    "nrk-nrk-auth-opsession",
    "nrk.opsession",
    "nrkidsrv",
)

LOGGER = logging.getLogger(__name__)

# Refresh well before the reported expiry so a queue item never starts with a
# token that expires mid-play.
TOKEN_EXPIRY_MARGIN = 60.0

# Failures that say nothing about the cookie itself: the endpoint could not be
# reached, timed out, was rate limited or broken server-side. A session check
# must not mistake any of them for a rejected cookie.
TRANSIENT_SESSION_ERRORS = (
    ClientError,
    TimeoutError,
    ResourceTemporarilyUnavailable,
    RetriesExhausted,
)


@dataclass(frozen=True)
class NrkSession:
    """The parts of an NRK login the provider needs."""

    access_token: str
    user_id: str
    expires_at: float
    # the account's display name, used to tell instances apart
    display_name: str | None = None


class NrkSessionUnavailable(MusicAssistantError):
    """Raised when NRK's session endpoint cannot be reached or fails server-side."""


def normalize_session_cookie(value: str | None) -> str | None:
    """
    Return a Cookie request header value for an NRK browser session.

    Accepts a full cookie header, the raw value of NRK's current session cookie,
    or the JSON printed by ``scripts/login.py`` so the value can be copied either
    way.

    :param value: The value supplied by the user.
    """
    if not value:
        return None

    text = value.strip()
    if text.casefold().startswith("cookie:"):
        text = text.split(":", 1)[1].strip()

    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as err:
            msg = "The NRK session cookie is not valid JSON"
            raise ValueError(msg) from err
        text = str(
            data.get("session_cookie")
            or data.get("cookie")
            or data.get("nrk-auth-v2")
            or data.get("nrk-user-sid")
            or ""
        ).strip()

    if not text:
        return None

    if "=" not in text:
        # A bare session-cookie value is the common thing copied from devtools.
        # nrk-auth-v2 is NRK's current web session cookie.
        return f"nrk-auth-v2={text}"

    return text


class NrkAuth:
    """Exchange a browser session cookie for short-lived NRK access tokens."""

    def __init__(self, session: ClientSession, throttler: ThrottlerManager, cookie: str) -> None:
        """
        Initialize with the aiohttp session and throttler to use.

        :param session: An HTTP session reserved for this account; build it with
            :meth:`for_account` so no other account's cookies can ride along.
        :param throttler: The provider's throttler, which every request goes through.
        :param cookie: A Cookie header value for an logged-in NRK browser session.
        """
        self.session = session
        self.throttler = throttler
        self.cookie = cookie
        self.logger = LOGGER
        self._cached: NrkSession | None = None

    @classmethod
    def for_account(cls, mass: MusicAssistant, throttler: ThrottlerManager, cookie: str) -> NrkAuth:
        """
        Create an NrkAuth with a private HTTP session for one account.

        NRK's session endpoint answers with auth cookies of its own, and on the
        server's shared session the cookie jar would carry them from one
        account's calls into the next account's, making NRK answer as the wrong
        user. Every account therefore gets a session whose jar keeps nothing:
        only the cookie given here is ever sent.

        :param mass: The Music Assistant server the account is used in.
        :param throttler: The throttler, which every request goes through.
        :param cookie: A Cookie header value for an logged-in NRK browser session.
        """
        return cls(create_clientsession(mass, cookie_jar=DummyCookieJar()), throttler, cookie)

    async def close(self) -> None:
        """Close the account's private HTTP session."""
        await self.session.close()

    async def get_session(self) -> NrkSession:
        """
        Return a valid NRK session, refreshing it when it is missing or stale.

        :raises LoginFailed: When NRK does not accept the browser session cookie.
        :raises NrkSessionUnavailable: When NRK cannot be reached to refresh it.
        """
        if self._cached and self._cached.expires_at - TOKEN_EXPIRY_MARGIN > time.time():
            return self._cached

        return await self.verify()

    async def verify(self) -> NrkSession:
        """
        Check the browser session cookie with NRK, ignoring any cached token.

        A successful check refreshes the cached session, so it also serves the
        account calls that follow it.

        :raises LoginFailed: When NRK does not accept the browser session cookie.
        :raises NrkSessionUnavailable: When NRK cannot be reached or answers with
            a server error, which says nothing about the cookie.
        """
        try:
            data = await self._fetch_session()
        except LoginFailed:
            raise
        except TRANSIENT_SESSION_ERRORS as err:
            raise NrkSessionUnavailable(str(err) or err.__class__.__name__) from err

        parsed = _parse_session(data)
        if parsed is None:
            msg = "NRK did not accept the session cookie"
            raise LoginFailed(msg)

        self._cached = parsed
        return parsed

    async def get_access_token(self) -> str:
        """Return a valid NRK access token."""
        return (await self.get_session()).access_token

    async def get_user_id(self) -> str:
        """Return the NRK user id (the token's subject)."""
        return (await self.get_session()).user_id

    @throttle_with_retries
    async def _fetch_session(self) -> dict[str, Any]:
        """
        Fetch a session from NRK's web session refresh endpoint.

        :raises LoginFailed: When NRK rejects the browser session cookie.
        :raises NrkSessionUnavailable: When the endpoint fails server-side.
        """
        async with self.session.post(
            NRK_SESSION_ENDPOINT,
            headers={
                "accept": "application/json",
                "cookie": self.cookie,
                "user-agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
                "x-auth-csrf": "1",
            },
        ) as response:
            if response.status == 429:
                raise RateLimited(
                    "NRK session token endpoint rate limited",
                    backoff_time=parse_retry_after(response.headers.get("Retry-After")),
                )
            if response.status in (401, 403):
                msg = f"NRK rejected the session cookie (HTTP {response.status})"
                raise LoginFailed(msg)
            if response.status != 200:
                # an overloaded or broken endpoint says nothing about the cookie
                msg = f"NRK session endpoint returned HTTP {response.status}"
                raise NrkSessionUnavailable(msg)
            data: dict[str, Any] = await response.json()
            return data


def _parse_session(data: dict[str, Any]) -> NrkSession | None:
    """
    Return the session information in NRK's web session response.

    :param data: The decoded JSON response.
    """
    if data.get("authState") != "loggedIn":
        return None

    access_token = data.get("accessToken") or data.get("access_token")
    user = data.get("userInfo") or data.get("user") or {}
    user_id = user.get("sub") or user.get("userId") or data.get("sub")
    if not isinstance(access_token, str) or not access_token:
        return None
    if not isinstance(user_id, str) or not user_id:
        return None
    display_name = user.get("name") or user.get("given_name")

    return NrkSession(
        access_token=access_token,
        user_id=user_id,
        expires_at=_parse_expiry(data),
        display_name=display_name if isinstance(display_name, str) and display_name else None,
    )


def _parse_expiry(session: dict[str, Any]) -> float:
    """
    Return the epoch time at which the access token expires.

    :param session: The session response from NRK.
    """
    expiry = session.get("expires")
    if isinstance(expiry, int | float):
        # The web client receives epoch milliseconds here.
        return float(expiry) / 1000

    expires_in = session.get("expiresIn")
    if isinstance(expires_in, int | float):
        # The web client computes Date.now() + expiresIn * 1000.
        return time.time() + float(expires_in)

    # If NRK changes the response and omits both fields, refresh once an hour;
    # a too-early refresh is harmless while a too-late one breaks playback.
    return time.time() + 3600


__all__ = ["NrkAuth", "NrkSession", "NrkSessionUnavailable", "normalize_session_cookie"]
