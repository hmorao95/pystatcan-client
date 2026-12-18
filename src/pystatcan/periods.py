"""This module turns reference-period labels into dates and gives the release-time bounds and the current day in Ottawa. No HTTP."""

from __future__ import annotations  # For postponed evaluation of annotations

import datetime as dt  # For dates and "today" in Ottawa
import re  # For the release-bound pattern
from zoneinfo import ZoneInfo  # For Eastern time for "today"

import pandas as pd  # For timestamps and release bounds
from wrapkit.frames import (
    period_end,  # For a period label's last day
    period_start,  # For a period label's first day
)

# A full date: an end bound given as a day is inclusive and kept as is.
_FULL_DATE = re.compile(r"^\s*\d{4}-\d{2}-\d{2}")


def _start_date(label: object) -> dt.date:
    """
    This function returns the first day of a period label.

    Args:
        label (object): ``2024``, ``2024-Q2``, ``2024-06``, ``2024-06-15`` or a
            date.

    Returns:
        dt.date: The first day of the period.
    """
    return period_start(str(label)).date()


def _end_date(label: object) -> dt.date:
    """
    This function returns the last day of a period label (a full date is kept as is).

    Args:
        label (object): ``2024`` (to 2024-12-31), ``2024-Q2``, ``2024-06``,
            ``2024-06-15`` or a date.

    Returns:
        dt.date: The last day of the period.
    """
    text = str(label)
    end = period_end(text)
    if _FULL_DATE.match(text):
        return end.date()
    return (end - pd.Timedelta(days=1)).date()


def _release_bound(label: object, *, end: bool) -> str:
    """
    This function spells a release-time bound as the WDS wants it, ``YYYY-MM-DDTHH:MM``.

    A day without a time covers the whole day: ``00:00`` as a start, ``23:59``
    as an end. Longer periods (``2024-06``) cover their first or last day.

    Args:
        label (object): A period label, a date or a timestamp.
        end (bool): Whether this is the end bound.

    Returns:
        str: The bound.
    """
    text = str(label).strip()
    if re.search(r"\d[T ]\d{1,2}:\d{2}", text):
        return pd.Timestamp(text).strftime("%Y-%m-%dT%H:%M")
    day = _end_date(text) if end else _start_date(text)
    return f"{day.isoformat()}T{'23:59' if end else '00:00'}"


def _today() -> dt.date:
    """
    This function returns today's date in Ottawa, where the WDS dates its releases.

    Returns:
        dt.date: Today, Eastern time.
    """
    return dt.datetime.now(tz=ZoneInfo("America/Toronto")).date()
