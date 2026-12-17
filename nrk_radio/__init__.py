"""
NRK Radio podcast provider for Music Assistant.

Serves the podcast catalogue of NRK, the Norwegian public broadcaster, through the
same public API its own apps use. No account is needed: the catalogue is open and
episodes are plain MP3 files.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import (
    ConfigEntryType,
    ContentType,
    ImageType,
    MediaType,
    ProviderFeature,
    StreamType,
)
from music_assistant_models.errors import MediaNotFoundError, UnplayableMediaError
from music_assistant_models.media_items import (
    AudioFormat,
    BrowseFolder,
    ItemMapping,
    MediaItemImage,
    MediaItemType,
    Podcast,
    PodcastEpisode,
    ProviderMapping,
    SearchResults,
    UniqueList,
)
from music_assistant_models.streamdetails import StreamDetails

from music_assistant.constants import CONF_ENTRY_LIBRARY_SYNC_PODCASTS
from music_assistant.controllers.cache import use_cache
from music_assistant.helpers.podcast_parsers import rank_episodes_by_date
from music_assistant.helpers.throttle_retry import ThrottlerManager
from music_assistant.models.music_provider import MusicProvider

from .api import (
    CATEGORIES,
    CATEGORY_TITLES,
    NrkApi,
    NrkApiError,
    NrkNotFoundError,
    duration_from_manifest,
    image_urls,
    make_episode_id,
    make_podcast_id,
    parse_duration,
    split_episode_id,
    split_podcast_id,
    stream_url_from_manifest,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Sequence

    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

CONF_MAX_EPISODES = "max_episodes"

# Catalogues bigger than this are broken up by initial letter when browsing, so a
# category like Lyddrama (1000+ series) does not arrive as one endless list.
LETTER_BROWSE_THRESHOLD = 250

CACHE_CATALOG = 3600 * 12
CACHE_SERIES = 3600 * 6
CACHE_SEARCH = 3600 * 24

SUPPORTED_FEATURES = {
    ProviderFeature.BROWSE,
    ProviderFeature.SEARCH,
    # NRK's own favourites need a logged-in account. As with the other podcast
    # providers, "library" here means the podcasts the user added within MA.
    ProviderFeature.LIBRARY_PODCASTS,
}

CONF_ENTRY_LIBRARY_SYNC_PODCASTS_HIDDEN = ConfigEntry.from_dict(
    {
        **CONF_ENTRY_LIBRARY_SYNC_PODCASTS.to_dict(),
        "hidden": True,
        "default_value": True,
    }
)


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize provider(instance) with given configuration."""
    return NrkRadioProvider(mass, manifest, config, SUPPORTED_FEATURES)


class NrkRadioProvider(MusicProvider):
    """Podcast provider for NRK Radio."""

    api: NrkApi
    throttler: ThrottlerManager

    @property
    def is_streaming_provider(self) -> bool:
        """Return True if the provider is a streaming provider."""
        return True

    @property
    def max_concurrent_streams(self) -> None:
        """Allow unlimited concurrent upstream source streams."""
        return None

    async def handle_async_init(self) -> None:
        """Handle async initialization of the provider."""
        # psapi publishes no limit; it serves NRK's own national apps and answers a
        # ~10 requests/s walk without a single 429, so pace politely but briskly
        self.throttler = ThrottlerManager(rate_limit=10, period=1)
        self.api = NrkApi(self.mass.http_session, self.throttler)
        self.max_episodes = int(str(self.config.get_value(CONF_MAX_EPISODES) or 0))

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return Config entries to setup this provider."""
        return (
            CONF_ENTRY_LIBRARY_SYNC_PODCASTS_HIDDEN,
            ConfigEntry(
                key=CONF_MAX_EPISODES,
                type=ConfigEntryType.INTEGER,
                required=False,
                default_value=0,
            ),
        )

    # --- search -------------------------------------------------------------

    @use_cache(CACHE_SEARCH)
    async def search(
        self, search_query: str, media_types: list[MediaType], limit: int = 10
    ) -> SearchResults:
        """Perform search on musicprovider."""
        if MediaType.PODCAST not in media_types:
            return SearchResults()
        data = await self.api.search(search_query, take=max(limit, 1))
        series = data.get("results", {}).get("series", {}).get("results") or []
        podcasts = []
        for entry in series:
            # the radio catalogue also holds ordinary radio series; only podcasts
            # and custom seasons resolve through the podcast endpoints
            if entry.get("type") not in ("podcast", "customSeason"):
                continue
            podcasts.append(self._parse_search_hit(entry))
        return SearchResults(podcasts=podcasts)

    # --- library ------------------------------------------------------------

    async def get_library_podcasts(self) -> AsyncGenerator[Podcast]:
        """
        Retrieve the podcasts in the library.

        NRK's own favourites are tied to an account, so the provider has no library of
        its own. What syncs here are the podcasts the user added to MA from search or
        browse, refreshed so titles, artwork and episode counts stay current.
        """
        library_items = await self.mass.music.podcasts.get_library_items_by_prov_id(
            provider_instance=self.instance_id
        )
        for item in library_items:
            mapping = next(
                (m for m in item.provider_mappings if m.provider_instance == self.instance_id),
                None,
            )
            if mapping is None:
                continue
            try:
                yield await self.get_podcast(mapping.item_id)
            except (NrkApiError, MediaNotFoundError) as err:
                # never let a hiccup at NRK's end drop the podcast from the library
                self.logger.warning("Could not refresh podcast %s: %s", item.name, err)
                item.item_id = mapping.item_id
                item.provider_mappings = {mapping}
                yield item

    # --- podcasts and episodes ----------------------------------------------

    async def get_podcast(self, prov_podcast_id: str) -> Podcast:
        """Get full podcast details by id."""
        series_id, season_id = split_podcast_id(prov_podcast_id)
        data = await self._get_series(series_id, season_id)
        return self._parse_podcast(prov_podcast_id, data)

    async def get_podcast_episodes(self, prov_podcast_id: str) -> AsyncGenerator[PodcastEpisode]:
        """Get all PodcastEpisodes for given podcast id."""
        for episode in await self._get_episodes(prov_podcast_id):
            yield episode

    async def get_podcast_episode(self, prov_episode_id: str) -> PodcastEpisode:
        """Get (full) podcast episode details by id."""
        podcast_id, episode_id = split_episode_id(prov_episode_id)
        for episode in await self._get_episodes(podcast_id):
            if episode.item_id == prov_episode_id:
                return episode
        raise MediaNotFoundError(f"Episode not found: {episode_id}")

    async def _get_episodes(self, prov_podcast_id: str) -> list[PodcastEpisode]:
        """Return every episode of a podcast, ordered as NRK lists them (newest first)."""
        series_id, season_id = split_podcast_id(prov_podcast_id)
        raw_episodes = await self._get_episode_list(series_id, season_id)
        podcast = await self.get_podcast(prov_podcast_id)
        mapping = ItemMapping.from_item(podcast)
        # NRK lists episodes newest first; MA numbers them oldest to newest
        positions = rank_episodes_by_date([ep.get("date") for ep in raw_episodes])
        return [
            self._parse_episode(prov_podcast_id, raw, position, mapping)
            for position, raw in zip(positions, raw_episodes, strict=True)
        ]

    # --- streaming ----------------------------------------------------------

    async def get_stream_details(self, item_id: str, media_type: MediaType) -> StreamDetails:
        """Get streamdetails for a podcast episode."""
        _, episode_id = split_episode_id(item_id)
        try:
            manifest = await self.api.manifest(episode_id)
            stream_url = stream_url_from_manifest(manifest)
        except NrkNotFoundError as err:
            raise MediaNotFoundError(f"Episode not found: {episode_id}") from err
        except NrkApiError as err:
            raise UnplayableMediaError(str(err)) from err
        return StreamDetails(
            provider=self.instance_id,
            item_id=item_id,
            audio_format=AudioFormat(content_type=ContentType.try_parse(stream_url)),
            media_type=MediaType.PODCAST_EPISODE,
            stream_type=StreamType.HTTP,
            path=stream_url,
            duration=duration_from_manifest(manifest),
            can_seek=True,
            allow_seek=True,
        )

    # --- browse -------------------------------------------------------------

    async def browse(self, path: str) -> Sequence[MediaItemType | ItemMapping | BrowseFolder]:
        """Browse this provider's items."""
        subpath = path.split("://", 1)[1] if "://" in path else ""
        parts = [part for part in subpath.split("/") if part]
        if not parts:
            return self._browse_root()
        category = parts[0]
        if category not in CATEGORY_TITLES:
            raise MediaNotFoundError(f"Unknown browse path: {path}")
        letter = parts[1] if len(parts) > 1 else None
        return await self._browse_category(category, letter)

    def _browse_root(self) -> list[BrowseFolder]:
        """Return one folder per NRK category."""
        return [
            BrowseFolder(
                item_id=category_id,
                provider=self.instance_id,
                path=f"{self.instance_id}://{category_id}",
                name=title,
            )
            for category_id, title in CATEGORIES
        ]

    async def _browse_category(
        self, category: str, letter: str | None
    ) -> list[MediaItemType | BrowseFolder]:
        """Return the podcasts of a category, split by initial letter when it is large."""
        data = await self._get_catalog(category, letter)
        if (
            letter is None
            and (data.get("totalCount") or 0) > LETTER_BROWSE_THRESHOLD
            and (letters := data.get("letters"))
        ):
            return [
                BrowseFolder(
                    item_id=f"{category}-{entry['letter']}",
                    provider=self.instance_id,
                    path=f"{self.instance_id}://{category}/{entry['letter']}",
                    name=str(entry["letter"]),
                )
                for entry in letters
                if entry.get("count")
            ]
        return [self._parse_catalog_entry(entry) for entry in data.get("series") or []]

    # --- cached psapi calls -------------------------------------------------

    @use_cache(CACHE_CATALOG)
    async def _get_catalog(self, category: str, letter: str | None) -> dict[str, Any]:
        return await self.api.catalog(category, letter)

    @use_cache(CACHE_SERIES)
    async def _get_series(self, series_id: str, season_id: str | None) -> dict[str, Any]:
        try:
            return await self.api.series(series_id, season_id)
        except NrkNotFoundError as err:
            raise MediaNotFoundError(f"Podcast not found: {series_id}") from err

    @use_cache(CACHE_SERIES)
    async def _get_episode_list(
        self, series_id: str, season_id: str | None
    ) -> list[dict[str, Any]]:
        try:
            # a cap stops the paging early: a long-running series holds thousands of
            # episodes, and its oldest pages are not worth the walk
            episodes = await self.api.episodes(
                series_id, season_id, limit=self.max_episodes or None
            )
        except NrkNotFoundError as err:
            raise MediaNotFoundError(f"Podcast not found: {series_id}") from err
        if self.max_episodes > 0:
            # NRK lists newest first, so a cap keeps the most recent episodes
            return episodes[: self.max_episodes]
        return episodes

    # --- parsers ------------------------------------------------------------

    def _provider_mapping(self, item_id: str) -> ProviderMapping:
        return ProviderMapping(
            item_id=item_id,
            provider_domain=self.domain,
            provider_instance=self.instance_id,
        )

    def _images(self, *candidates: list[dict[str, Any]] | None) -> UniqueList[MediaItemImage]:
        """Return MA images for the first non-empty NRK image set given."""
        for candidate in candidates:
            if urls := image_urls(candidate):
                return UniqueList(
                    [
                        MediaItemImage(
                            type=ImageType.THUMB,
                            path=url,
                            provider=self.instance_id,
                            remotely_accessible=True,
                        )
                        for url in urls
                    ]
                )
        return UniqueList()

    def _parse_catalog_entry(self, entry: dict[str, Any]) -> Podcast:
        """Parse an entry of a category catalogue listing."""
        item_id = make_podcast_id(entry["seriesId"], entry.get("seasonId"))
        podcast = Podcast(
            item_id=item_id,
            provider=self.instance_id,
            name=entry.get("title") or entry["seriesId"],
            provider_mappings={self._provider_mapping(item_id)},
        )
        podcast.metadata.images = self._images(entry.get("squareImages"), entry.get("images"))
        return podcast

    def _parse_search_hit(self, entry: dict[str, Any]) -> Podcast:
        """Parse a series hit from the search endpoint."""
        item_id = make_podcast_id(entry["seriesId"], entry.get("seasonId"))
        podcast = Podcast(
            item_id=item_id,
            provider=self.instance_id,
            name=entry.get("title") or entry["seriesId"],
            publisher="NRK",
            provider_mappings={self._provider_mapping(item_id)},
        )
        podcast.metadata.description = entry.get("description")
        podcast.metadata.description_language = "no"
        podcast.metadata.images = self._images(entry.get("images_1_1"), entry.get("images"))
        return podcast

    def _parse_podcast(self, item_id: str, data: dict[str, Any]) -> Podcast:
        """Parse a series or custom season catalogue response."""
        # a series nests its fields under `series`; a custom season carries them at the root
        source = data.get("series") or data
        titles = source.get("titles") or {}
        podcast = Podcast(
            item_id=item_id,
            provider=self.instance_id,
            name=titles.get("title") or item_id,
            publisher="NRK",
            total_episodes=source.get("episodeCount"),
            provider_mappings={self._provider_mapping(item_id)},
        )
        podcast.metadata.description = titles.get("subtitle")
        podcast.metadata.description_language = "no"
        podcast.metadata.images = self._images(
            source.get("squareImage"), source.get("image"), source.get("posterImage")
        )
        if (category := source.get("category")) and (name := category.get("name")):
            podcast.metadata.genres = {name}
        return podcast

    def _parse_episode(
        self,
        prov_podcast_id: str,
        entry: dict[str, Any],
        position: int,
        podcast: Podcast | ItemMapping,
    ) -> PodcastEpisode:
        """Parse an episode entry of a series or season listing."""
        item_id = make_episode_id(prov_podcast_id, entry["episodeId"])
        titles = entry.get("titles") or {}
        episode = PodcastEpisode(
            item_id=item_id,
            provider=self.instance_id,
            name=titles.get("title") or entry["episodeId"],
            position=position,
            podcast=podcast,
            duration=parse_duration(entry.get("duration")),
            provider_mappings={self._provider_mapping(item_id)},
        )
        episode.metadata.description = titles.get("subtitle")
        episode.metadata.description_language = "no"
        episode.metadata.images = self._images(entry.get("squareImage"), entry.get("image"))
        return episode
