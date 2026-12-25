"""Several NRK accounts as several provider instances, driven through a real server."""

import sys
from typing import TYPE_CHECKING

from music_assistant_models.enums import FlowStepType, ProviderStatus

from music_assistant.mass import MusicAssistant
from nrk_radio import (
    CHECK_LOGIN_TASK_ID,
    CONF_DISPLAY_NAME,
    CONF_SESSION_COOKIE,
    CONF_SIGN_IN,
    NrkRadioProvider,
)
from tests import DOMAIN, FakeSessionEndpoint

if TYPE_CHECKING:
    import pytest

# the server imports this repository's provider under its own namespace, so a loaded
# instance uses a second copy of nrk_radio.auth: the tests point that one at the fake
SERVER_AUTH_MODULE = f"music_assistant.providers.{DOMAIN}.auth"

FREDRIK_COOKIE = "nrk-auth-v2=fredrik"
KAJA_COOKIE = "nrk-auth-v2=kaja"


def _account(name: str) -> dict[str, object]:
    """Return the session endpoint's answer for the given NRK user."""
    return {
        "authState": "loggedIn",
        "accessToken": f"token-{name.lower()}",
        "userInfo": {"sub": f"user-{name.lower()}", "name": name},
        "expiresIn": 3600,
    }


async def _add_account(
    mass: MusicAssistant,
    nrk_session_endpoint: FakeSessionEndpoint,
    monkeypatch: pytest.MonkeyPatch,
    cookie: str,
) -> NrkRadioProvider:
    """Add an instance for the account the cookie belongs to; return its provider."""
    step = await mass.config.setup_provider(DOMAIN)
    assert step.type == FlowStepType.FORM
    monkeypatch.setattr(
        sys.modules[SERVER_AUTH_MODULE], "NRK_SESSION_ENDPOINT", nrk_session_endpoint.url()
    )
    step = await mass.config.submit_setup_flow(
        step.flow_id, {CONF_SIGN_IN: True, CONF_SESSION_COOKIE: cookie}
    )
    assert step.type == FlowStepType.FINISH
    assert step.result is not None
    provider = mass.get_provider(str(step.result["instance_id"]), provider_type=NrkRadioProvider)
    assert provider is not None
    return provider


async def test_each_account_is_its_own_instance(
    mass: MusicAssistant, nrk_session_endpoint: FakeSessionEndpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two accounts add as two instances that keep their sessions and names apart."""
    nrk_session_endpoint.by_cookie[FREDRIK_COOKIE] = _account("Fredrik")
    nrk_session_endpoint.by_cookie[KAJA_COOKIE] = _account("Kaja")

    fredrik = await _add_account(mass, nrk_session_endpoint, monkeypatch, FREDRIK_COOKIE)
    kaja = await _add_account(mass, nrk_session_endpoint, monkeypatch, KAJA_COOKIE)

    # each instance signed in as its own account
    assert fredrik.instance_id != kaja.instance_id
    assert fredrik.user_id == "user-fredrik"
    assert kaja.user_id == "user-kaja"

    # the instances carry their account's name, so the UI can tell them apart
    assert fredrik.instance_name_postfix == "Fredrik"
    assert kaja.instance_name_postfix == "Kaja"

    # each account has its own scheduled login check
    tasks = {task.id for task in mass.tasks.list_tasks()}
    assert f"{CHECK_LOGIN_TASK_ID}_{fredrik.instance_id}" in tasks
    assert f"{CHECK_LOGIN_TASK_ID}_{kaja.instance_id}" in tasks

    # the options of each instance show whose account it holds
    entries = await mass.config.get_provider_config_entries(kaja.instance_id)
    label = next(entry for entry in entries if entry.key == "signed_in_as")
    assert label.translation_params == ["Kaja"]
    assert mass.config.get_provider_setup_value(kaja.instance_id, CONF_DISPLAY_NAME) == "Kaja"

    # an expired cookie flags only the account it belongs to
    nrk_session_endpoint.by_cookie[KAJA_COOKIE] = {"authState": "loggedOut"}
    await kaja._check_nrk_login()

    kaja_conf = await mass.config.get_provider_config(kaja.instance_id)
    fredrik_conf = await mass.config.get_provider_config(fredrik.instance_id)
    assert kaja_conf.status == ProviderStatus.AUTH_REQUIRED
    assert fredrik_conf.status == ProviderStatus.LOADED
