# NRK Radio provider for Music Assistant

Listen to podcasts from **NRK**, the Norwegian public broadcaster, inside
[Music Assistant](https://music-assistant.io).

No account is needed for the catalogue: NRK's podcast API is open, and episodes are
plain MP3 files, so Music Assistant streams them directly. An optional one-time
browser login adds NRK favourites and listening-progress sync.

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
  up new episodes. With an NRK account, the library is your NRK favourites instead.
- **Account sync (optional).** Log in once in a browser, paste the resulting session
  cookie into the provider's setup form, and Music Assistant syncs favourites and
  listening progress with NRK Radio. Add one instance per NRK account; each is
  named after its user.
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

Adding the provider asks whether to sign in with an NRK account; that is
optional, and the section below covers it. The only setting beyond it is an
optional cap on episodes fetched per podcast (0 = all, most
recent kept), useful for series with hundreds of episodes. With a cap set the
provider stops fetching as soon as it has that many, so a long-running series such
as Dagsnytt 18 (3,700+ episodes) lists quickly; uncapped, its full catalogue takes
a few seconds the first time and is then cached for six hours.

## Optional NRK account sync

NRK's own Android app does not send your username and password to a native login
API. It opens NRK's login page in a browser, where Cloudflare Turnstile is handled,
and exchanges the resulting browser session for tokens. The provider therefore does
not ask for your password either.

To connect your account:

1. Log in once at <https://radio.nrk.no> in a normal browser.
2. In Music Assistant, add the NRK Radio provider and tick **Sign in with an
   NRK account**.
3. Paste the full Cookie header for `radio.nrk.no` into the form.

Music Assistant checks the cookie with NRK before the instance is created, so a
typo never leaves you with a broken setup. The instance's settings then show who
it is signed in as, and the cookie itself is managed by the flow: reconfigure
the instance — the settings page offers it, and the same form comes back — to
replace the cookie, for example when it has expired.

Paste either one bare `nrk-auth-v2` value — the easiest: in the browser's
developer tools under Storage → Cookies → `https://radio.nrk.no`, copy the Value
of the `nrk-auth-v2` row — or the complete Cookie header, but never several
values pasted together. A correct value is one long run of letters, digits,
dashes and underscores with nothing around it, and only the `radio.nrk.no`
host's cookie works: the same cookie name on `tv.nrk.no` or `www.nrk.no` is
rejected. The flow names the mistake when something else rides along.

The current NRK web session commonly sets cookies such as `nrk-auth-v2`,
`nrk-auth-h`, `nrk-nrk-auth-opsession`, `nrk.opsession`, and `nrkidsrv`. Copy all
of them rather than trying to pick one; the provider sends that header only to
NRK.

The cookies are easiest to find in your browser's developer tools under
**Application/Storage → Cookies → https://radio.nrk.no**. They are HttpOnly, so
they are not visible to `document.cookie`, but they are visible in the
developer-tools cookie list. They may be stored for the `nrk.no` domain rather
than the exact `radio.nrk.no` host.

This repository has two helpers.

If you use Firefox, this command reads the cookies directly from your local
Firefox profile and does not open a browser, so Cloudflare's automation checks
are not involved:

```sh
uv run python scripts/firefox_cookies.py
```

It prints the full Cookie header to paste into Music Assistant.

If the browser-based helper is preferred, run:

```sh
uv run --with playwright playwright install chromium
uv run --with playwright python scripts/login.py
```

It opens a browser, waits for you to log in, and prints the full Cookie header to
paste into Music Assistant.

With a valid cookie the provider:

- uses your NRK favourites as its library;
- adds and removes NRK favourites from Music Assistant;
- imports NRK listening progress as resume positions;
- marks episodes as played, and shows listening progress, from the account's NRK
  history — per account, so a household's instances each show their own;
- reports playback progress from Music Assistant back to NRK.

The cookie is stored encrypted by Music Assistant and is sent only to NRK. NRK's
browser sessions normally last about a year, but NRK can end one early — logging
out of NRK, changing your password or NRK-side session rotation all do. The
provider checks the session when it loads and every six hours after that, and a
**Check NRK login** button in the provider's settings checks it immediately.

When NRK no longer accepts the cookie, the provider shows up as needing
attention in Music Assistant's settings, the account sync stops, and the open
catalogue keeps working. A hiccup at NRK's end is not mistaken for an expired
cookie: it is logged and retried on the next check. To restore sync, log in at
<https://radio.nrk.no> again, reconfigure the instance with the fresh cookie and
press **Check NRK login**.

### Multiple accounts

One provider instance holds one NRK account, and the provider can be added once
per account — the same pattern Music Assistant's Spotify provider uses. Each
instance is named after the NRK user it is signed in as, so two accounts show up
as *NRK Radio [Fredrik]* and *NRK Radio [Kaja]*, and each keeps its own
favourites, resume positions and progress. A podcast that only one account
follows is synced only there; a podcast both accounts follow appears once in the
Music Assistant library, served by both.

NRK keeps one login per browser: signing in to the second account in the same
browser ends the first one's session — including a copy already pasted into
Music Assistant — and signing out ends it too. Keep every account signed in in
its own browser, or in its own Firefox Multi-Account Container, and copy each
cookie from the browser it lives in.

### Per-user listings and plays

A podcast that both accounts follow appears once in the Music Assistant
library, and its episode listing is served by one account's instance: the
played marks and listening progress the listing shows are that account's.
Without further setup, every user who may see that instance gets the same
listing — typically the first account's — even though Music Assistant's own
play history is always per user.

Playback progress is reported to every account that has the played podcast in
its favourites, and to no others. When only one account follows a podcast there
is nothing to decide: whoever plays it, that account's history is updated.

When several accounts follow the same podcast, Music Assistant can keep the
whole experience per person: make each instance visible only to its own user —
Settings → Music sources → the instance → set its owner and its sharing to
private — or restrict each user's music sources to their own NRK instance in
their user settings. Each user's episode listings then show their own NRK
history, a play is logged once, to the account of the user who pressed play,
and resume positions are read from that account first too.

## Notes and limitations

- **Geo-blocking.** Most NRK podcasts play worldwide, but some content is restricted
  to Norway. That surfaces as a clear "only available in Norway" error rather than a
  generic playback failure.
- **No password storage.** NRK's own app logs in through a browser, and so does this
  provider: you paste a browser session cookie once. Without that optional cookie,
  "library" means the podcasts you add within Music Assistant, and resume positions
  are Music Assistant's own.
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
| Session token | `radio.nrk.no/_auth/web/session/token/refresh` |
| Favourites | `/radio/userdata/{userId}/favourites` |
| Listening progress | `/radio/userdata/{userId}/progress…` |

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
- To exercise account syncing locally, set `NRK_SESSION_COOKIE` to the Cookie header
  printed by `scripts/login.py` or `scripts/firefox_cookies.py` and run
  `uv run pytest tests/test_account_live.py`.
- `uv run ruff check .`, `uv run ruff format .`, `uv run mypy` and
  `uv run codespell` must pass; `uv run pre-commit install` runs them on every commit.

The server version this provider is developed against is the `music-assistant` line in
`pyproject.toml`. CI moves it to each new server release with `scripts/server_pin.py`,
and the **Catalog checks** job in CI runs the same manifest, requirement and load
checks the community catalog runs on every release.

## Releasing

Document the changes in [CHANGELOG.md](CHANGELOG.md), then publish a GitHub
release (not a pre-release) whose tag is the version, such as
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
