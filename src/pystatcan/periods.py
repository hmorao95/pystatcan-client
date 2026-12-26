"""This module turns reference-period labels into dates and gives the release-time bounds and the current day in Ottawa. No HTTP."""

from __future__ import annotations  # For postponed evaluation of annotations

import datetime as dt  # For dates and "today" in Ottawa
import numbers  # For telling a number with decimals from a date
import re  # For the spellings that can be read in two ways
from zoneinfo import ZoneInfo  # For Eastern time

import pandas as pd  # For timestamps, periods and offsets
from wrapkit.frames import (
    period_end,  # For a period label's last day
    period_start,  # For a period label's first day
)

# The WDS dates and times its releases in Eastern time.
_EASTERN = "America/Toronto"

_MINUTE = pd.Timedelta(minutes=1)

# A day in figures that does not start with a four-digit year: 31/08/2026,
# 1.9.2026, 26-08-01.
_YEAR_LAST = re.compile(r"(\d{1,2})[/.\- ](\d{1,2})[/.\- ](\d{4}|\d{1,2})(?!\d)")

# Text that pandas reads as something else without a word: an offset after a
# zone's name (GMT+2 becomes two hours behind GMT), a quarter written with a T
# (2024-T2 becomes February) and a range such as 2026-08-03/2026-08-09 (its end
# becomes an offset).
_MISREAD = re.compile(
    r"(?:GMT|UTC)\s*[+-]"
    r"|^\d{4}[-/ ]?T[1-4]$|^[1-4]T[-/ ]?\d{4}$|^T[1-4][-/ ]?\d{4}$"
    r"|\d/\d{4}-",
    re.IGNORECASE,
)

_MONTHS_A_YEAR = 12


def _year_first(text: str) -> str | None:
    """
    This function puts the year of a day in figures first, if the day can be read in one way only.

    Args:
        text (str): A date argument as text.

    Returns:
        str | None: ``2026-08-31`` for ``31/08/2026`` or ``08/31/2026``, any
        other clear text as given, and ``None`` for text that can be read in
        two ways (``01/09/2026``, ``26-08-01``, ``2026-T3``).
    """
    if _MISREAD.search(text) or not re.search(r"\d{4}", text):
        return None
    match = _YEAR_LAST.match(text)
    if match is None:
        return text
    month, day = sorted((int(match[1]), int(match[2])))
    if len(match[3]) != len("2026") or month < day <= _MONTHS_A_YEAR:
        return None
    return f"{match[3]}-{month:02}-{day:02}{text[match.end() :]}"


def _span(label: object) -> tuple[pd.Timestamp, pd.Timestamp]:
    """
    This function reads any date argument as the first and the last minute it covers.

    A year, a quarter, a month and a day cover all of their time; so does a
    date or period object, or a datetime or timestamp object at midnight. A
    text with a time, and any other datetime or timestamp, is that one minute.

    Args:
        label (object): ``2024``, ``2024-Q2``, ``2024-06``, ``2024-06-15`` (or
            ``20240615``, ``2024/6/15``, ``15 June 2024``),
            ``2024-06-15T08:30``, ``today`` or a date, datetime, timestamp or
            period.

    Returns:
        tuple[pd.Timestamp, pd.Timestamp]: The two minutes, in the zone of the
        argument if it has one.

    Raises:
        ValueError: If the argument is not a date or can be read in two ways.
    """
    if isinstance(label, pd.Period):
        # Its text loses the end of a week and of a fiscal year or quarter.
        return label.start_time, label.end_time.floor("min")
    text = str(label).strip()
    if text.lower() in {"now", "today"}:
        text = _today().isoformat()
    # A number loses a final zero: 2024.10 would be January.
    decimal = isinstance(label, numbers.Real) and not isinstance(
        label, numbers.Integral
    )
    clear = None if decimal else _year_first(text)
    if clear is None:
        msg = (
            f"Cannot tell which date {label!r} is; write a day as 2026-09-01, a "
            "month as 2026-09, a quarter as 2026-Q3, a year as 2026 and a time as "
            "2026-09-01T08:30 (with a zone: 2026-09-01T08:30-04:00)."
        )
        raise ValueError(msg)
    first, after = period_start(clear), period_end(clear)
    if first != after:
        return first, after - _MINUTE
    period = pd.Period(clear)
    if period.end_time.date() > period.start_time.date() or period.freqstr == "D":
        return period.start_time, period.end_time.floor("min")
    if isinstance(label, dt.datetime):
        first = pd.Timestamp(label)  # Keeps the zone, not only its offset.
    if not isinstance(label, str) and first == first.normalize():
        return first, first + pd.DateOffset(days=1) - _MINUTE
    return first, first


def _start_date(label: object) -> dt.date:
    """
    This function returns the first day that a date argument covers.

    Args:
        label (object): Any spelling :func:`_span` reads.

    Returns:
        dt.date: The first day of the period, or the day itself.
    """
    return _span(label)[0].date()


def _end_date(label: object) -> dt.date:
    """
    This function returns the last day that a date argument covers.

    Args:
        label (object): Any spelling :func:`_span` reads: ``2024`` gives
            2024-12-31, and ``2024-06-15`` or ``20240615`` that day.

    Returns:
        dt.date: The last day of the period, or the day itself.
    """
    return _span(label)[1].date()


def _release_bound(label: object, *, end: bool) -> str:
    """
    This function spells a release-time bound as the WDS wants it, ``YYYY-MM-DDTHH:MM`` in Eastern time.

    A day without a time covers the whole day: ``00:00`` as a start, ``23:59``
    as an end. Longer periods (``2024-06``) cover their first or last day. A
    time with a zone is converted to Eastern time; one without is Eastern
    time already.

    Args:
        label (object): Any spelling :func:`_span` reads.
        end (bool): Whether this is the end bound.

    Returns:
        str: The bound.
    """
    bound = _span(label)[end]
    if bound.tzinfo is not None:
        bound = bound.tz_convert(_EASTERN)
    return bound.strftime("%Y-%m-%dT%H:%M")


def _today() -> dt.date:
    """
    This function returns today's date in Ottawa, where the WDS dates its releases.

    Returns:
        dt.date: Today, Eastern time.
    """
    return dt.datetime.now(tz=ZoneInfo(_EASTERN)).date()
