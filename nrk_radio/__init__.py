"""
NRK Radio podcast provider for Music Assistant.

Serves the podcast catalogue of NRK, the Norwegian public broadcaster, through the
same public API its own apps use. An optional NRK browser session adds favourites
and listening progress on top of the open catalogue.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, TypeVar

from music_assistant_models.background_task import TaskSchedule
from music_assistant_models.config_entries import ConfigActionResult, ConfigEntry, ProviderError
from music_assistant_models.enums import (
    ConfigEntryType,
    ContentType,
    ImageType,
    MediaType,
    ProviderFeature,
    StreamType,
)
from music_assistant_models.errors import (
    ActionUnavailable,
    InvalidDataError,
    LoginFailed,
    MediaNotFoundError,
    UnplayableMediaError,
)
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
    format_duration,
    image_urls,
    make_episode_id,
    make_podcast_id,
    parse_duration,
    progress_by_episode,
    split_episode_id,
    split_podcast_id,
    stream_url_from_manifest,
)
from .auth import NrkAuth, NrkSession, NrkSessionUnavailable, normalize_session_cookie

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence

    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

_T = TypeVar("_T")

CONF_MAX_EPISODES = "max_episodes"
CONF_SESSION_COOKIE = "session_cookie"
CONF_USER_ID = "user_id"
CONF_DISPLAY_NAME = "display_name"
CONF_SIGNED_IN_AS = "signed_in_as"
CONF_SIGN_IN = "sign_in"
CONF_CHECK_LOGIN = "check_login"

# A bare slug: the tasks controller resolves it under the background_task group.
CHECK_LOGIN_TASK_ID = "check_nrk_login"
CHECK_LOGIN_INTERVAL_HOURS = 6

# The message account calls fail fast with once the cookie is known to be rejected.
SESSION_EXPIRED_MESSAGE = "The NRK session cookie is no longer accepted"

# Catalogues bigger than this are broken up by initial letter when browsing, so a
# category like Lyddrama (1000+ series) does not arrive as one endless list.
LETTER_BROWSE_THRESHOLD = 250

CACHE_CATALOG = 3600 * 12
CACHE_SERIES = 3600 * 6
CACHE_SEARCH = 3600 * 24

# How long the account's listening progress serves episode listings before it is
# re-read; a play report refreshes the one entry it reported at once.
PROGRESS_CACHE_SECONDS = 60

SUPPORTED_FEATURES = {
    ProviderFeature.BROWSE,
    ProviderFeature.SEARCH,
    # With an account, NRK's own favourites become the provider library; without
    # one, "library" means the podcasts the user added within Music Assistant.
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
    features = set(SUPPORTED_FEATURES)
    if _configured_cookie(mass, config.instance_id):
        features.add(ProviderFeature.LIBRARY_PODCASTS_EDIT)
    return NrkRadioProvider(mass, manifest, config, features)


def _configured_cookie(mass: MusicAssistant, instance_id: str) -> str | None:
    """
    Return the session cookie an instance is configured with, if any.

    The setup flow collects the cookie; until an upgrade has moved it there, the
    option value of version 0.2.0 still counts.

    :param mass: The Music Assistant server the provider loads in.
    :param instance_id: The provider instance the cookie is for.
    """
    cookie = mass.config.get_provider_setup_value(instance_id, CONF_SESSION_COOKIE)
    if isinstance(cookie, str) and cookie:
        return cookie
    # the option was a secure string, which the server stores encrypted at rest
    legacy = mass.config.get_raw_provider_config_value(instance_id, CONF_SESSION_COOKIE)
    if not isinstance(legacy, str) or not legacy:
        return None
    return mass.config.decrypt_string(legacy)


class NrkRadioProvider(MusicProvider):
    """Podcast provider for NRK Radio."""

    api: NrkApi
    auth: NrkAuth | None
    throttler: ThrottlerManager
    user_id: str | None

    @property
    def is_streaming_provider(self) -> bool:
        """Return True if the provider is a streaming provider."""
        return True

    @property
    def max_concurrent_streams(self) -> None:
        """Allow unlimited concurrent upstream source streams."""
        return None

    @property
    def instance_name_postfix(self) -> str | None:
        """Return the NRK user's name, to tell the account's instances apart."""
        return str(self.get_setup_value(CONF_DISPLAY_NAME) or "") or None

    async def handle_async_init(self) -> None:
        """Handle async initialization of the provider."""
        # psapi publishes no limit; it serves NRK's own national apps and answers a
        # ~10 requests/s walk without a single 429, so pace politely but briskly
        self.throttler = ThrottlerManager(rate_limit=10, period=1)
        self.max_episodes = int(str(self.config.get_value(CONF_MAX_EPISODES) or 0))

        self.auth = None
        self.user_id = None
        self._session_expired = False
        self._remote_progress: dict[str, dict[str, Any]] = {}
        self._progress_fetched_at: float = -PROGRESS_CACHE_SECONDS
        if cookie := normalize_session_cookie(self._session_cookie()):
            self.auth = NrkAuth.for_account(self.mass, self.throttler, cookie)
            try:
                session = await self.auth.get_session()
            except LoginFailed:
                self.logger.exception("The NRK session cookie is no longer valid")
                await self._close_auth()
                raise
            except NrkSessionUnavailable:
                self.logger.exception("NRK could not be confirmed the session cookie")
                await self._close_auth()
                raise
            self.user_id = session.user_id
            # a login error an earlier run recorded must not keep flagging a
            # session that just proved valid
            stale = self.config.last_error
            if stale is not None and stale.error_code == LoginFailed.error_code:
                self.mass.config.update_provider_last_error(self.instance_id, None)
            await self._migrate_legacy_cookie(session)
            self._heal_stale_identity(session)
            self.mass.tasks.register_scheduled_task(
                task_id=f"{CHECK_LOGIN_TASK_ID}_{self.instance_id}",
                name="Check NRK login",
                handler=self._check_nrk_login,
                schedule=TaskSchedule.hourly(every=CHECK_LOGIN_INTERVAL_HOURS),
                translation_key=CHECK_LOGIN_TASK_ID,
                translation_owner=self.translation_owner,
            )
        self.api = NrkApi(self.mass.http_session, self.throttler, self.auth)

    async def _migrate_legacy_cookie(self, session: NrkSession) -> None:
        """
        Move a session cookie the 0.2.0 options hold into the setup data.

        The setup flow owns the cookie now; the option is only read until it has
        been moved, so an upgrade keeps working without the user doing anything.

        :param session: The NRK session the cookie was just verified against.
        """
        legacy = self.mass.config.get_raw_provider_config_value(
            self.instance_id, CONF_SESSION_COOKIE
        )
        if not isinstance(legacy, str) or not legacy:
            return
        if not self.get_setup_value(CONF_SESSION_COOKIE):
            self._update_setup_data(CONF_SESSION_COOKIE, legacy)
            self._update_setup_data(CONF_USER_ID, session.user_id)
            self._update_setup_data(CONF_DISPLAY_NAME, session.display_name)
        # the settings no longer hold the cookie; drop what an old version left
        await self.mass.config.remove_provider_config_value(self.instance_id, CONF_SESSION_COOKIE)

    def _session_cookie(self) -> str | None:
        """Return the configured session cookie: setup data first, the 0.2.0 option behind it."""
        return _configured_cookie(self.mass, self.instance_id)

    def _heal_stale_identity(self, session: NrkSession) -> None:
        """
        Correct a stored account identity that no longer matches its session.

        A session that was once verified through another account's cookies could
        store the wrong id and name here; the session just proved whose it is,
        so trust that over what is stored.

        :param session: The NRK session the stored cookie was verified against.
        """
        if str(self.get_setup_value(CONF_USER_ID) or "") == session.user_id and str(
            self.get_setup_value(CONF_DISPLAY_NAME) or ""
        ) == (session.display_name or ""):
            return
        self._update_setup_data(CONF_USER_ID, session.user_id)
        self._update_setup_data(CONF_DISPLAY_NAME, session.display_name)
        self.logger.warning(
            "Corrected the account of instance %s to %s",
            self.instance_id,
            session.display_name or session.user_id,
        )

    async def unload(self, is_removed: bool = False) -> None:  # noqa: FBT001, FBT002
        """Stop the scheduled login check and close the account session."""
        self.mass.tasks.unregister_scheduled_task(
            f"{CHECK_LOGIN_TASK_ID}_{self.instance_id}",
            clear_persisted_state=is_removed,
        )
        await self._close_auth()

    async def _close_auth(self) -> None:
        """Close the account's private HTTP session."""
        if self.auth is not None:
            await self.auth.close()
            self.auth = None

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """
        Return Config entries to setup this provider.

        The session cookie is collected by the setup flow; the options surface
        only shows who is signed in plus the tunables.
        """
        display_name = str(self.get_setup_value(CONF_DISPLAY_NAME) or "")
        entries: list[ConfigEntry] = [
            CONF_ENTRY_LIBRARY_SYNC_PODCASTS_HIDDEN,
            ConfigEntry(
                key=CONF_SIGNED_IN_AS,
                type=ConfigEntryType.LABEL,
                category="account",
                translation_params=[display_name],
                hidden=not display_name,
            ),
        ]
        if self._session_cookie():
            entries.append(
                ConfigEntry(
                    key=CONF_CHECK_LOGIN,
                    type=ConfigEntryType.ACTION,
                    action=CONF_CHECK_LOGIN,
                    category="account",
                    required=False,
                )
            )
        entries.append(
            ConfigEntry(
                key=CONF_MAX_EPISODES,
                type=ConfigEntryType.INTEGER,
                required=False,
                default_value=0,
            )
        )
        return tuple(entries)

    async def handle_config_action(
        self, action: str
    ) -> tuple[ConfigEntry, ...] | ConfigActionResult | None:
        """
        Check the NRK session on demand when the check-login button is pressed.

        :param action: The action id of the pressed button.
        :raises InvalidDataError: When NRK no longer accepts the session cookie.
        :raises ActionUnavailable: When NRK cannot be reached to check it.
        """
        if action != CONF_CHECK_LOGIN:
            return await super().handle_config_action(action)
        if self.auth is None:
            raise ActionUnavailable("No NRK session cookie is configured")
        try:
            await self.auth.verify()
        except LoginFailed as err:
            self._mark_session_expired(err)
            raise InvalidDataError(
                f"{SESSION_EXPIRED_MESSAGE}: {err}",
                translation_key="session_cookie_expired",
                translation_owner=self.translation_owner,
            ) from err
        except NrkSessionUnavailable as err:
            raise ActionUnavailable(
                f"NRK could not be reached to check the session: {err}"
            ) from err
        self._clear_session_expired()
        return ConfigActionResult(
            message="The NRK session is valid; favourites and listening progress are syncing.",
            translation_key="check_login_valid",
        )

    # --- session health ------------------------------------------------------

    async def _check_nrk_login(self) -> None:
        """Check the NRK session on a schedule, flagging the provider when it expired."""
        if self.auth is None:
            return
        try:
            await self.auth.verify()
        except LoginFailed as err:
            self._mark_session_expired(err)
        except NrkSessionUnavailable as err:
            # NRK being unreachable says nothing about the cookie; the next run retries
            self.logger.warning("Could not check the NRK session: %s", err)
        else:
            self._clear_session_expired()

    def _mark_session_expired(self, err: LoginFailed) -> None:
        """
        Record that NRK rejected the session cookie, so the UI asks for a new one.

        The provider stays loaded: the open catalogue keeps working while the
        account sync waits for a fresh cookie.

        :param err: The rejection NRK reported.
        """
        if self._session_expired:
            # already flagged; rewriting the same error every run would only be noise
            return
        self._session_expired = True
        self.logger.error("%s: %s", SESSION_EXPIRED_MESSAGE, err)
        self.mass.config.update_provider_last_error(
            self.instance_id,
            ProviderError(
                error_code=LoginFailed.error_code,
                message=f"{SESSION_EXPIRED_MESSAGE}. Log in to radio.nrk.no in a browser and "
                "paste a fresh cookie in the provider's settings.",
                translation_key="session_cookie_expired",
                translation_owner=self.translation_owner,
            ),
        )

    def _clear_session_expired(self) -> None:
        """Drop the expired-session flag and the provider error that came with it."""
        if not self._session_expired:
            return
        self._session_expired = False
        self.mass.config.update_provider_last_error(self.instance_id, None)

    async def _account(self, call: Callable[[], Awaitable[_T]]) -> _T:
        """
        Await an NRK account call, flagging the provider when the session is rejected.

        :param call: The account API call to await.
        :raises LoginFailed: When the session cookie is known or found to be rejected.
        """
        if self._session_expired:
            # NRK already rejected the cookie: fail fast instead of calling again
            raise LoginFailed(SESSION_EXPIRED_MESSAGE)
        try:
            return await call()
        except LoginFailed as err:
            self._mark_session_expired(err)
            raise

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

        With an NRK account this is the user's NRK Radio favourites. Without one,
        it refreshes the podcasts the user added within Music Assistant so titles,
        artwork and episode counts stay current.
        """
        if self.auth is not None and self.user_id is not None:
            user_id = self.user_id
            data = await self._account(lambda: self.api.favourites(user_id))
            for favourite in data.get("favourites") or []:
                if podcast := self._parse_favourite(favourite):
                    yield podcast
            return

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

    async def library_add(self, item: MediaItemType) -> bool:
        """
        Add a podcast to the user's NRK favourites.

        :param item: The podcast to favourite.
        """
        if self.auth is None or self.user_id is None or not isinstance(item, Podcast):
            return await super().library_add(item)

        series_id, _ = split_podcast_id(item.item_id)
        user_id = self.user_id
        await self._account(lambda: self.api.add_favourite(user_id, series_id))
        return True

    async def library_remove(self, prov_item_id: str, media_type: MediaType) -> bool:
        """
        Remove a podcast from the user's NRK favourites.

        :param prov_item_id: The provider item id of the podcast.
        :param media_type: The media type of the item.
        """
        if self.auth is None or self.user_id is None or media_type != MediaType.PODCAST:
            return await super().library_remove(prov_item_id, media_type)

        series_id, _ = split_podcast_id(prov_item_id)
        user_id = self.user_id
        await self._account(lambda: self.api.remove_favourite(user_id, series_id))
        return True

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
        episodes = [
            self._parse_episode(prov_podcast_id, raw, position, mapping)
            for position, raw in zip(positions, raw_episodes, strict=True)
        ]
        # the account's listening progress marks the episodes as NRK's own apps show them
        await self._update_progress()
        for episode in episodes:
            self._apply_progress(episode)
        return episodes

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

    # --- account sync -------------------------------------------------------

    async def get_resume_position(
        self, item_id: str, media_type: MediaType
    ) -> tuple[bool, int, datetime | None]:
        """
        Return the NRK resume point for a podcast episode.

        :param item_id: The provider item id of the episode.
        :param media_type: The media type, which must be a podcast episode.
        """
        if self.auth is None or self.user_id is None or media_type != MediaType.PODCAST_EPISODE:
            return (False, 0, None)

        podcast_id, episode_id = split_episode_id(item_id)
        series_id, _ = split_podcast_id(podcast_id)
        user_id = self.user_id
        try:
            progress = await self._account(
                lambda: self.api.episode_progress(user_id, series_id, episode_id)
            )
        except LoginFailed:
            # the provider is flagged for a fresh cookie; there is no progress to read
            return (False, 0, None)
        except NrkNotFoundError:
            return (False, 0, None)
        except (NrkApiError, NrkSessionUnavailable) as err:
            self.logger.warning("Could not read NRK progress for %s: %s", item_id, err)
            return (False, 0, None)

        state = progress.get("progress")
        in_progress = progress.get("inProgress") or {}
        position = parse_duration(in_progress.get("time"))
        registered = _parse_datetime(progress.get("registeredAt"))
        return (state == "finished", position * 1000, registered)

    async def on_played(  # noqa: PLR0913, PLR0917
        self,
        media_type: MediaType,
        prov_item_id: str,
        fully_played: bool,  # noqa: FBT001
        position: int,
        media_item: MediaItemType,
        is_playing: bool = False,  # noqa: FBT001, FBT002
    ) -> None:
        """
        Report Music Assistant playback progress back to NRK.

        :param media_type: The media type of the played item.
        :param prov_item_id: The provider item id of the episode.
        :param fully_played: Whether the episode was played to the end.
        :param position: The last known position, in seconds.
        :param media_item: The full media item details.
        :param is_playing: Whether the episode is still playing.
        """
        if (
            self.auth is None
            or self.user_id is None
            or media_type != MediaType.PODCAST_EPISODE
            or not isinstance(media_item, PodcastEpisode)
        ):
            return
        # Music Assistant reports an explicit "mark as unplayed" action this way;
        # NRK has no equivalent on the progress endpoint, so leave the history alone.
        if position == 0 and not fully_played and not is_playing:
            return

        podcast_id, episode_id = split_episode_id(prov_item_id)
        series_id, _ = split_podcast_id(podcast_id)
        if fully_played and (duration := int(media_item.duration or 0)) > 0:
            position = max(position, duration)

        user_id = self.user_id
        try:
            await self._account(
                lambda: self.api.put_progress(user_id, series_id, episode_id, 0, position)
            )
        except LoginFailed:
            # _account already flagged the provider; reporting progress is best-effort
            return
        except (NrkApiError, NrkSessionUnavailable) as err:
            self.logger.warning("Could not report NRK progress for %s: %s", prov_item_id, err)
            return
        # keep the cached progress current, so the episode listings reflect the
        # report at once instead of after the next progress fetch
        self._remote_progress[f"{series_id}|{episode_id}"] = {
            "progress": "finished" if fully_played else "inProgress",
            "inProgress": {"time": format_duration(position)},
            "registeredAt": datetime.now(UTC).isoformat(),
        }

    # --- listening progress --------------------------------------------------

    async def _update_progress(self, force: bool = False) -> None:  # noqa: FBT001, FBT002
        """
        Read the account's NRK listening progress, when the cached one ran stale.

        :param force: Read it even when the cache window has not passed, which a
            playback start relies on to see progress made elsewhere just now.
        """
        if self.auth is None or self.user_id is None:
            return
        if not force and time.monotonic() - self._progress_fetched_at < PROGRESS_CACHE_SECONDS:
            return
        user_id = self.user_id
        try:
            listing = await self.api.progress(user_id)
        except (LoginFailed, NrkApiError, NrkSessionUnavailable) as err:
            # the progress is optional; listing and playing the episodes is not
            self.logger.debug("Could not read the NRK listening progress: %s", err)
            return
        self._remote_progress = progress_by_episode(listing)
        self._progress_fetched_at = time.monotonic()

    def _apply_progress(self, episode: PodcastEpisode) -> None:
        """Mark an episode with the account's NRK listening progress, where it has some."""
        if not self._remote_progress:
            return
        podcast_id, episode_id = split_episode_id(episode.item_id)
        series_id, _ = split_podcast_id(podcast_id)
        entry = self._remote_progress.get(f"{series_id}|{episode_id}")
        if entry is None:
            return
        in_progress = entry.get("inProgress") or {}
        episode.fully_played = entry.get("progress") == "finished"
        episode.resume_position_ms = parse_duration(in_progress.get("time")) * 1000
        episode.resume_position_timestamp = _parse_datetime(entry.get("registeredAt"))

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

    def _parse_favourite(self, favourite: dict[str, Any]) -> Podcast | None:
        """Parse one entry of the user's NRK favourites."""
        embedded = favourite.get("_embedded") or {}
        source = embedded.get("podcast") or embedded.get("series") or {}
        links = favourite.get("_links") or {}
        series_id = (
            source.get("seriesId")
            or favourite.get("seriesId")
            or _series_id_from_link(links.get("podcasts", {}).get("href"))
        )
        if not series_id:
            return None

        titles = source.get("titles") or {}
        item_id = make_podcast_id(str(series_id))
        podcast = Podcast(
            item_id=item_id,
            provider=self.instance_id,
            name=titles.get("title") or str(series_id),
            publisher="NRK",
            provider_mappings={self._provider_mapping(item_id)},
        )
        podcast.metadata.description = titles.get("subtitle")
        podcast.metadata.description_language = "no"
        podcast.metadata.images = self._images(
            source.get("squareImage"), source.get("image"), source.get("posterImage")
        )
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


def _series_id_from_link(href: Any) -> str | None:
    """Return the series id in an NRK catalogue link."""
    if not isinstance(href, str) or not href:
        return None
    parts = href.rstrip("/").split("/")
    if len(parts) < 2:
        return None
    return parts[-1] or None


def _parse_datetime(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp from an NRK response."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
