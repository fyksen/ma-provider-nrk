"""Several NRK accounts as several provider instances, driven through a real server."""

import sys
from typing import TYPE_CHECKING

from music_assistant_models.enums import FlowStepType, ProviderStatus

from music_assistant.constants import CONF_PROVIDERS
from music_assistant.mass import MusicAssistant
from nrk_radio import (
    CHECK_LOGIN_TASK_ID,
    CONF_DISPLAY_NAME,
    CONF_SESSION_COOKIE,
    CONF_SIGN_IN,
    CONF_USER_ID,
    NrkRadioProvider,
)
from tests import DOMAIN, FakePsapi, FakeSessionEndpoint, progress_entry

if TYPE_CHECKING:
    import pytest
    from music_assistant_models.media_items import PodcastEpisode

# the server imports this repository's provider under its own namespace, so a loaded
# instance uses second copies of nrk_radio.auth and nrk_radio.api: the tests point
# those at the fakes
SERVER_AUTH_MODULE = f"music_assistant.providers.{DOMAIN}.auth"
SERVER_API_MODULE = f"music_assistant.providers.{DOMAIN}.api"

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
    psapi: FakePsapi | None = None,
) -> NrkRadioProvider:
    """Add an instance for the account the cookie belongs to; return its provider."""
    step = await mass.config.setup_provider(DOMAIN)
    assert step.type == FlowStepType.FORM
    monkeypatch.setattr(
        sys.modules[SERVER_AUTH_MODULE], "NRK_SESSION_ENDPOINT", nrk_session_endpoint.url()
    )
    if psapi is not None:
        monkeypatch.setattr(sys.modules[SERVER_API_MODULE], "PSAPI_BASE", psapi.url())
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
    """
    Two accounts add as two instances that keep their sessions and names apart.

    The fake endpoint answers with auth cookies of its own and trusts them above
    the pasted one, like the real NRK: on a session whose cookie jar keeps them,
    the second account would come back as the first. The accounts each get a
    session of their own, whose jar keeps nothing.
    """
    nrk_session_endpoint.by_cookie["fredrik"] = _account("Fredrik")
    nrk_session_endpoint.by_cookie["kaja"] = _account("Kaja")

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
    nrk_session_endpoint.by_cookie["kaja"] = {"authState": "loggedOut"}
    await kaja._check_nrk_login()

    kaja_conf = await mass.config.get_provider_config(kaja.instance_id)
    fredrik_conf = await mass.config.get_provider_config(fredrik.instance_id)
    assert kaja_conf.status == ProviderStatus.AUTH_REQUIRED
    assert fredrik_conf.status == ProviderStatus.LOADED


async def test_episode_listings_show_each_accounts_progress(
    mass: MusicAssistant, nrk_session_endpoint: FakeSessionEndpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Episode listings mark episodes with the asking account's NRK progress."""
    psapi = FakePsapi()
    psapi.series["julestemning"] = {
        "series": {"titles": {"title": "Julestemning med Live og Ronny"}, "episodeCount": 2}
    }
    psapi.episodes["julestemning"] = [
        {
            "episodeId": "l_ep-one",
            "titles": {"title": "Episode one", "subtitle": "played around"},
            "duration": "PT33M42S",
            "date": "2026-12-20T10:00:00Z",
        },
        {
            "episodeId": "l_ep-two",
            "titles": {"title": "Episode two", "subtitle": "never played"},
            "duration": "PT20M",
            "date": "2026-12-21T10:00:00Z",
        },
    ]
    psapi.progress["user-fredrik"] = [
        progress_entry("julestemning", "l_ep-one", "finished", "PT33M42S")
    ]
    psapi.progress["user-kaja"] = [
        progress_entry("julestemning", "l_ep-one", "inProgress", "PT15M27S")
    ]
    nrk_session_endpoint.by_cookie["fredrik"] = _account("Fredrik")
    nrk_session_endpoint.by_cookie["kaja"] = _account("Kaja")
    await psapi.server.start_server()
    try:
        fredrik = await _add_account(mass, nrk_session_endpoint, monkeypatch, FREDRIK_COOKIE, psapi)
        kaja = await _add_account(mass, nrk_session_endpoint, monkeypatch, KAJA_COOKIE, psapi)

        fredrik_episodes = [
            episode async for episode in fredrik.get_podcast_episodes("julestemning")
        ]
        kaja_episodes = [episode async for episode in kaja.get_podcast_episodes("julestemning")]
        assert [ep.item_id for ep in fredrik_episodes] == [ep.item_id for ep in kaja_episodes]

        def by_episode_id(
            episodes: list[PodcastEpisode],
        ) -> dict[str, PodcastEpisode]:
            return {ep.item_id.rsplit(" ", 1)[1]: ep for ep in episodes}

        fredrik_by_id = by_episode_id(fredrik_episodes)
        kaja_by_id = by_episode_id(kaja_episodes)

        # each listing marks the episodes with its own account's NRK progress
        assert fredrik_by_id["l_ep-one"].fully_played is True
        assert kaja_by_id["l_ep-one"].fully_played is False
        assert kaja_by_id["l_ep-one"].resume_position_ms == (15 * 60 + 27) * 1000
        assert kaja_by_id["l_ep-one"].resume_position_timestamp is not None
        # an episode with no NRK history keeps Music Assistant's own state
        assert kaja_by_id["l_ep-two"].fully_played is None
        assert kaja_by_id["l_ep-two"].resume_position_ms is None
    finally:
        await psapi.server.close()


async def test_stale_identity_heals_on_load(
    mass: MusicAssistant, nrk_session_endpoint: FakeSessionEndpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An identity stored from another account's cookies corrects itself on load."""
    nrk_session_endpoint.by_cookie["kaja"] = _account("Kaja")
    kaja = await _add_account(mass, nrk_session_endpoint, monkeypatch, KAJA_COOKIE)
    instance_id = kaja.instance_id

    # corrupt the stored identity the way a contaminated cookie jar once wrote it
    mass.config.set(
        f"{CONF_PROVIDERS}/{instance_id}/setup_data/{CONF_USER_ID}",
        mass.config.encrypt_string("user-fredrik"),
    )
    mass.config.set(
        f"{CONF_PROVIDERS}/{instance_id}/setup_data/{CONF_DISPLAY_NAME}",
        mass.config.encrypt_string("Fredrik"),
    )
    await mass.load_provider_config(await mass.config.get_provider_config(instance_id))

    # the session proves whose account it is, and the stored identity follows it
    reloaded = mass.get_provider(instance_id, provider_type=NrkRadioProvider)
    assert reloaded is not None
    assert reloaded.user_id == "user-kaja"
    assert reloaded.instance_name_postfix == "Kaja"
    assert mass.config.get_provider_setup_value(instance_id, CONF_USER_ID) == "user-kaja"
    assert mass.config.get_provider_setup_value(instance_id, CONF_DISPLAY_NAME) == "Kaja"
