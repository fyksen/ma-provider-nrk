#!/usr/bin/env python3
"""
Open a browser, let you log in to NRK, and print the session cookie.

Run it with:

    uv run --with playwright python scripts/login.py

Playwright's Chromium is downloaded separately the first time with:

    uv run --with playwright playwright install chromium

The script never sees or stores your NRK password; NRK's own login page handles
it. When login is detected, it prints the Cookie header to paste into the
provider's "NRK session cookie" setting.
"""

from __future__ import annotations

import argparse
import asyncio

from playwright.async_api import BrowserContext, async_playwright

LOGIN_URL = "https://radio.nrk.no/mittinnhold"
COOKIE_NAMES = (
    "nrk-auth-v2",
    "nrk-auth-h",
    "nrk-user-sid",
    "nrk-nrk-auth-opsession",
    "nrk.opsession",
    "nrkidsrv",
)
TIMEOUT_SECONDS = 300


async def main() -> None:
    """Run the interactive login helper."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()

    print("Opening NRK Radio. Log in with your NRK account in the browser window.")
    print("The script will continue automatically after login is detected.\n")

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=False)
        context = await browser.new_context()
        page = await context.new_page()
        await page.goto(LOGIN_URL)

        cookie_header = await _wait_for_session_cookie(context)
        if cookie_header is None:
            print("\nNo NRK session cookie was found before the timeout.")
            print("Try again and make sure the browser shows you as logged in.")
        else:
            print("\nNRK login detected. Paste this into Music Assistant:")
            print("\n" + cookie_header + "\n")

        print("Press Enter to close the browser...")
        await asyncio.to_thread(input)
        await browser.close()


async def _wait_for_session_cookie(context: BrowserContext) -> str | None:
    """
    Wait until NRK sets the session cookie and return a Cookie header.

    :param context: The Playwright browser context.
    """
    for _ in range(TIMEOUT_SECONDS):
        cookies = await context.cookies("https://radio.nrk.no")
        values = {
            cookie["name"]: cookie["value"] for cookie in cookies if cookie["name"] in COOKIE_NAMES
        }
        if "nrk-auth-v2" in values or "nrk-user-sid" in values:
            return "; ".join(f"{name}={values[name]}" for name in COOKIE_NAMES if name in values)
        await asyncio.sleep(1)
    return None


if __name__ == "__main__":
    asyncio.run(main())
