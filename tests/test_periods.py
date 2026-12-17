"""Tests for :mod:`pystatcan.periods`."""

from __future__ import annotations

import datetime as dt

from pystatcan import (
    periods,
)


def test_dates() -> None:
    """Period bounds cover their whole period; full dates are kept."""
    assert periods._start_date("2020") == dt.date(2020, 1, 1)
    assert periods._end_date("2020") == dt.date(2020, 12, 31)
    assert periods._end_date("2024-Q2") == dt.date(2024, 6, 30)
    assert periods._end_date("2024-06-15") == dt.date(2024, 6, 15)
    assert periods._release_bound("2026-11-16", end=False) == "2026-11-16T00:00"
    assert periods._release_bound("2026-11", end=True) == "2026-11-30T23:59"
    assert periods._release_bound("2026-11-16T08:30", end=True) == "2026-11-16T08:30"
    assert isinstance(periods._today(), dt.date)
