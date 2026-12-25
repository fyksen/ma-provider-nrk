"""The setup flow, session checks and the cookie migration, driven through a real server."""

import sys

import pytest
from music_assistant_models.config_entries import ConfigActionResult
from music_assistant_models.enums import FlowStepType, ProviderStatus
from music_assistant_models.errors import InvalidDataError, LoginFailed

from music_assistant.constants import CONF_PROVIDERS
from music_assistant.mass import MusicAssistant
from nrk_radio import (
    CHECK_LOGIN_TASK_ID,
    CONF_CHECK_LOGIN,
    CONF_DISPLAY_NAME,
    CONF_SESSION_COOKIE,
    CONF_SIGN_IN,
    CONF_USER_ID,
    NrkRadioProvider,
)
from tests import DOMAIN, LOGGED_IN, FakeSessionEndpoint

# the server imports this repository's provider under its own namespace, so a loaded
# instance uses a second copy of nrk_radio.auth: the tests point that one at the fake
SERVER_AUTH_MODULE = f"music_assistant.providers.{DOMAIN}.auth"


async def _sign_in(
    mass: MusicAssistant,
    nrk_session_endpoint: FakeSessionEndpoint,
    monkeypatch: pytest.MonkeyPatch,
    cookie: str,
) -> str:
    """Add an instance through the setup flow with the given cookie; return its id."""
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
    return str(step.result["instance_id"])


async def test_setup_flow_session_checks_and_recovery(
    mass: MusicAssistant, nrk_session_endpoint: FakeSessionEndpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flow signs in; a rejected cookie flags the provider; reconfiguring recovers."""
    instance_id = await _sign_in(mass, nrk_session_endpoint, monkeypatch, "nrk-auth-v2=test")
    task_id = f"{CHECK_LOGIN_TASK_ID}_{instance_id}"

    provider = mass.get_provider(instance_id, provider_type=NrkRadioProvider)
    assert provider is not None
    assert provider.user_id == "user-1"

    # the account is remembered by id and name, the login check is scheduled, and the
    # cookie lives in the setup data - the options surface holds no cookie field
    assert mass.config.get_provider_setup_value(instance_id, CONF_USER_ID) == "user-1"
    assert mass.config.get_provider_setup_value(instance_id, CONF_DISPLAY_NAME) == "User One"
    assert any(task.id == task_id for task in mass.tasks.list_tasks())
    entries = await mass.config.get_provider_config_entries(instance_id)
    assert all(entry.key != CONF_SESSION_COOKIE for entry in entries)
    assert any(entry.key == CONF_CHECK_LOGIN for entry in entries)
    label = next(entry for entry in entries if entry.key == "signed_in_as")
    assert label.translation_params == ["User One"]

    # the manual check passes while NRK accepts the cookie
    result = await provider.handle_config_action(CONF_CHECK_LOGIN)
    assert isinstance(result, ConfigActionResult)
    assert result.message

    # NRK drops the session: the manual check reports it and flags the provider,
    # while the open catalogue keeps working
    nrk_session_endpoint.payload = {"authState": "loggedOut"}
    with pytest.raises(InvalidDataError):
        await provider.handle_config_action(CONF_CHECK_LOGIN)

    conf = await mass.config.get_provider_config(instance_id)
    assert conf.status == ProviderStatus.AUTH_REQUIRED
    assert conf.last_error is not None
    assert conf.last_error.error_code == LoginFailed.error_code

    # a server error during the scheduled check says nothing about the cookie
    nrk_session_endpoint.status = 503
    await provider._check_nrk_login()
    conf = await mass.config.get_provider_config(instance_id)
    assert conf.status == ProviderStatus.AUTH_REQUIRED

    # account calls fail fast instead of calling NRK with a known-bad cookie
    with pytest.raises(LoginFailed):
        async for _podcast in provider.get_library_podcasts():
            pass

    # reconfiguring with a fresh cookie clears the flag
    nrk_session_endpoint.status = 200
    nrk_session_endpoint.payload = dict(LOGGED_IN)
    step = await mass.config.reconfigure_provider(instance_id)
    assert step.type == FlowStepType.FORM
    step = await mass.config.submit_setup_flow(
        step.flow_id, {CONF_SIGN_IN: True, CONF_SESSION_COOKIE: "nrk-auth-v2=fresh"}
    )
    assert step.type == FlowStepType.FINISH

    conf = await mass.config.get_provider_config(instance_id)
    assert conf.status == ProviderStatus.LOADED
    assert conf.last_error is None

    # removing the provider takes the scheduled check with it
    await mass.config.remove_provider_config(instance_id)
    assert all(task.id != task_id for task in mass.tasks.list_tasks())


async def test_setup_flow_rejects_a_bad_cookie(
    mass: MusicAssistant, nrk_session_endpoint: FakeSessionEndpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cookie NRK rejects creates no instance; the form explains and a retry works."""
    nrk_session_endpoint.payload = {"authState": "loggedOut"}
    step = await mass.config.setup_provider(DOMAIN)
    assert step.type == FlowStepType.FORM
    monkeypatch.setattr(
        sys.modules[SERVER_AUTH_MODULE], "NRK_SESSION_ENDPOINT", nrk_session_endpoint.url()
    )

    step = await mass.config.submit_setup_flow(
        step.flow_id, {CONF_SIGN_IN: True, CONF_SESSION_COOKIE: "nrk-auth-v2=bad"}
    )
    assert step.type == FlowStepType.FORM
    assert step.errors

    # a retry with a working cookie goes through
    nrk_session_endpoint.payload = dict(LOGGED_IN)
    step = await mass.config.submit_setup_flow(
        step.flow_id, {CONF_SIGN_IN: True, CONF_SESSION_COOKIE: "nrk-auth-v2=good"}
    )
    assert step.type == FlowStepType.FINISH
    assert step.result is not None
    provider = mass.get_provider(str(step.result["instance_id"]), provider_type=NrkRadioProvider)
    assert provider is not None
    assert provider.user_id == "user-1"


async def test_setup_flow_names_a_multi_value_paste(
    mass: MusicAssistant, nrk_session_endpoint: FakeSessionEndpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A paste of several values at once is named, not reported as a rejected cookie."""
    step = await mass.config.setup_provider(DOMAIN)
    assert step.type == FlowStepType.FORM
    monkeypatch.setattr(
        sys.modules[SERVER_AUTH_MODULE], "NRK_SESSION_ENDPOINT", nrk_session_endpoint.url()
    )

    for bad_paste in (
        "nrk-auth-v2-value-1 nrk-auth-v2-value-2",  # two values pasted together
        "nrk-auth-v2-value UitE8value.67BC61858ED0ED06",  # the opsession row included
    ):
        step = await mass.config.submit_setup_flow(
            step.flow_id, {CONF_SIGN_IN: True, CONF_SESSION_COOKIE: bad_paste}
        )
        assert step.type == FlowStepType.FORM
        assert step.errors

    # a retry with one clean value goes through
    step = await mass.config.submit_setup_flow(
        step.flow_id, {CONF_SIGN_IN: True, CONF_SESSION_COOKIE: "nrk-auth-v2=good"}
    )
    assert step.type == FlowStepType.FINISH
    assert step.result is not None
    provider = mass.get_provider(str(step.result["instance_id"]), provider_type=NrkRadioProvider)
    assert provider is not None
    assert provider.user_id == "user-1"


async def test_anonymous_instance_and_option_migration(
    mass: MusicAssistant, nrk_session_endpoint: FakeSessionEndpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An instance without an account works, and a 0.2.0 option cookie migrates on load."""
    step = await mass.config.setup_provider(DOMAIN)
    assert step.type == FlowStepType.FORM
    monkeypatch.setattr(
        sys.modules[SERVER_AUTH_MODULE], "NRK_SESSION_ENDPOINT", nrk_session_endpoint.url()
    )
    step = await mass.config.submit_setup_flow(
        step.flow_id, {CONF_SIGN_IN: False, CONF_SESSION_COOKIE: ""}
    )
    assert step.type == FlowStepType.FINISH
    assert step.result is not None
    instance_id = str(step.result["instance_id"])

    # no account: no user, no login check task, no signed-in label
    provider = mass.get_provider(instance_id, provider_type=NrkRadioProvider)
    assert provider is not None
    assert provider.user_id is None
    assert all(task.id != f"check_nrk_login_{instance_id}" for task in mass.tasks.list_tasks())
    entries = await mass.config.get_provider_config_entries(instance_id)
    assert all(entry.hidden for entry in entries if entry.key == "signed_in_as")

    # a cookie the 0.2.0 options stored still signs in, and moves to the setup data;
    # the options save path encrypts secure strings, so store it the way it did
    legacy = mass.config.encrypt_string("nrk-auth-v2=legacy")
    mass.config.set(f"{CONF_PROVIDERS}/{instance_id}/values/{CONF_SESSION_COOKIE}", legacy)
    await mass.load_provider_config(await mass.config.get_provider_config(instance_id))

    provider = mass.get_provider(instance_id, provider_type=NrkRadioProvider)
    assert provider is not None
    assert provider.user_id == "user-1"
    assert mass.config.get_provider_setup_value(instance_id, CONF_SESSION_COOKIE) == (
        "nrk-auth-v2=legacy"
    )
    assert mass.config.get_provider_setup_value(instance_id, CONF_USER_ID) == "user-1"
    assert mass.config.get_provider_setup_value(instance_id, CONF_DISPLAY_NAME) == "User One"
    assert not mass.config.get_raw_provider_config_value(instance_id, CONF_SESSION_COOKIE)
