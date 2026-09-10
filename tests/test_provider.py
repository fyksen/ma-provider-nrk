"""Exercise the NrkRadioProvider parsers against live psapi data.

Music Assistant itself is not installed here, so the handful of symbols the provider
imports from it are stubbed. `rank_episodes_by_date` is copied verbatim from the MA
source so ordering behaviour matches the real host.
"""

import asyncio
import importlib.util
import sys
from pathlib import Path
import types
from dataclasses import dataclass
from typing import Any

import aiohttp
from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType, MediaType

PROVIDER_DIR = str(Path(__file__).resolve().parent.parent / "nrk_radio")

FAILS = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}  {detail}")
    if not cond:
        FAILS.append(label)


# --- stub out the music_assistant host package ------------------------------


def _module(name):
    mod = types.ModuleType(name)
    sys.modules[name] = mod
    return mod


ma = _module("music_assistant")
ma.__path__ = []

constants = _module("music_assistant.constants")
constants.CONF_ENTRY_LIBRARY_SYNC_PODCASTS = ConfigEntry(
    key="library_sync_podcasts", type=ConfigEntryType.BOOLEAN, default_value=True
)

controllers = _module("music_assistant.controllers")
controllers.__path__ = []
cache = _module("music_assistant.controllers.cache")
cache.use_cache = lambda *a, **kw: lambda fn: fn  # passthrough

helpers = _module("music_assistant.helpers")
helpers.__path__ = []
pp = _module("music_assistant.helpers.podcast_parsers")


# copied from music_assistant/helpers/podcast_parsers.py
def rank_episodes_by_date(dates: list[Any]) -> list[int]:
    total = len(dates)
    dated = [idx for idx, date in enumerate(dates) if date is not None]
    if not dated:
        return [total - idx for idx in range(total)]
    undated = [idx for idx, date in enumerate(dates) if date is None]
    positions = [0] * total
    for position, idx in enumerate(undated + sorted(dated, key=lambda idx: dates[idx]), 1):
        positions[idx] = position
    return positions


pp.rank_episodes_by_date = rank_episodes_by_date

models = _module("music_assistant.models")
models.__path__ = []
mp = _module("music_assistant.models.music_provider")


@dataclass
class _Config:
    values: dict

    def get_value(self, key):
        return self.values.get(key)


class MusicProvider:
    """Minimal stand-in for the MA base provider."""

    def __init__(self, mass, manifest, config, supported_features=None):
        self.mass = mass
        self.manifest = manifest
        self.config = config
        self.supported_features = supported_features or set()
        self.domain = "nrk_radio"
        self.instance_id = "nrk_radio--test"
        self.logger = types.SimpleNamespace(
            warning=lambda *a, **k: None, debug=lambda *a, **k: None
        )


mp.MusicProvider = MusicProvider

# the provider imports its sibling as music_assistant.providers.nrk_radio.api
providers = _module("music_assistant.providers")
providers.__path__ = []
nrk_pkg = _module("music_assistant.providers.nrk_radio")
nrk_pkg.__path__ = [PROVIDER_DIR]

spec = importlib.util.spec_from_file_location(
    "music_assistant.providers.nrk_radio.api", f"{PROVIDER_DIR}/api.py"
)
api_mod = importlib.util.module_from_spec(spec)
sys.modules["music_assistant.providers.nrk_radio.api"] = api_mod
spec.loader.exec_module(api_mod)

spec = importlib.util.spec_from_file_location(
    "music_assistant.providers.nrk_radio", f"{PROVIDER_DIR}/__init__.py"
)
prov_mod = importlib.util.module_from_spec(spec)
sys.modules["music_assistant.providers.nrk_radio"] = prov_mod
spec.loader.exec_module(prov_mod)

print("provider module imported OK")


async def main():
    async with aiohttp.ClientSession() as session:
        mass = types.SimpleNamespace(http_session=session)
        prov = prov_mod.NrkRadioProvider(
            mass, None, _Config({"max_episodes": 0}), prov_mod.SUPPORTED_FEATURES
        )
        await prov.handle_async_init()

        print("\n== browse root ==")
        root = await prov.browse("nrk_radio--test://")
        check("root folders", len(root) == 11, f"{len(root)} folders")
        check("root is folders", all(f.media_type == MediaType.FOLDER for f in root))
        print("   ", [f.name for f in root][:6], "...")

        print("\n== browse small category (sport, 66) ==")
        sport = await prov.browse("nrk_radio--test://sport")
        check("sport returns podcasts", all(p.media_type == MediaType.PODCAST for p in sport))
        check("sport count", len(sport) > 50, f"{len(sport)} podcasts")
        check("sport has images", all(p.metadata.images for p in sport[:10]))

        print("\n== browse large category (hoerespill, 1130) ==")
        letters = await prov.browse("nrk_radio--test://hoerespill")
        check("letters returned", all(f.media_type == MediaType.FOLDER for f in letters))
        check("letters count", 5 < len(letters) < 40, f"{len(letters)} letters")
        sub = await prov.browse("nrk_radio--test://hoerespill/K")
        check(
            "letter drilldown",
            len(sub) > 0 and sub[0].media_type == MediaType.PODCAST,
            f"{len(sub)} podcasts, first={sub[0].name if sub else None}",
        )

        print("\n== search ==")
        res = await prov.search("krim", [MediaType.PODCAST], limit=10)
        check("search returns podcasts", len(res.podcasts) > 0, f"{len(res.podcasts)} hits")
        check("search sets description", any(p.metadata.description for p in res.podcasts))
        empty = await prov.search("krim", [MediaType.TRACK], limit=5)
        check("search ignores other types", len(empty.podcasts) == 0)

        print("\n== podcast + episodes (standard series) ==")
        await exercise(prov, "krimrommet")

        print("\n== podcast + episodes (custom season) ==")
        await exercise(prov, "krig_og_fred 11-september")

        print("\n== error handling ==")
        try:
            await prov.get_podcast("no_such_series_xyz")
            check("missing podcast raises", False)
        except Exception as err:
            check(
                "missing podcast raises",
                type(err).__name__ == "MediaNotFoundError",
                type(err).__name__,
            )

    print("\n" + ("ALL PASSED" if not FAILS else f"FAILURES: {FAILS}"))
    return 1 if FAILS else 0


async def exercise(prov, podcast_id):
    pod = await prov.get_podcast(podcast_id)
    check("podcast name", bool(pod.name), pod.name)
    check("podcast uri", bool(pod.uri), pod.uri)
    check("podcast publisher", pod.publisher == "NRK")
    check("podcast images", bool(pod.metadata.images))
    check(
        "podcast description", bool(pod.metadata.description), (pod.metadata.description or "")[:60]
    )

    eps = [e async for e in prov.get_podcast_episodes(podcast_id)]
    check("episodes yielded", len(eps) > 0, f"{len(eps)} episodes")
    check("episode durations", all(e.duration > 0 for e in eps))
    check("episode names", all(e.name for e in eps))
    check("episode podcast ref", all(e.podcast is not None for e in eps))
    positions = sorted(e.position for e in eps)
    check(
        "positions 1..n unique",
        positions == list(range(1, len(eps) + 1)),
        f"{positions[:3]}..{positions[-3:]}",
    )
    newest = max(eps, key=lambda e: e.position)
    check("newest has highest position", newest.item_id == eps[0].item_id, f"{newest.name[:40]}")

    one = await prov.get_podcast_episode(eps[0].item_id)
    check("get_podcast_episode round-trip", one.item_id == eps[0].item_id)

    sd = await prov.get_stream_details(eps[0].item_id, MediaType.PODCAST_EPISODE)
    check("streamdetails path", sd.path.startswith("https://"), sd.path[:80])
    check(
        "streamdetails content type",
        str(sd.audio_format.content_type) == "mp3",
        str(sd.audio_format.content_type),
    )
    check("streamdetails duration", sd.duration > 0, f"{sd.duration}s")
    check("streamdetails seekable", sd.can_seek and sd.allow_seek)


sys.exit(asyncio.run(main()))
