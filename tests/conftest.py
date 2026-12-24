"""
Enable the server's test fixture.

`mass` gives a started server in dev mode with this repository as its local provider folder.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest

from tests import FakeSessionEndpoint

pytest_plugins = ["music_assistant.testing"]


@pytest.fixture
async def nrk_session_endpoint() -> AsyncGenerator[FakeSessionEndpoint]:
    """Serve NRK's session endpoint shape on the loopback interface."""
    fake = FakeSessionEndpoint()
    await fake.server.start_server()
    try:
        yield fake
    finally:
        await fake.server.close()
