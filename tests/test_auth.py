"""Unit tests for NRK account cookie and session handling."""

import json
from collections.abc import AsyncGenerator

import pytest
from aiohttp import ClientSession
from music_assistant_models.errors import LoginFailed

import nrk_radio.auth as auth_module
from music_assistant.helpers.throttle_retry import ThrottlerManager
from nrk_radio.api import format_duration
from nrk_radio.auth import NrkAuth, NrkSessionUnavailable, normalize_session_cookie
from tests import LOGGED_IN, FakeSessionEndpoint


@pytest.fixture
async def session() -> AsyncGenerator[ClientSession]:
    """Give the tests an aiohttp session, closed with the test."""
    async with ClientSession() as client:
        yield client


@pytest.fixture
def auth(
    session: ClientSession,
    nrk_session_endpoint: FakeSessionEndpoint,
    monkeypatch: pytest.MonkeyPatch,
) -> NrkAuth:
    """Give the tests an NrkAuth pointed at the fake session endpoint."""
    monkeypatch.setattr(auth_module, "NRK_SESSION_ENDPOINT", nrk_session_endpoint.url())
    return NrkAuth(session, ThrottlerManager(rate_limit=10), "nrk-auth-v2=test")


def test_session_cookie_accepts_raw_value() -> None:
    """A bare nrk-auth-v2 value copied from devtools becomes a Cookie header."""
    assert normalize_session_cookie("abc123") == "nrk-auth-v2=abc123"


def test_session_cookie_accepts_full_header() -> None:
    """A complete Cookie header is passed through unchanged."""
    value = "nrk-auth-v2=abc123; nrk-auth-h=def456; nrk.opsession=ghi789"
    assert normalize_session_cookie(f"Cookie: {value}") == value


def test_session_cookie_accepts_helper_json() -> None:
    """The JSON shape printed by the login helper is accepted."""
    value = "nrk-auth-v2=abc123; nrk-auth-h=def456"
    text = json.dumps({"session_cookie": value})
    assert normalize_session_cookie(text) == value


def test_session_cookie_rejects_empty_helper_json() -> None:
    """Helper JSON without a cookie becomes no cookie, not an invalid header."""
    assert normalize_session_cookie(json.dumps({"other": "value"})) is None


def test_format_duration_matches_nrk_api() -> None:
    """Seconds are encoded as the ISO-8601 durations NRK's account API expects."""
    assert format_duration(0) == "PT0S"
    assert format_duration(62) == "PT1M2S"
    assert format_duration(3723) == "PT1H2M3S"
    assert format_duration(-1) == "PT0S"


async def test_verify_returns_and_caches_a_valid_session(
    auth: NrkAuth, nrk_session_endpoint: FakeSessionEndpoint
) -> None:
    """A logged-in answer yields the session, which then serves later calls."""
    result = await auth.verify()

    assert result.user_id == "user-1"
    assert result.access_token == LOGGED_IN["accessToken"]
    assert nrk_session_endpoint.request_count == 1

    # the fresh session is cached, so the account calls that follow do not re-ask
    cached = await auth.get_session()
    assert cached == result
    assert nrk_session_endpoint.request_count == 1


async def test_verify_rejects_a_logged_out_session(
    auth: NrkAuth, nrk_session_endpoint: FakeSessionEndpoint
) -> None:
    """A logged-out answer rejects the cookie and caches nothing."""
    nrk_session_endpoint.payload = {"authState": "loggedOut"}

    with pytest.raises(LoginFailed):
        await auth.verify()

    # nothing was cached, so a later check asks NRK again
    with pytest.raises(LoginFailed):
        await auth.get_session()
    assert nrk_session_endpoint.request_count == 2


async def test_verify_rejects_an_unauthorized_cookie(
    auth: NrkAuth, nrk_session_endpoint: FakeSessionEndpoint
) -> None:
    """An HTTP 401 is a rejected cookie, not a transient failure."""
    nrk_session_endpoint.status = 401

    with pytest.raises(LoginFailed):
        await auth.verify()


async def test_verify_treats_a_server_error_as_transient(
    auth: NrkAuth, nrk_session_endpoint: FakeSessionEndpoint
) -> None:
    """An HTTP 500 says nothing about the cookie, so it must not reject it."""
    nrk_session_endpoint.status = 500

    with pytest.raises(NrkSessionUnavailable):
        await auth.verify()


async def test_verify_treats_an_unreachable_endpoint_as_transient(
    session: ClientSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A connection failure is transient, not a rejected cookie."""
    # port 1 on the loopback interface: nothing listens there, so connecting fails
    monkeypatch.setattr(auth_module, "NRK_SESSION_ENDPOINT", "http://127.0.0.1:1/session")
    auth = NrkAuth(session, ThrottlerManager(rate_limit=10), "nrk-auth-v2=test")

    with pytest.raises(NrkSessionUnavailable):
        await auth.verify()
