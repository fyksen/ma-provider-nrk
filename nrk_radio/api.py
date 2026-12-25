"""
Thin async client and parsers for NRK's public PS API (psapi.nrk.no).

The API is the one NRK's own Radio app talks to. It needs no key and no login for
the podcast catalog; episodes are served as plain, unencrypted MP3 files.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from music_assistant_models.errors import RateLimited

from music_assistant.helpers.throttle_retry import parse_retry_after, throttle_with_retries

from .auth import NrkAuth

if TYPE_CHECKING:
    from aiohttp import ClientSession

    from music_assistant.helpers.throttle_retry import ThrottlerManager

LOGGER = logging.getLogger(__name__)

PSAPI_BASE = "https://psapi.nrk.no"

# psapi rejects take values above this
MAX_TAKE = 1000

# The podcast catalog is exposed per category. Ids and titles are the ones
# /radio/pages reports, in the order the app shows them.
CATEGORIES: tuple[tuple[str, str], ...] = (
    ("podcast", "Podkast"),
    ("dokumentar", "Dokumentar"),
    ("hoerespill", "Lyddrama"),
    ("humor", "Humor og prateprogram"),
    ("kultur", "Kultur og samfunn"),
    ("musikk", "Musikk"),
    ("forstaa", "Nyheter"),
    ("sport", "Sport"),
    ("barn", "Barn"),
    ("samisk", "Sápmi"),
    ("alt-innhold", "Alt innhold"),
)

CATEGORY_TITLES = dict(CATEGORIES)


class NrkApiError(Exception):
    """Raised when psapi answers with something we cannot use."""


class NrkNotFoundError(NrkApiError):
    """Raised when psapi has no such series, season or episode."""


class NrkApi:
    """Minimal async wrapper around the psapi endpoints this provider needs."""

    def __init__(
        self,
        session: ClientSession,
        throttler: ThrottlerManager,
        auth: NrkAuth | None = None,
    ) -> None:
        """
        Initialize with the (shared) aiohttp session and throttler to use.

        :param session: The aiohttp session the provider shares with the server.
        :param throttler: The provider's throttler, which every request goes through.
        :param auth: Optional NRK account authentication for personalization calls.
        """
        self.session = session
        self.throttler = throttler
        self.auth = auth
        self.logger = LOGGER

    async def get(self, /, path: str, *, token: str | None = None, **params: Any) -> dict[str, Any]:
        """
        GET a psapi path and return the decoded JSON object.

        :param path: Path relative to the psapi root, leading slash included.
        :param token: Optional NRK access token for account endpoints.
        :param params: Query parameters; entries with a None value are dropped.
        """
        data = await self.request("GET", path, token=token, **params)
        assert isinstance(data, dict)
        return data

    @throttle_with_retries
    async def request(
        self,
        /,
        method: str,
        path: str,
        *,
        token: str | None = None,
        body: dict[str, Any] | None = None,
        **params: Any,
    ) -> Any:
        """
        Call a psapi path and return the decoded JSON response, if any.

        :param method: The HTTP method to use.
        :param path: Path relative to the psapi root, leading slash included.
        :param token: Optional NRK access token for account endpoints.
        :param body: Optional JSON request body.
        :param params: Query parameters; entries with a None value are dropped.
        :raises RateLimited: When psapi asks us to slow down, so the throttler
            honours the wait it asks for.
        """
        query = {key: str(val) for key, val in params.items() if val is not None}
        headers = {"accept": "application/json"}
        if token:
            headers["authorization"] = f"Bearer {token}"
        kwargs: dict[str, Any] = {"params": query, "headers": headers}
        if body is not None:
            kwargs["json"] = body
        async with self.session.request(method, f"{PSAPI_BASE}{path}", **kwargs) as response:
            if response.status == 429:
                raise RateLimited(
                    f"psapi rate limited {path}",
                    backoff_time=parse_retry_after(response.headers.get("Retry-After")),
                )
            if response.status == 404:
                raise NrkNotFoundError(f"psapi has no {path}")
            if response.status in (401, 403):
                msg = f"NRK rejected the account token (HTTP {response.status})"
                raise NrkApiError(msg)
            if response.status in (201, 202, 204):
                return None
            if response.status != 200:
                raise NrkApiError(f"psapi returned HTTP {response.status} for {path}")
            return await response.json(content_type=None)

    async def catalog(
        self, category: str = "podcast", letter: str | None = None, take: int = MAX_TAKE
    ) -> dict[str, Any]:
        """
        Return one page of a category's series catalog.

        :param category: A category id from CATEGORIES.
        :param letter: Restrict to series whose title starts with this letter.
        :param take: How many entries to return, capped at MAX_TAKE.
        """
        return await self.get(
            f"/radio/search/categories/{category}",
            take=min(take, MAX_TAKE),
            letter=letter,
        )

    async def search(self, query: str, take: int = 20) -> dict[str, Any]:
        """Search the radio catalog for series and episodes matching a query."""
        return await self.get("/radio/search/search", q=query, take=min(take, MAX_TAKE))

    async def series(self, series_id: str, season_id: str | None = None) -> dict[str, Any]:
        """Return the catalog entry for a podcast series, or one of its custom seasons."""
        return await self.get(catalog_path(series_id, season_id))

    async def episodes(
        self,
        series_id: str,
        season_id: str | None = None,
        page_size: int = 50,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """
        Return the episodes of a series or custom season, newest first.

        psapi pages these and reports no total, so follow the `next` link until it stops.

        :param page_size: Episodes to request per call; psapi accepts at most 50.
        :param limit: Stop once this many episodes are collected. The list is
            newest first, so a cap keeps the most recent episodes.
        """
        path: str | None = f"{catalog_path(series_id, season_id)}/episodes"
        params: dict[str, Any] = {"page": 1, "pageSize": page_size}
        collected: list[dict[str, Any]] = []
        seen: set[str] = set()
        while path:
            data = await self.get(path, **params)
            # a `next` link is present even on the last page, so stop on an empty page
            page = data.get("_embedded", {}).get("episodes") or []
            if not page:
                break
            collected.extend(page)
            if limit is not None and len(collected) >= limit:
                break
            next_link = data.get("_links", {}).get("next", {}).get("href")
            # psapi's next link carries its own query string, and repeats itself once the
            # pages run out - guard against following it in circles
            if not next_link or next_link in seen:
                break
            seen.add(next_link)
            path, params = next_link, {}
        return collected

    async def manifest(self, episode_id: str) -> dict[str, Any]:
        """Return the playback manifest for a podcast episode."""
        return await self.get(f"/playback/manifest/podcast/{episode_id}")

    # --- account endpoints ---------------------------------------------------

    async def favourites(self, user_id: str, page_size: int = 100) -> dict[str, Any]:
        """Return all of the user's NRK Radio favourites."""
        token = await self._token()
        path: str | None = f"/radio/userdata/{user_id}/favourites"
        params: dict[str, Any] = {
            "pageSize": page_size,
            "favouriteType": "any",
            "sortOrder": "descending",
        }
        collected: list[dict[str, Any]] = []
        seen: set[str] = set()
        while path:
            data = await self.get(path, token=token, **params)
            page = data.get("favourites") or []
            if not page:
                break
            collected.extend(page)
            next_link = data.get("_links", {}).get("next", {}).get("href")
            if not next_link or next_link in seen:
                break
            seen.add(next_link)
            path, params = next_link, {}
        return {"favourites": collected}

    async def favourite(self, user_id: str, series_id: str) -> dict[str, Any]:
        """Return the user's favourite for a podcast series, if there is one."""
        token = await self._token()
        data = await self.get(
            f"/radio/userdata/{user_id}/favourites/podcast/{series_id}",
            token=token,
        )
        assert isinstance(data, dict)
        return data

    async def add_favourite(self, user_id: str, series_id: str) -> None:
        """Mark a podcast series as a manual favourite."""
        token = await self._token()
        await self.request(
            "PUT",
            f"/radio/userdata/{user_id}/favourites/podcast/{series_id}",
            token=token,
            body={},
        )

    async def remove_favourite(self, user_id: str, series_id: str) -> None:
        """Remove the user's favourite for a podcast series, if there is one."""
        token = await self._token()
        try:
            favourite = await self.favourite(user_id, series_id)
        except NrkNotFoundError:
            return
        favourite_id = _favourite_id(favourite)
        if favourite_id is None:
            return
        await self.request(
            "DELETE",
            f"/radio/userdata/{user_id}/favourites/{favourite_id}",
            token=token,
        )

    async def progress(self, user_id: str, page_size: int = 100) -> dict[str, Any]:
        """
        Return all of the user's listening progress entries.

        :param user_id: The NRK user id.
        :param page_size: Progress entries to request per call.
        """
        token = await self._token()
        path: str | None = f"/radio/userdata/{user_id}/progress"
        params: dict[str, Any] = {"pageSize": page_size}
        collected: list[dict[str, Any]] = []
        seen: set[str] = set()
        while path:
            data = await self.get(path, token=token, **params)
            page = data.get("progresses") or []
            if not page:
                break
            collected.extend(page)
            next_link = data.get("_links", {}).get("next", {}).get("href")
            # psapi's next link repeats itself once the pages run out
            if not next_link or next_link in seen:
                break
            seen.add(next_link)
            path, params = next_link, {}
        return {"progresses": collected}

    async def episode_progress(
        self, user_id: str, series_id: str, episode_id: str
    ) -> dict[str, Any]:
        """Return the user's progress for one podcast episode."""
        token = await self._token()
        data = await self.get(
            f"/radio/userdata/{user_id}/progress/podcastepisode/{_progress_content_id(series_id, episode_id)}",
            token=token,
        )
        assert isinstance(data, dict)
        return data

    async def put_progress(
        self,
        user_id: str,
        series_id: str,
        episode_id: str,
        start_position: int,
        position: int,
    ) -> None:
        """
        Report playback progress for one podcast episode to NRK.

        :param user_id: The NRK user id.
        :param series_id: The NRK series id.
        :param episode_id: The NRK episode id.
        :param start_position: Where playback started, in seconds.
        :param position: The current playback position, in seconds.
        """
        token = await self._token()
        await self.request(
            "PUT",
            f"/radio/userdata/{user_id}/progress/podcastepisode/{_progress_content_id(series_id, episode_id)}",
            token=token,
            body={
                "startPlaybackPosition": format_duration(start_position),
                "position": format_duration(position),
            },
        )

    async def _token(self) -> str:
        """Return an access token, or raise when no account is configured."""
        if self.auth is None:
            msg = "No NRK account is configured"
            raise NrkApiError(msg)
        return await self.auth.get_access_token()


def catalog_path(series_id: str, season_id: str | None = None) -> str:
    """Return the catalog path for a series, or for one of its custom seasons."""
    if season_id:
        return f"/radio/catalog/podcast/{series_id}/seasons/{season_id}"
    return f"/radio/catalog/podcast/{series_id}"


def format_duration(seconds: int) -> str:
    """
    Return a whole-second duration as the ISO-8601 form NRK's API expects.

    :param seconds: The duration in seconds; negative values are treated as zero.
    """
    seconds = max(int(seconds), 0)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours}H")
    if minutes:
        parts.append(f"{minutes}M")
    if seconds or not parts:
        parts.append(f"{seconds}S")
    return f"PT{''.join(parts)}"


def progress_by_episode(progress: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """
    Return the progress entries of a progress listing, by episode content id.

    Each entry's id is the `<series id>|<episode id>` the progress endpoints
    address an episode by.

    :param progress: A listing returned by :meth:`NrkApi.progress`.
    """
    entries: dict[str, dict[str, Any]] = {}
    for entry in progress.get("progresses") or []:
        content_id = entry.get("id")
        if isinstance(content_id, str) and content_id:
            entries[content_id] = entry
    return entries


def _progress_content_id(series_id: str, episode_id: str) -> str:
    """Return the URL-safe progress content id for a podcast episode."""
    return quote(f"{series_id}|{episode_id}", safe="")


def _favourite_id(favourite: dict[str, Any]) -> str | None:
    """Return the id NRK uses to delete a favourite, if it can be found."""
    favourite_id = favourite.get("id")
    if isinstance(favourite_id, str):
        return favourite_id

    links = favourite.get("_links") or {}
    for relation in ("deleteFavourite", "self"):
        href = (links.get(relation) or {}).get("href") or ""
        if isinstance(href, str) and href:
            return href.rstrip("/").rsplit("/", 1)[-1]
    return None


# --- item id encoding -------------------------------------------------------
#
# A third of NRK's podcast catalog are "custom seasons": a season of an umbrella
# series that stands on its own as a podcast (e.g. the season "11. september" of
# the series "krig_og_fred"). Those need both ids to address, so a podcast id is
# either "<series>" or "<series> <season>", and an episode id appends the episode
# to its podcast id. NRK's own ids never contain a space, so it round-trips.


def make_podcast_id(series_id: str, season_id: str | None = None) -> str:
    """Return the provider item id for a series or custom season."""
    return f"{series_id} {season_id}" if season_id else series_id


def split_podcast_id(podcast_id: str) -> tuple[str, str | None]:
    """Return the (series id, season id) a podcast item id addresses."""
    series_id, _, season_id = podcast_id.partition(" ")
    return series_id, season_id or None


def make_episode_id(podcast_id: str, episode_id: str) -> str:
    """Return the provider item id for an episode of the given podcast."""
    return f"{podcast_id} {episode_id}"


def split_episode_id(item_id: str) -> tuple[str, str]:
    """Return the (podcast item id, NRK episode id) an episode item id addresses."""
    podcast_id, _, episode_id = item_id.rpartition(" ")
    if not podcast_id:
        raise ValueError(f"not an episode id: {item_id!r}")
    return podcast_id, episode_id


# --- value parsers ----------------------------------------------------------

_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?"
    r"(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>[\d.]+)S)?)?$"
)


def parse_duration(value: str | None) -> int:
    """
    Return an ISO-8601 duration such as `PT35M53S` as whole seconds.

    Returns 0 for a missing or unreadable value, which is what MA uses for "unknown".
    """
    if not value or not (match := _DURATION_RE.match(value)):
        return 0
    parts = {key: float(val) for key, val in match.groupdict(default="0").items()}
    return int(
        parts["days"] * 86400 + parts["hours"] * 3600 + parts["minutes"] * 60 + parts["seconds"]
    )


def image_urls(images: list[dict[str, Any]] | None) -> list[str]:
    """
    Return the urls of an NRK image set, widest first.

    psapi spells the url key `uri` in catalog and search results but `url` in episode
    entries, and both shapes turn up on the same item, so accept either.
    """
    if not images:
        return []
    widest = sorted(images, key=lambda img: img.get("width") or 0, reverse=True)
    return [url for img in widest if (url := img.get("uri") or img.get("url"))]


def duration_from_manifest(manifest: dict[str, Any]) -> int:
    """
    Return the episode duration a playback manifest reports, in seconds.

    The manifest carries it inside its `playable` block; the metadata endpoint puts the
    same value at the root, so fall back to that.
    """
    playable = manifest.get("playable") or {}
    return parse_duration(playable.get("duration") or manifest.get("duration"))


def stream_url_from_manifest(manifest: dict[str, Any]) -> str:
    """
    Return the audio url of a playback manifest.

    :raises NrkApiError: If the episode is not playable, is geo blocked, or the
        manifest carries no usable asset.
    """
    playability = manifest.get("playability")
    if playability != "playable":
        availability = manifest.get("availability") or {}
        if availability.get("isGeoBlocked"):
            raise NrkApiError("This episode is only available to listeners in Norway")
        reason = (manifest.get("nonPlayable") or {}).get("reason") or playability or "unknown"
        raise NrkApiError(f"NRK reports this episode as not playable ({reason})")
    for asset in (manifest.get("playable") or {}).get("assets") or []:
        # NRK podcasts are unencrypted MP3; anything else is not ours to decode
        if asset.get("encrypted"):
            continue
        if url := asset.get("url"):
            return str(url)
    raise NrkApiError("NRK returned no playable audio for this episode")
