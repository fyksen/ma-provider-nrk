"""
End-to-end exercise of nrk_radio/api.py against the live psapi.

The requests go through the same throttler the provider uses, at its own pace.
"""

from collections.abc import AsyncGenerator

import aiohttp
import pytest
from aiohttp import ClientSession

from music_assistant.helpers.throttle_retry import ThrottlerManager
from nrk_radio.api import (
    CATEGORIES,
    NrkApi,
    NrkApiError,
    NrkNotFoundError,
    image_urls,
    make_episode_id,
    make_podcast_id,
    parse_duration,
    progress_by_episode,
    split_episode_id,
    split_podcast_id,
    stream_url_from_manifest,
)

THROTTLE_PACE = 2  # requests per second, as in NrkRadioProvider.handle_async_init


@pytest.fixture
async def session() -> AsyncGenerator[ClientSession]:
    """Give the tests an aiohttp session, closed with the test."""
    async with aiohttp.ClientSession() as client:
        yield client


@pytest.fixture
def nrk(session: ClientSession) -> NrkApi:
    """Give the tests an API client at the provider's own pace."""
    return NrkApi(session, ThrottlerManager(rate_limit=THROTTLE_PACE, period=1))


# --- pure parsers ------------------------------------------------------------


def test_parse_duration() -> None:
    """ISO-8601 durations parse to whole seconds, junk to 0."""
    assert parse_duration("PT35M53S") == 2153
    assert parse_duration("PT1H2M3S") == 3723
    assert parse_duration("PT0S") == 0
    assert parse_duration(None) == 0
    assert parse_duration("banana") == 0
    assert parse_duration("PT1M2.5S") == 62


def test_progress_by_episode_keys_entries_by_content_id() -> None:
    """A progress listing's entries key by the series|episode content id."""
    listing = {
        "progresses": [
            {"id": "julestemning|l_ep-one", "progress": "finished"},
            {"id": "krimrommet|l_ep-two", "progress": "inProgress"},
        ]
    }
    entries = progress_by_episode(listing)
    assert set(entries) == {"julestemning|l_ep-one", "krimrommet|l_ep-two"}
    assert entries["julestemning|l_ep-one"]["progress"] == "finished"

    assert progress_by_episode({"progresses": []}) == {}
    assert progress_by_episode({}) == {}


def test_item_id_roundtrip() -> None:
    """Podcast and episode ids round-trip, with and without a season."""
    plain = make_podcast_id("krimrommet")
    assert split_podcast_id(plain) == ("krimrommet", None)

    season = make_podcast_id("krig_og_fred", "11-september")
    assert split_podcast_id(season) == ("krig_og_fred", "11-september")

    assert split_episode_id(make_episode_id(season, "l_abc")) == (season, "l_abc")
    assert split_episode_id(make_episode_id(plain, "l_xyz")) == (plain, "l_xyz")


def test_image_urls() -> None:
    """Image urls come back widest first, from either key psapi spells them with."""
    assert image_urls([{"uri": "a", "width": 300}, {"uri": "b", "width": 900}]) == ["b", "a"]
    assert image_urls([{"url": "c", "width": 1}]) == ["c"]
    assert image_urls(None) == []


def test_manifest_parsers() -> None:
    """A geo-blocked or all-encrypted manifest refuses to hand out a stream url."""
    geoblocked = {"playability": "nonPlayable", "availability": {"isGeoBlocked": True}}
    with pytest.raises(NrkApiError, match="only available to listeners in Norway"):
        stream_url_from_manifest(geoblocked)

    encrypted = {
        "playability": "playable",
        "playable": {"assets": [{"url": "x", "encrypted": True}]},
    }
    with pytest.raises(NrkApiError, match="no playable audio"):
        stream_url_from_manifest(encrypted)


# --- live psapi --------------------------------------------------------------


async def test_catalog(nrk: NrkApi) -> None:
    """The main podcast catalogue answers with series and letter counts."""
    data = await nrk.catalog("podcast")
    assert len(data.get("series") or []) > 100
    assert data.get("letters")


async def test_every_category_resolves(nrk: NrkApi) -> None:
    """Every category of CATEGORIES answers with a non-empty catalogue."""
    for category_id, _title in CATEGORIES:
        data = await nrk.catalog(category_id, take=1)
        assert (data.get("totalCount") or 0) > 0, category_id


async def test_letter_filter(nrk: NrkApi) -> None:
    """A letter restricts the catalogue to series whose title starts with it."""
    data = await nrk.catalog("podcast", letter="K", take=5)
    assert len(data.get("series") or []) > 0


async def test_search(nrk: NrkApi) -> None:
    """Search finds the series it is asked for."""
    data = await nrk.search("krimrommet", take=5)
    hits = data.get("results", {}).get("series", {}).get("results") or []
    assert any(hit.get("seriesId") == "krimrommet" for hit in hits)


async def test_standard_series(nrk: NrkApi, session: ClientSession) -> None:
    """A series resolves with episodes, and its newest episode streams as MP3."""
    await _exercise(nrk, session, "krimrommet", None)


async def test_custom_season(nrk: NrkApi, session: ClientSession) -> None:
    """A custom season of an umbrella series stands on its own, like the app shows it."""
    await _exercise(nrk, session, "krig_og_fred", "11-september")


async def test_not_found(nrk: NrkApi) -> None:
    """An unknown series raises the error the provider maps to MediaNotFoundError."""
    with pytest.raises(NrkNotFoundError):
        await nrk.series("this_series_does_not_exist_xyz")


async def _exercise(
    nrk: NrkApi, session: ClientSession, series_id: str, season_id: str | None
) -> None:
    """Resolve a series or season, list its episodes and stream the newest one."""
    data = await nrk.series(series_id, season_id)
    source = data.get("series") or data
    titles = source.get("titles") or {}
    assert titles.get("title")
    assert image_urls(source.get("squareImage"))

    episodes = await nrk.episodes(series_id, season_id)
    assert episodes
    assert len({episode["episodeId"] for episode in episodes}) == len(episodes)
    assert all(parse_duration(episode.get("duration")) > 0 for episode in episodes)
    assert all(episode.get("date") for episode in episodes)

    manifest = await nrk.manifest(episodes[0]["episodeId"])
    url = stream_url_from_manifest(manifest)
    assert url.startswith("https://")

    async with session.get(url, headers={"Range": "bytes=0-2047"}) as response:
        body = await response.read()
        assert response.status in (200, 206)
        assert body[:3] in (b"ID3", b"\xff\xfb", b"\xff\xf3"), body[:3]
