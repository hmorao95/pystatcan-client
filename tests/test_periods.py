"""This module tests :mod:`pystatcan.periods`."""

from __future__ import annotations  # For postponed evaluation of annotations

import datetime as dt  # For date arguments and the expected dates
from typing import Any  # For untyped bad arguments
from zoneinfo import ZoneInfo  # For times in Eastern time and elsewhere

import numpy as np  # For NumPy dates
import pandas as pd  # For timestamps and periods
import pytest  # For parametrize, raises and monkeypatch

from pystatcan import (
    periods,  # For the period helpers under test
)

TORONTO = ZoneInfo("America/Toronto")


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


@pytest.mark.parametrize(
    "given",
    [
        "2026-08-31",
        "20260831",
        20260831,
        "2026/08/31",
        "2026/8/31",
        "2026-8-31",
        "2026.08.31",
        "31 August 2026",
        "Aug 31, 2026",
        "31/08/2026",
        "08/31/2026",
        " 2026-08-31 ",
        dt.date(2026, 8, 31),
        dt.datetime(2026, 8, 31),  # ruff: ignore[call-datetime-without-tzinfo] - a day without a zone
        pd.Timestamp("2026-08-31"),
        pd.Period("2026-08-31"),
        np.datetime64("2026-08-31"),
        np.datetime64("2026-08-31T00:00:00", "ns"),
    ],
    ids=repr,
)
def test_every_spelling_of_a_day_is_that_day(given: object) -> None:
    """This function checks that a day covers itself as a start and as an end, however it is written."""
    day = dt.date(2026, 8, 31)
    assert periods._start_date(given) == day
    assert periods._end_date(given) == day
    assert periods._release_bound(given, end=False) == "2026-08-31T00:00"
    assert periods._release_bound(given, end=True) == "2026-08-31T23:59"


@pytest.mark.parametrize(
    ("given", "first", "last"),
    [
        (2026, "2026-01-01", "2026-12-31"),
        ("2024Q2", "2024-04-01", "2024-06-30"),
        ("2024-6", "2024-06-01", "2024-06-30"),
        ("2024/06", "2024-06-01", "2024-06-30"),
        ("202406", "2024-06-01", "2024-06-30"),
        ("06/2024", "2024-06-01", "2024-06-30"),
        ("Jun 2024", "2024-06-01", "2024-06-30"),
        (pd.Period("2024Q2"), "2024-04-01", "2024-06-30"),
        # A week, and the fiscal year and quarter that end in March 2026.
        (pd.Period("2026-08-05", freq="W"), "2026-08-03", "2026-08-09"),
        (pd.Period("2026", freq="Y-MAR"), "2025-04-01", "2026-03-31"),
        (pd.Period("2026Q4", freq="Q-MAR"), "2026-01-01", "2026-03-31"),
        (np.datetime64("2024-06"), "2024-06-01", "2024-06-30"),
    ],
)
def test_every_spelling_of_a_period_covers_it(
    given: object, first: str, last: str
) -> None:
    """This function checks that a year, a quarter, a month and a week cover all their days."""
    assert periods._start_date(given).isoformat() == first
    assert periods._end_date(given).isoformat() == last
    assert periods._release_bound(given, end=False) == f"{first}T00:00"
    assert periods._release_bound(given, end=True) == f"{last}T23:59"


@pytest.mark.filterwarnings("ignore:Parsing")
def test_a_quarter_written_first_covers_it() -> None:
    """This function checks that 2Q2024, which pandas is about to drop, ends with the quarter."""
    assert periods._start_date("2Q2024") == dt.date(2024, 4, 1)
    assert periods._end_date("2Q2024") == dt.date(2024, 6, 30)


@pytest.mark.parametrize(
    "bad",
    [
        "01/09/2025",
        "1.9.2025",
        "01-09-2025",
        "01/09/2025 08:30",
        "26-08-01",
        "01/08/26",
        "1 Aug 26",
        2024.10,
        float("nan"),
        "2026-08-01 10:00 GMT+2",
        "2024-T2",
        "2024T2",
        "T2 2024",
        "2t2024",
        "2026-08-03/2026-08-09",
        "",
        None,
        True,
        pd.NaT,
    ],
)
def test_unclear_dates_are_refused(bad: Any) -> None:
    """This function checks that a date that can be read in two ways is refused, with the accepted forms."""
    for read in (periods._start_date, periods._end_date):
        with pytest.raises(ValueError, match="write a day as 2026-09-01"):
            read(bad)
    with pytest.raises(ValueError, match="write a day as 2026-09-01"):
        periods._release_bound(bad, end=True)


@pytest.mark.parametrize("bad", ["2026-13-01", "31/31/2026", "2023/2024", "2024-W23"])
def test_impossible_dates_are_refused(bad: str) -> None:
    """This function checks that text that names no day or period is refused."""
    with pytest.raises(ValueError, match="Cannot parse"):
        periods._end_date(bad)


def test_today_is_the_day_in_ottawa(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that today, as text, is Ottawa's day and not this computer's."""
    monkeypatch.setattr(periods, "_today", lambda: dt.date(2026, 11, 16))
    assert periods._end_date("today") == dt.date(2026, 11, 16)
    assert periods._release_bound("Today", end=True) == "2026-11-16T23:59"


@pytest.mark.parametrize(
    ("given", "sent"),
    [
        # Eastern time already.
        ("2026-09-14T08:30", "2026-09-14T08:30"),
        ("20260914T0830", "2026-09-14T08:30"),
        ("2026-09-14 8:30 PM", "2026-09-14T20:30"),
        ("2026-09-14T00:00", "2026-09-14T00:00"),
        (pd.Timestamp("2026-09-14 08:30"), "2026-09-14T08:30"),
        (dt.datetime(2026, 9, 14, 8, 30, tzinfo=TORONTO), "2026-09-14T08:30"),
        # Four hours behind UTC in summer, five in winter.
        ("2026-09-14T12:30Z", "2026-09-14T08:30"),
        ("2026-09-14T14:30+02:00", "2026-09-14T08:30"),
        ("2026-12-14T13:30Z", "2026-12-14T08:30"),
        (dt.datetime(2026, 9, 14, 12, 30, tzinfo=dt.UTC), "2026-09-14T08:30"),
        (pd.Timestamp("2026-09-14 13:30", tz="Europe/Lisbon"), "2026-09-14T08:30"),
        ("2026-09-14T03:00Z", "2026-09-13T23:00"),
        # 8 March 2026: 02:00 becomes 03:00.
        ("2026-03-08T06:59Z", "2026-03-08T01:59"),
        ("2026-03-08T07:00Z", "2026-03-08T03:00"),
        ("2026-03-08T12:30Z", "2026-03-08T08:30"),
        # 1 November 2026: 02:00 becomes 01:00.
        ("2026-11-01T05:30Z", "2026-11-01T01:30"),
        ("2026-11-01T06:30Z", "2026-11-01T01:30"),
        ("2026-11-01T13:30Z", "2026-11-01T08:30"),
    ],
)
def test_times_are_sent_in_eastern_time(given: object, sent: str) -> None:
    """This function checks that a time with a zone is converted to Eastern time and one without is kept."""
    assert periods._release_bound(given, end=False) == sent
    assert periods._release_bound(given, end=True) == sent


@pytest.mark.parametrize("day", ["2026-03-08", "2026-11-01"])
def test_a_day_of_a_clock_change_is_whole(day: str) -> None:
    """This function checks that midnight in Eastern time stands for its day, 23 or 25 hours long."""
    for given in (day, pd.Timestamp(day), pd.Timestamp(day, tz="America/Toronto")):
        assert periods._release_bound(given, end=False) == f"{day}T00:00"
        assert periods._release_bound(given, end=True) == f"{day}T23:59"


def test_midnight_elsewhere_is_the_day_there() -> None:
    """This function checks that midnight in another zone stands for that zone's day, in Eastern time."""
    day = pd.Timestamp("2026-09-14", tz="UTC")
    assert periods._release_bound(day, end=False) == "2026-09-13T20:00"
    assert periods._release_bound(day, end=True) == "2026-09-14T19:59"
    # A reference period has no zone: the day stays as written.
    assert periods._start_date(day) == periods._end_date(day) == dt.date(2026, 9, 14)
