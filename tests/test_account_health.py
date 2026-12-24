"""The manual and scheduled NRK session checks, driven through a real server."""

import sys

import pytest
from music_assistant_models.config_entries import ConfigActionResult
from music_assistant_models.enums import ProviderStatus
from music_assistant_models.errors import InvalidDataError, LoginFailed

from music_assistant.mass import MusicAssistant
from nrk_radio import CHECK_LOGIN_TASK_ID, CONF_CHECK_LOGIN, NrkRadioProvider
from tests import DOMAIN, LOGGED_IN, FakeSessionEndpoint


async def test_session_checks_flag_and_recover(
    mass: MusicAssistant, nrk_session_endpoint: FakeSessionEndpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rejected cookie flags the provider as needing a new one; a working one clears it."""
    step = await mass.config.setup_provider(DOMAIN)
    assert step.result is not None
    instance_id = step.result["instance_id"]
    task_id = f"{CHECK_LOGIN_TASK_ID}_{instance_id}"

    # the server imports this repository's provider under its own namespace, so the
    # loaded instance uses a second copy of nrk_radio.auth: point that one at the fake
    provider = mass.get_provider(instance_id, provider_type=NrkRadioProvider)
    assert provider is not None
    server_auth = sys.modules[f"{type(provider).__module__}.auth"]
    monkeypatch.setattr(server_auth, "NRK_SESSION_ENDPOINT", nrk_session_endpoint.url())

    # saving a session cookie reloads the provider; the reload is deferred a second,
    # so drive it now with the config the save produced
    await mass.config.save_provider_config(
        DOMAIN, {"session_cookie": "nrk-auth-v2=test"}, instance_id
    )
    await mass.load_provider_config(await mass.config.get_provider_config(instance_id))

    provider = mass.get_provider(instance_id, provider_type=NrkRadioProvider)
    assert provider is not None
    assert provider.user_id == "user-1"

    # a session cookie puts the check on a schedule and a check button in the settings
    assert any(task.id == task_id for task in mass.tasks.list_tasks())
    entries = await mass.config.get_provider_config_entries(instance_id)
    assert any(entry.key == CONF_CHECK_LOGIN for entry in entries)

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

    # the scheduled check clears the flag once the session works again
    nrk_session_endpoint.status = 200
    nrk_session_endpoint.payload = dict(LOGGED_IN)
    await provider._check_nrk_login()
    conf = await mass.config.get_provider_config(instance_id)
    assert conf.status == ProviderStatus.LOADED
    assert conf.last_error is None

    # a reload with a fresh cookie also drops a flag an earlier run left behind
    nrk_session_endpoint.payload = {"authState": "loggedOut"}
    await provider._check_nrk_login()
    nrk_session_endpoint.payload = dict(LOGGED_IN)
    await mass.config.save_provider_config(
        DOMAIN, {"session_cookie": "nrk-auth-v2=fresh"}, instance_id
    )
    await mass.load_provider_config(await mass.config.get_provider_config(instance_id))

    conf = await mass.config.get_provider_config(instance_id)
    assert conf.status == ProviderStatus.LOADED
    assert conf.last_error is None

    # removing the provider takes the scheduled check with it
    await mass.config.remove_provider_config(instance_id)
    assert all(task.id != task_id for task in mass.tasks.list_tasks())
