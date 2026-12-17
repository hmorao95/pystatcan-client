"""Shared pytest fixtures."""

from __future__ import annotations

import pytest
import wrapkit.http


@pytest.fixture(autouse=True)
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """
    Record wrapkit's and the client's sleeps instead of sleeping.

    Also gives every test an empty shared throttle history: throttles keyed by
    host share one request history per process.

    Args:
        monkeypatch (pytest.MonkeyPatch): Patches ``time.sleep`` and clears
            wrapkit's shared throttle state.

    Returns:
        list[float]: Every sleep requested during the test, in order.
    """
    recorded: list[float] = []
    monkeypatch.setattr(wrapkit.http, "_SHARED", {})
    monkeypatch.setattr("wrapkit.http.time.sleep", recorded.append)
    monkeypatch.setattr("pystatcan.client.time.sleep", recorded.append)
    return recorded
