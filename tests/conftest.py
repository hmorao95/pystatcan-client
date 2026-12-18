"""This module provides shared pytest fixtures."""

from __future__ import annotations  # For postponed evaluation of annotations

import pytest  # For the fixture decorator

# wrapkit's fixtures: recorded sleeps, fresh throttles.
pytest_plugins = ["wrapkit.testing"]


@pytest.fixture(autouse=True)
def sleeps(wrapkit_fresh_throttles: None, wrapkit_sleeps: list[float]) -> list[float]:
    """
    This function records wrapkit's sleeps instead of sleeping.

    Also gives every test an empty shared throttle history: throttles keyed by
    host share one request history per process. wrapkit's clock moves on only
    by the sleeps recorded, so the waits are exact.

    Args:
        wrapkit_fresh_throttles (None): Clears the shared throttle state.
        wrapkit_sleeps (list[float]): The sleeps wrapkit asked for.

    Returns:
        list[float]: Every sleep requested during the test, in order.
    """
    return wrapkit_sleeps
