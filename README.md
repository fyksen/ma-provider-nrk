# NRK Radio provider for Music Assistant

Listen to podcasts from **NRK**, the Norwegian public broadcaster, inside
[Music Assistant](https://music-assistant.io).

No account, API key or login is needed. NRK's podcast API is open, and episodes are
plain MP3 files, so Music Assistant streams them directly.

This is a **community provider**: a Music Assistant server installs it from the
[community catalog](https://github.com/music-assistant/community-catalog), from this
repository's releases. It follows the
[community catalog rules](https://github.com/music-assistant/.github/blob/main/COMMUNITY_CATALOG_RULES.md).

## Features

- **Browse** the catalogue by NRK's own categories — Podkast, Dokumentar, Lyddrama,
  Humor og prateprogram, Kultur og samfunn, Musikk, Nyheter, Sport, Barn, Sápmi and
  Alt innhold. Large categories are split by initial letter.
- **Search** podcast series by name.
- **Library** — add any podcast to your Music Assistant library and it syncs, picking
  up new episodes.
- **Umbrella seasons.** Roughly a third of NRK's catalogue are "custom seasons": a
  season of an umbrella series that stands on its own as a podcast (for example
  *11. september*, a season of *Krig og fred*). These are treated as first-class
  podcasts, so nothing is missing from the catalogue.

## Install

In Music Assistant, enable the community catalog under **Settings → System → Community
catalog**, then go to **Settings → Music sources → Add provider → NRK Radio**.

The server downloads the provider from this repository's latest release, installs it
and keeps it updated on its own; there is nothing to mount, copy or build. Updating is
a release here: the registry offers each new version to the channels it passes on.

The only setting is an optional cap on episodes fetched per podcast (0 = all, most
recent kept), useful for series with hundreds of episodes. With a cap set the
provider stops fetching as soon as it has that many, so a long-running series such
as Dagsnytt 18 (3,700+ episodes) lists quickly; uncapped, its full catalogue takes
a few seconds the first time and is then cached for six hours.

## Notes and limitations

- **Geo-blocking.** Most NRK podcasts play worldwide, but some content is restricted
  to Norway. That surfaces as a clear "only available in Norway" error rather than a
  generic playback failure.
- **No login.** NRK accounts add favourites and cross-device resume. Neither is used
  here, so "library" means the podcasts you add within Music Assistant, and resume
  positions are Music Assistant's own.
- **Podcasts only.** Live radio channels and on-demand radio programmes are a
  different part of NRK's API and are not covered.
- **Icon.** The provider uses the generic Material Design `podcast` icon rather than
  shipping a copy of NRK's logo, which is a trademark.

## How it works

Everything goes through `psapi.nrk.no`, the API NRK's own Radio app uses:

| Purpose | Endpoint |
| --- | --- |
| Category catalogue | `/radio/search/categories/{category}` (`?letter=`, `?take=`, max 1000) |
| Search | `/radio/search/search?q=` |
| Series | `/radio/catalog/podcast/{series}` |
| Custom season | `/radio/catalog/podcast/{series}/seasons/{season}` |
| Episodes (paged) | `…/episodes?page=&pageSize=` |
| Playback manifest | `/playback/manifest/podcast/{episodeId}` |

The manifest returns an unencrypted MP3 URL on `podkast.nrk.no`, which redirects to
NRK's CDN.

`nrk_radio/api.py` holds the HTTP client and everything that knows the shape of NRK's
responses; `nrk_radio/__init__.py` holds the Music Assistant provider and the model
parsing. Every request goes through the server's throttler, and lookups that repeat are
served from the server's cache, as the
[rules for providers that stream](https://contributors.music-assistant.io/providers/streaming-rules/)
ask.

Item ids encode what the API needs to address a thing: a podcast is `<series>` or
`<series> <season>`, and an episode appends its own id to that. NRK ids never contain
a space, so this round-trips cleanly.

## Development

You need [Docker](https://www.docker.com/products/docker-desktop/) and
[VS Code](https://code.visualstudio.com/) with the Dev Containers extension: choose
**Reopen in Container** and the first build downloads the Music Assistant server.

- Run the task **Run Music Assistant** (Terminal → Run Task), or `scripts/run.sh`, or
  press F5: a dev-mode server starts at <http://localhost:8095> with this repository
  as its local provider folder. Add the provider under Settings → Music sources and
  play something in the web player.
- `uv run pytest` checks the manifest, the texts and the icon, boots a real server
  that loads the provider as a community provider, and then drives it against the
  live NRK API: browse, search, both podcast shapes, episode ordering and real
  playback bytes. No account is needed.
- `uv run ruff check .`, `uv run ruff format .`, `uv run mypy` and
  `uv run codespell` must pass; `uv run pre-commit install` runs them on every commit.

The server version this provider is developed against is the `music-assistant` line in
`pyproject.toml`. CI moves it to each new server release with `scripts/server_pin.py`,
and the **Catalog checks** job in CI runs the same manifest, requirement and load
checks the community catalog runs on every release.

## Releasing

Publish a GitHub release (not a pre-release) whose tag is the version, such as
`v0.1.0`. The registry of the community catalog looks for new releases once a night,
offers each version to the channels it passes on, and opens an issue here when a
release fails — nothing else is needed.

## Contributing

Issues and pull requests welcome. If NRK changes its API, the weekly scheduled CI run
should catch it — the failure will point at the endpoint that moved.

## License

Apache-2.0, matching Music Assistant. See [LICENSE](LICENSE).

Not affiliated with or endorsed by NRK. NRK's content remains subject to
[NRK's own terms of use](https://info.nrk.no/vilkar/).
