"""This module holds the live smoke test against the WDS (opt in with ``-m live``)."""

from __future__ import annotations  # For postponed evaluation of annotations

import pytest  # For the live marker

from pystatcan import (
    StatCan,  # For the client under test
)


# --------------------------------------------------------------------------- #
# Live
# --------------------------------------------------------------------------- #
@pytest.mark.live
def test_live_smoke() -> None:
    """This function checks that the real WDS answers a small request (a few requests, well under 25/s)."""
    client = StatCan()
    frame = client.latest("v41690973", periods=2)
    assert len(frame) == 2
    assert frame["table"].iloc[0] == "18100004"
    assert frame["unit"].iloc[0] == "2002=100"
    assert frame["value"].notna().all()
