"""End-to-end exercise of nrk_radio/api.py against the live psapi."""

import asyncio
import sys
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "nrk_radio"))
import api  # noqa: E402

FAILS = []


def check(label, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {label}  {detail}")
    if not cond:
        FAILS.append(label)


def test_pure():
    print("\n== pure parsers ==")
    check("duration PT35M53S", api.parse_duration("PT35M53S") == 2153)
    check("duration PT1H2M3S", api.parse_duration("PT1H2M3S") == 3723)
    check("duration PT0S", api.parse_duration("PT0S") == 0)
    check("duration None", api.parse_duration(None) == 0)
    check("duration junk", api.parse_duration("banana") == 0)
    check("duration fractional", api.parse_duration("PT1M2.5S") == 62)

    pid = api.make_podcast_id("krimrommet")
    check("podcast id plain", api.split_podcast_id(pid) == ("krimrommet", None), pid)
    pid2 = api.make_podcast_id("krig_og_fred", "11-september")
    check(
        "podcast id season",
        api.split_podcast_id(pid2) == ("krig_og_fred", "11-september"),
        pid2,
    )
    eid = api.make_episode_id(pid2, "l_abc")
    check("episode id round-trip", api.split_episode_id(eid) == (pid2, "l_abc"), eid)
    eid1 = api.make_episode_id(pid, "l_xyz")
    check("episode id plain round-trip", api.split_episode_id(eid1) == (pid, "l_xyz"), eid1)

    check(
        "image_urls widest first",
        api.image_urls([{"uri": "a", "width": 300}, {"uri": "b", "width": 900}]) == ["b", "a"],
    )
    check("image_urls url key", api.image_urls([{"url": "c", "width": 1}]) == ["c"])
    check("image_urls empty", api.image_urls(None) == [])

    check(
        "manifest geoblock raises",
        _raises(
            api.stream_url_from_manifest,
            {"playability": "nonPlayable", "availability": {"isGeoBlocked": True}},
        ),
    )
    check(
        "manifest skips encrypted",
        _raises(
            api.stream_url_from_manifest,
            {"playability": "playable", "playable": {"assets": [{"url": "x", "encrypted": True}]}},
        ),
    )


def _raises(fn, arg):
    try:
        fn(arg)
    except api.NrkApiError:
        return True
    return False


async def test_live():
    async with aiohttp.ClientSession() as session:
        nrk = api.NrkApi(session)

        print("\n== catalog ==")
        cat = await nrk.catalog("podcast")
        series = cat.get("series") or []
        check("podcast catalog non-empty", len(series) > 100, f"{len(series)} series")
        check("catalog has letters", bool(cat.get("letters")))

        print("\n== every category resolves ==")
        for cid, title in api.CATEGORIES:
            data = await nrk.catalog(cid, take=1)
            ok = (data.get("totalCount") or 0) > 0
            check(
                f"category {cid}", ok, f"total={data.get('totalCount')} title={data.get('title')}"
            )

        print("\n== letter filter ==")
        k = await nrk.catalog("podcast", letter="K", take=5)
        check("letter K", len(k.get("series") or []) > 0, f"total={k.get('totalCount')}")

        print("\n== search ==")
        res = await nrk.search("krimrommet", take=5)
        hits = res.get("results", {}).get("series", {}).get("results") or []
        check("search finds series", any(h.get("seriesId") == "krimrommet" for h in hits))

        print("\n== standard series ==")
        await _exercise(nrk, "krimrommet", None)

        print("\n== custom season (umbrella) ==")
        await _exercise(nrk, "krig_og_fred", "11-september")

        print("\n== not found handling ==")
        try:
            await nrk.series("this_series_does_not_exist_xyz")
            check("404 raises NrkNotFoundError", False)
        except api.NrkNotFoundError:
            check("404 raises NrkNotFoundError", True)


async def _exercise(nrk, series_id, season_id):
    data = await nrk.series(series_id, season_id)
    source = data.get("series") or data
    titles = source.get("titles") or {}
    check("series has title", bool(titles.get("title")), titles.get("title"))
    check("series has images", bool(api.image_urls(source.get("squareImage"))))

    episodes = await nrk.episodes(series_id, season_id)
    check("episodes returned", len(episodes) > 0, f"{len(episodes)} episodes")
    check("episodes unique", len({e["episodeId"] for e in episodes}) == len(episodes))
    check("all have duration", all(api.parse_duration(e.get("duration")) > 0 for e in episodes))
    check("all have date", all(e.get("date") for e in episodes))

    ep = episodes[0]
    manifest = await nrk.manifest(ep["episodeId"])
    url = api.stream_url_from_manifest(manifest)
    check("stream url resolved", url.startswith("https://"), url[:90])

    async with nrk.session.get(url, headers={"Range": "bytes=0-2047"}) as resp:
        body = await resp.read()
    check("stream fetchable", resp.status in (200, 206), f"HTTP {resp.status} {len(body)}B")
    check("looks like mp3", body[:3] in (b"ID3", b"\xff\xfb", b"\xff\xf3"), repr(body[:3]))


async def main():
    test_pure()
    await test_live()
    print("\n" + ("ALL PASSED" if not FAILS else f"FAILURES: {FAILS}"))
    return 1 if FAILS else 0


sys.exit(asyncio.run(main()))
