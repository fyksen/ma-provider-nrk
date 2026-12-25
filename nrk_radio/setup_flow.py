"""
Setup flow for the NRK Radio provider.

Signing in to an NRK account is optional. NRK accepts logins only through its own
browser page, so an account is linked by pasting the session cookie of a browser
logged in to radio.nrk.no. The flow checks the cookie against NRK before storing
it, and remembers the account's name so instances of several accounts can be told
apart.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType
from music_assistant_models.errors import LoginFailed

from music_assistant.helpers.throttle_retry import ThrottlerManager
from music_assistant.models.setup_flow import SetupFlowError

from . import CONF_DISPLAY_NAME, CONF_SESSION_COOKIE, CONF_SIGN_IN, CONF_USER_ID
from .auth import NrkAuth, NrkSessionUnavailable, normalize_session_cookie

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ConfigValueType

    from music_assistant.models.setup_flow import SetupSession

# the shape of one bare nrk-auth-v2 value: a contiguous run of cookie characters
BARE_COOKIE_VALUE = re.compile(r"[A-Za-z0-9_-]+")


async def run_setup(session: SetupSession) -> None:
    """
    Run the setup flow: optionally link an NRK account, then create the provider.

    :param session: The setup session driving the flow.
    """
    errors: dict[str, str | SetupFlowError] | None = None
    signed_in = bool(session.context.setup_data.get(CONF_SESSION_COOKIE))
    while True:
        values = await session.form(
            [
                ConfigEntry(
                    key=CONF_SIGN_IN,
                    type=ConfigEntryType.BOOLEAN,
                    required=False,
                    default_value=signed_in,
                ),
                ConfigEntry(
                    key=CONF_SESSION_COOKIE,
                    type=ConfigEntryType.SECURE_STRING,
                    required=False,
                ),
            ],
            step_id="user",
            errors=errors,
        )
        try:
            if values[CONF_SIGN_IN]:
                collected = await _sign_in_data(session, str(values.get(CONF_SESSION_COOKIE) or ""))
            else:
                # finishing without an account keeps the open catalogue only
                collected = {CONF_SESSION_COOKIE: None, CONF_USER_ID: None, CONF_DISPLAY_NAME: None}
            await session.finish(collected)
        except SetupFlowError as err:
            errors = {"base": err}
        else:
            return


async def _sign_in_data(session: SetupSession, raw_cookie: str) -> dict[str, ConfigValueType]:
    """
    Return the setup data of the account the pasted cookie belongs to.

    :param session: The setup session driving the flow.
    :param raw_cookie: The cookie value as the user pasted it.
    :raises SetupFlowError: When no usable cookie was pasted, or NRK refuses it.
    """
    raw = raw_cookie.strip()
    if "=" not in raw and not BARE_COOKIE_VALUE.fullmatch(raw):
        # several values pasted in one go, or the row next to the cookie: the
        # values NRK accepts never hold a separator or a dot
        raise SetupFlowError(
            "This is not one single nrk-auth-v2 value; copy only the Value of the "
            "nrk-auth-v2 cookie and paste nothing around it",
            translation_key="cookie_not_single_value",
        )
    try:
        cookie = normalize_session_cookie(raw)
    except ValueError as err:
        raise SetupFlowError(str(err)) from err
    if cookie is None:
        raise SetupFlowError(
            "Paste the Cookie header printed by a helper script to sign in",
            translation_key="cookie_missing",
        )

    # check the cookie with NRK before anything is stored, so a typo never leaves
    # the user with an instance that cannot load; the account gets a session of
    # its own, whose empty cookie jar keeps other accounts' cookies out
    auth = NrkAuth.for_account(session.mass, ThrottlerManager(rate_limit=10, period=1), cookie)
    try:
        account = await auth.verify()
    except LoginFailed as err:
        raise SetupFlowError(
            f"NRK did not accept the session cookie: {err}",
            translation_key="cookie_rejected",
        ) from err
    except NrkSessionUnavailable as err:
        raise SetupFlowError(
            f"NRK could not be reached to check the session cookie: {err}",
            translation_key="nrk_unreachable",
        ) from err
    finally:
        await auth.close()

    return {
        CONF_SESSION_COOKIE: cookie,
        CONF_USER_ID: account.user_id,
        CONF_DISPLAY_NAME: account.display_name,
    }


__all__ = ["run_setup"]
