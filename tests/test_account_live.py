"""Live account tests, run only when NRK_SESSION_COOKIE is set."""

from __future__ import annotations

import os

import pytest
from aiohttp import ClientSession

from music_assistant.helpers.throttle_retry import ThrottlerManager
from nrk_radio.api import NrkApi
from nrk_radio.auth import NrkAuth, normalize_session_cookie

pytestmark = pytest.mark.skipif(
    not os.getenv("NRK_SESSION_COOKIE"),
    reason="set NRK_SESSION_COOKIE to run the live NRK account test",
)


async def test_account_session_and_favourites() -> None:
    """A browser session cookie yields a user id and a favourites response."""
    cookie = normalize_session_cookie(os.environ["NRK_SESSION_COOKIE"])
    assert cookie is not None

    async with ClientSession() as session:
        throttler = ThrottlerManager(rate_limit=1, period=1)
        auth = NrkAuth(session, throttler, cookie)
        account = await auth.get_session()
        assert account.user_id
        assert account.access_token

        api = NrkApi(session, throttler, auth)
        favourites = await api.favourites(account.user_id)
        assert isinstance(favourites.get("favourites"), list)
