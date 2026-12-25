# Changelog

All notable changes to the NRK Radio provider for Music Assistant. Each version
is published as a GitHub release of this repository.

## 0.3.1 — 25 December 2026

### Added: episode listings show the account's listening progress

Episode listings now mark episodes as played, and show how far the account got,
from NRK's own listening history — the way NRK's apps show them. Each instance
reads its own account's progress, so a household's instances each reflect their
user's history. Music Assistant's own play history still applies on top, per
user, wherever it is newer. The README's per-user section now covers the
episode listings too, including how to keep each account's instance visible
only to its user so every listing and play follows the person.

### Fixed: accounts mixing each other's sessions

NRK's session endpoint answers with auth cookies of its own, and on Music
Assistant's shared HTTP session the cookie jar carried them from one account's
calls into the next account's: the second account's verification was answered
as the first account, so an added instance stored the first user's name and id
with the second user's cookie, and synced the first user's favourites and
progress instead. Every account now gets a private session of its own, whose
empty cookie jar keeps other accounts' cookies out.

- An identity stored from a contaminated verification corrects itself on the
  next load: the session proves whose account it is, and the stored id and name
  follow it.
- The setup flow names the common paste mistakes instead of reporting them as a
  rejected cookie: several values pasted together, or the row next to the
  cookie, are told apart from one clean `nrk-auth-v2` value.
- The README now documents that NRK keeps one login per browser, and how to
  keep several accounts signed in side by side.

## 0.3.0 — 25 December 2026

### Multiple NRK accounts

One provider instance holds one NRK account, and the provider can be added once
per account — the same pattern Music Assistant's Spotify provider uses. Each
instance is named after the NRK user it is signed in as (for example
*NRK Radio [Fredrik]*), and keeps that account's favourites, resume positions
and progress reporting.

- Adding the provider now asks whether to sign in with an NRK account. The
  pasted cookie is checked with NRK before the instance is created, so a typo
  never leaves a broken setup behind.
- The provider's settings show who the instance is signed in as instead of the
  cookie. The cookie is managed by the (re)configure flow, which is also how an
  expired one is replaced.
- A cookie stored by 0.2.0 keeps working: on the first load after upgrading it
  moves to its new place on its own.

### Which account a play is logged to

Playback progress is reported to every account that has the played podcast in
its favourites, and to no others. Restricting each user's music sources to
their own NRK instance logs plays per person instead; the README documents the
details.

Released on Christmas Day — god jul! 🎄

## 0.2.0 — 24 December 2026

### NRK account sync (new, optional)

Connect your NRK account with a one-time browser login, and Music Assistant and
NRK keep each other up to date. No username or password is asked for or stored:
NRK's own app logs in through a browser, and so does this provider — you paste
the session cookie of a browser that is logged in to <https://radio.nrk.no>.

With a valid session the provider:

- **Syncs favourites both ways.** Your NRK Radio favourites become the
  provider's library, and favouriting a podcast in Music Assistant adds it on
  NRK's side, and the other way around.
- **Imports listening progress as resume positions.** An episode started in the
  NRK app continues where you left off in Music Assistant.
- **Reports playback progress back to NRK.** Your NRK history stays current
  when you listen through Music Assistant.

The cookie is stored encrypted by Music Assistant and is sent only to NRK. An
account stays optional: without one, the open catalogue, search and playback
work exactly as before.

### Session health

- The session is verified when the provider loads and every six hours after
  that.
- When NRK ends the session, the provider shows up as needing attention in
  Music Assistant's settings and account sync stops — while the open catalogue
  and playback keep working. Account calls fail fast instead of retrying a
  cookie that is known to be rejected.
- A **Check NRK login** button in the provider's settings verifies a pasted
  cookie immediately, handy right after pasting a fresh one.
- A broken or unreachable endpoint is never mistaken for an expired cookie:
  network errors, timeouts and server-side failures are logged and retried on
  the next check.
- A working session clears the flag again, both through the check and
  automatically on the reload that follows a settings change.

### Getting the cookie

- `scripts/firefox_cookies.py` reads the session cookies straight from the
  local Firefox profile — no browser automation, so Cloudflare's checks are
  not involved.
- `scripts/login.py` opens a browser, waits for you to log in and prints the
  full Cookie header to paste.

### Internal

- `NrkAuth.verify()` checks the browser session directly and tells a rejected
  cookie (`LoginFailed`) apart from an endpoint that cannot be reached
  (`NrkSessionUnavailable`), so a provider reload no longer reports a broken
  endpoint as an auth problem.
- New tests: session verification against a fake endpoint, and a server-driven
  test of the expire, fail-fast and recover cycle.

Released on Christmas Eve — merry Christmas, and god jul! 🎄
