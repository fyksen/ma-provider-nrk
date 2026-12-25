"""Tests of the provider, loaded by a real server and run against the live NRK API."""

import aiohttp
import pytest
from aiohttp import ClientSession
from music_assistant_models.enums import FlowStepType, MediaType, ProviderTier
from music_assistant_models.errors import MediaNotFoundError
from music_assistant_models.media_items import Podcast

from music_assistant.mass import MusicAssistant
from music_assistant.models.music_provider import MusicProvider
from tests import DOMAIN


async def test_provider_loads(mass: MusicAssistant) -> None:
    """The server loads the provider from this repository as a community provider."""
    assert mass.get_provider_manifest(DOMAIN).tier == ProviderTier.COMMUNITY


async def test_browse_search_and_stream(mass: MusicAssistant) -> None:
    """An added provider browses, searches and streams an episode."""
    step = await mass.config.setup_provider(DOMAIN)
    assert step.type == FlowStepType.FORM
    step = await mass.config.submit_setup_flow(step.flow_id, {"sign_in": False})
    assert step.type == FlowStepType.FINISH
    assert step.result is not None
    provider = mass.get_provider(step.result["instance_id"])
    assert isinstance(provider, MusicProvider)
    base = f"{provider.instance_id}://"

    # the eleven categories of NRK's own podcast menu
    root = await provider.browse(base)
    assert len(root) == 11

    # a small category arrives as one list of podcasts with artwork
    sport = await provider.browse(f"{base}sport")
    assert len(sport) > 50
    sport_podcasts = [item for item in sport if isinstance(item, Podcast)]
    assert sport_podcasts
    assert all(podcast.metadata.images for podcast in sport_podcasts[:10])

    # a large one is split by initial letter, and a letter drills into podcasts
    letters = await provider.browse(f"{base}hoerespill")
    assert 5 < len(letters) < 40
    drilldown = await provider.browse(f"{base}hoerespill/K")
    assert drilldown
    assert drilldown[0].media_type == MediaType.PODCAST

    # search finds a known podcast
    result = await provider.search("krim", [MediaType.PODCAST], limit=10)
    assert result.podcasts
    assert any(
        isinstance(podcast, Podcast) and podcast.metadata.description for podcast in result.podcasts
    )
    empty = await provider.search("krim", [MediaType.TRACK], limit=5)
    assert not empty.podcasts

    # both podcast shapes resolve with episodes, newest episode first
    async with aiohttp.ClientSession() as session:
        await _exercise(provider, session, "krimrommet")
        await _exercise(provider, session, "krig_og_fred 11-september")

    # a missing podcast surfaces as MediaNotFoundError, not a dead provider
    with pytest.raises(MediaNotFoundError):
        await provider.get_podcast("no_such_series_xyz")


async def _exercise(provider: MusicProvider, session: ClientSession, podcast_id: str) -> None:
    """Resolve a podcast of either id shape and stream its newest episode."""
    podcast = await provider.get_podcast(podcast_id)
    assert podcast.name
    assert podcast.publisher == "NRK"
    assert podcast.metadata.images

    episodes = [episode async for episode in provider.get_podcast_episodes(podcast_id)]
    assert episodes
    assert all((episode.duration or 0) > 0 for episode in episodes)
    assert all(episode.name for episode in episodes)
    positions = sorted(episode.position for episode in episodes)
    assert positions == list(range(1, len(episodes) + 1))
    newest = max(episodes, key=lambda episode: episode.position)
    assert newest.item_id == episodes[0].item_id

    one = await provider.get_podcast_episode(episodes[0].item_id)
    assert one.item_id == episodes[0].item_id

    details = await provider.get_stream_details(episodes[0].item_id, MediaType.PODCAST_EPISODE)
    assert isinstance(details.path, str)
    assert details.path.startswith("https://")
    assert details.audio_format.content_type == "mp3"
    assert (details.duration or 0) > 0
    assert details.can_seek
    assert details.allow_seek

    async with session.get(details.path, headers={"Range": "bytes=0-2047"}) as response:
        body = await response.read()
        assert response.status in (200, 206)
        assert body[:3] in (b"ID3", b"\xff\xfb", b"\xff\xf3"), body[:3]
