# NRK Radio provider for Music Assistant

Listen to podcasts from **NRK**, the Norwegian public broadcaster, inside
[Music Assistant](https://music-assistant.io).

No account, API key or login is needed. NRK's podcast API is open, and episodes are
plain MP3 files, so Music Assistant streams them directly.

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

Music Assistant loads providers only from inside its own package directory, so
installing means getting `nrk_radio/` to `music_assistant/providers/nrk_radio`. The
path contains the image's Python version, which changes between releases — the
included script finds it for you.

```bash
git clone https://github.com/fyksen/ma-provider-nrk-radio.git
cd ma-provider-nrk-radio
./install.sh
```

That prints the exact `volumes:` line for your setup, for example:

```yaml
services:
  music-assistant-server:
    volumes:
      - /path/to/ma-provider-nrk-radio/nrk_radio:/app/venv/lib/python3.14/site-packages/music_assistant/providers/nrk_radio:ro
```

Add it to your `compose.yml`, then:

```bash
docker compose up -d
```

Finally, in Music Assistant go to **Settings → Music Providers → Add Provider →
NRK Radio**. The only setting is an optional cap on episodes fetched per podcast
(0 = all, most recent kept), useful for series with hundreds of episodes.

### Other install options

| Command | What it does |
| --- | --- |
| `./install.sh` | Print the bind-mount line for a running container (recommended) |
| `./install.sh --copy` | Copy straight into the running container — quick to try, but lost when the container is recreated |
| `./install.sh --venv <path>` | Install into a source checkout or venv |

Set `MA_CONTAINER=<name>` if your container isn't called `music-assistant-server`.

Re-run `./install.sh` after a major Music Assistant upgrade to check the path still
matches — a Python version bump in the image changes it, and the mount would silently
land in the wrong place.

## Notes and limitations

- **Geo-blocking.** Most NRK podcasts play worldwide, but some content is restricted
  to Norway. That surfaces as a clear "only available in Norway" error rather than a
  generic playback failure.
- **No login.** NRK accounts add favourites and cross-device resume. Neither is used
  here, so "library" means the podcasts you add within Music Assistant, and resume
  positions are Music Assistant's own.
- **Podcasts only.** Live radio channels and on-demand radio programmes are a
  different part of NRK's API and are not covered.
- **Icon.** The manifest uses the generic `mdi-podcast` icon rather than shipping a
  copy of NRK's logo, which is a trademark.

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
parsing.

Item ids encode what the API needs to address a thing: a podcast is `<series>` or
`<series> <season>`, and an episode appends its own id to that. NRK ids never contain
a space, so this round-trips cleanly.

## Development

The two scripts in `tests/` run against the live NRK API and cover the catalogue,
every category, search, both podcast shapes, episode ordering, stream resolution and
error handling — including fetching real audio bytes.

```bash
python3 -m venv .venv
.venv/bin/pip install aiohttp music-assistant-models ruff
.venv/bin/python tests/test_api.py
.venv/bin/python tests/test_provider.py
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

`test_provider.py` stubs the handful of symbols the provider imports from Music
Assistant, so it runs without a full server install.

Lint settings are taken from the Music Assistant server repository so the code stays
ready to upstream.

## Contributing

Issues and pull requests welcome. If NRK changes its API, the weekly scheduled CI run
should catch it — the failure will point at the endpoint that moved.

## License

Apache-2.0, matching Music Assistant. See [LICENSE](LICENSE).

Not affiliated with or endorsed by NRK. NRK's content remains subject to
[NRK's own terms of use](https://info.nrk.no/vilkar/).
