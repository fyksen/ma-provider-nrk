#!/usr/bin/env python3
"""
Read NRK Radio session cookies directly from the local Firefox profile.

This avoids Cloudflare's automation checks because it does not open a browser.
It prints one Cookie header, ready to paste into Music Assistant.

Usage:

    uv run python scripts/firefox_cookies.py
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

AUTH_COOKIE_NAMES = (
    "nrk-auth-v2",
    "nrk-auth-h",
    "nrk-auth-opsession",
    "nrk-auth-flag",
    "nrk.login",
    "nrk-user-sid",
)

FIREFOX_PROFILE_ROOTS = (
    Path.home() / ".mozilla" / "firefox",
    Path.home() / ".var" / "app" / "org.mozilla.firefox" / "config" / "mozilla" / "firefox",
)


def main() -> None:
    """Print the NRK Radio Cookie header from the newest Firefox profile."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile",
        type=Path,
        default=None,
        help="Firefox profile directory or cookies.sqlite file (defaults to the newest profile)",
    )
    args = parser.parse_args()

    database = _cookie_database(args.profile)
    cookie = _read_cookie_header(database)
    if cookie is None:
        raise SystemExit(
            "No NRK Radio session cookies found. Log in at https://radio.nrk.no in Firefox first."
        )
    print(cookie)


def _cookie_database(profile: Path | None) -> Path:
    """
    Return the cookies.sqlite file to read.

    :param profile: A user-supplied profile directory or cookies.sqlite path.
    """
    if profile is not None:
        if profile.is_dir():
            profile /= "cookies.sqlite"
        if not profile.is_file():
            raise SystemExit(f"Firefox cookie database not found: {profile}")
        return profile

    databases = [
        database
        for root in FIREFOX_PROFILE_ROOTS
        if root.is_dir()
        for database in root.glob("*/cookies.sqlite")
        if database.is_file()
    ]
    if not databases:
        roots = ", ".join(str(root) for root in FIREFOX_PROFILE_ROOTS)
        raise SystemExit(f"No Firefox profile found under: {roots}")
    return max(databases, key=lambda database: database.stat().st_mtime)


def _read_cookie_header(database: Path) -> str | None:
    """
    Return the NRK auth Cookie header stored in a Firefox cookie database.

    :param database: Path to Firefox's cookies.sqlite file.
    """
    with TemporaryDirectory(prefix="nrk-firefox-cookies-") as temporary:
        copy = Path(temporary) / "cookies.sqlite"
        shutil.copy2(database, copy)
        # Firefox keeps recent cookies in a write-ahead log. Copy it too so the
        # snapshot is complete even while the browser is running.
        for suffix in ("-wal", "-shm"):
            source = Path(str(database) + suffix)
            if source.is_file():
                shutil.copy2(source, Path(str(copy) + suffix))

        connection = sqlite3.connect(f"file:{copy}?mode=ro", uri=True)
        try:
            rows = connection.execute(
                """
                SELECT host, name, value
                FROM moz_cookies
                WHERE host IN ('radio.nrk.no', '.nrk.no')
                ORDER BY host, name
                """
            ).fetchall()
        finally:
            connection.close()

    cookies = [
        f"{name}={value}" for _host, name, value in rows if name in AUTH_COOKIE_NAMES and value
    ]
    if not cookies:
        return None
    return "; ".join(cookies)


if __name__ == "__main__":
    main()
