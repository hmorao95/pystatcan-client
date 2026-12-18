"""This module tests :mod:`pystatcan.periods`."""

from __future__ import annotations  # For postponed evaluation of annotations

import datetime as dt  # For the expected dates

from pystatcan import (
    periods,  # For the period helpers under test
)


def test_dates() -> None:
    """This function checks that period bounds cover their whole period; full dates are kept."""
    assert periods._start_date("2020") == dt.date(2020, 1, 1)
    assert periods._end_date("2020") == dt.date(2020, 12, 31)
    assert periods._end_date("2024-Q2") == dt.date(2024, 6, 30)
    assert periods._end_date("2024-06-15") == dt.date(2024, 6, 15)
    assert periods._release_bound("2026-11-16", end=False) == "2026-11-16T00:00"
    assert periods._release_bound("2026-11", end=True) == "2026-11-30T23:59"
    assert periods._release_bound("2026-11-16T08:30", end=True) == "2026-11-16T08:30"
    assert isinstance(periods._today(), dt.date)
