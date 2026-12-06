"""
Client and helpers for the Statistics Canada Web Data Service (WDS).

Statistics Canada publishes its data tables (the former CANSIM tables, now
"cubes" with an eight-digit product id such as ``18100004``) through a keyless
REST service rooted at ``https://www150.statcan.gc.ca/t1/wds/rest/``. A table
is a grid of dimensions; one cell of that grid is a *series*, named either by
its *vector* (``v41690973``) or by the table and a *coordinate* (the member id
in each of the ten possible dimensions, ``2.2.0.0.0.0.0.0.0.0``). Each value
is a *data point* of a series at a reference period, with a scalar factor
(units, thousands, millions, ...), a symbol (preliminary, revised), a status
(``..`` not available, ``E`` use with caution, ``F`` too unreliable) and a
security level (suppressed).

The WDS mixes GET and POST methods, answers a list of ``{"status", "object"}``
items for some methods and a single envelope for others, and refuses some
methods with HTTP 409 between midnight and the 08:30 (Eastern) daily release.
:class:`StatCan` hides that behind a small, typed client:

  * table search and metadata (:meth:`StatCan.tables`, :meth:`StatCan.metadata`,
    :meth:`StatCan.dimensions`);
  * series information by vector or coordinate (:meth:`StatCan.series_info`,
    :meth:`StatCan.series_info_by_coordinate`);
  * data points as a long DataFrame, one row per vector and reference period:
    the latest N periods (:meth:`StatCan.latest`,
    :meth:`StatCan.latest_by_coordinate`), a reference-period range
    (:meth:`StatCan.get_data`) or a release-time range
    (:meth:`StatCan.released`);
  * what changed in a release (:meth:`StatCan.changed_series`,
    :meth:`StatCan.changed_tables`), the code sets
    (:meth:`StatCan.code_sets`) and full-table CSV downloads
    (:meth:`StatCan.download_table`);
  * CSV/Excel/Parquet/JSON export and incremental updates
    (:meth:`StatCan.update_csv`, :meth:`StatCan.new_observations`).

Every request waits on one throttle held to :data:`WDS_LIMIT` and shared by
every client in the process. Nothing is stored on disk unless asked; the only
memos are the code sets, the table list, table metadata and series
information, kept in memory per client.

Values are returned as published, with the scalar factor in its own columns
(``scalar_factor``, ``scalar_factor_code``): a value of ``21124.0`` with scalar
factor "thousands" means 21,124,000. Pass ``scale=True`` to multiply the
values out to units.

Data source (no key needed):
    https://www.statcan.gc.ca/en/developers/wds

Example:
    >>> from pystatcan import StatCan
    >>> sc = StatCan()
    >>> sc.tables(search="consumer price index monthly")
    >>> sc.latest("v41690973", periods=12)
    >>> sc.get_data(["v41690973", "v2062811"], start="2020-01", end="2024-12")

Command line:
    statcan tables --search "consumer price index"
    statcan latest v41690973 --periods 12
    statcan data "v41690973,v2062811" 2020-01 --out cpi_lfs.csv
"""

from __future__ import annotations

import datetime as dt  # Default "today" for the changed-table list.
import re  # Parses vector, table and coordinate spellings.
import sys  # Reads the CLI's command-line arguments.
import time  # Waits between POST retries.
from collections.abc import Iterable  # Argument shapes.
from pathlib import Path  # Output paths.
from typing import TYPE_CHECKING, Any, Literal, overload
from zoneinfo import ZoneInfo  # Eastern time for "today".

import pandas as pd  # The tabular type returned throughout.
import requests  # HTTP client for the WDS.
from wrapkit.cli import as_text, resolve_out, run, set_parse_fns
from wrapkit.frames import as_polars as _to_polars
from wrapkit.frames import period_end, period_start, tidy_frame
from wrapkit.http import (
    RETRY_ERRORS,
    RateLimit,
    RetryPolicy,
    Throttle,
    get_with_retries,
    user_agent,
)
from wrapkit.incremental import read_existing, select_new, upsert
from wrapkit.io import write_frame
from wrapkit.log import configure_logging, package_logger

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    # polars is an optional extra, imported lazily at runtime (as_polars).
    import polars as pl

__all__ = [
    "BASE_URL",
    "VECTORS_PER_REQUEST",
    "WDS_LIMIT",
    "ReleaseWindowError",
    "StatCan",
    "StatCanError",
    "TableUnavailableError",
    "main",
    "table_number",
]

# Package name: the logger and the polars install hint use it.
_PACKAGE = "pystatcan"
_DIST = "pystatcan-client"

#: Root of the Web Data Service.
BASE_URL = "https://www150.statcan.gc.ca/t1/wds/rest/"

# Throttle key: every client in the process shares one budget for this host.
# The full-table zip files are served from the same host.
_HOST = "www150.statcan.gc.ca"

#: The request limit this client enforces, from the WDS user guide: "Server
#: limits of 50 requests per second with a individual IP address limit of 25
#: requests per second." The robots.txt ``Crawl-delay: 2`` of the host is
#: addressed to crawlers, not to the API.
WDS_LIMIT = RateLimit(
    requests_per_second=25.0,
    source=(
        "https://www.statcan.gc.ca/en/developers/wds/user-guide: 'Server "
        "limits of 50 requests per second with a individual IP address limit "
        "of 25 requests per second' (read 2026-12-05)"
    ),
)

#: Vectors (or coordinates) sent in one request. The user guide says there
#: are limits to the number of data points per request without giving one;
#: longer lists are split into batches of this size.
VECTORS_PER_REQUEST = 100

# Number of dimensions in a coordinate: shorter ones are padded with zeros.
_COORDINATE_LENGTH = 10

# HTTP status the WDS answers while a release is being prepared.
_HTTP_CONFLICT = 409
_HTTP_NOT_FOUND = 404
_HTTP_ERROR = 400

# WDS response status codes that mean "try later" (6) or "not available" (7).
_BEING_PUBLISHED = 6
_UNAVAILABLE = 7

# The response status codes of the code set "wdsResponseStatus", for messages.
_RESPONSE_STATUS = {
    1: "invalid date",
    2: "invalid table and series combination",
    3: "request failed",
    4: "vector is invalid",
    5: "table product id is invalid",
    6: "table is being published",
    7: "table is not available",
    8: "invalid number of reference periods",
}

# Failed items named in an error message.
_SHOWN = 10

_USER_AGENT = user_agent(_DIST, "0.1", "https://github.com/hmorao95/pystatcan-client")

# Columns of a data frame (the default shape), in order.
_DATA_COLUMNS = [
    "date",
    "vector",
    "table",
    "coordinate",
    "title",
    "frequency",
    "value",
    "unit",
    "scalar_factor",
    "scalar_factor_code",
    "decimals",
    "symbol",
    "status",
    "suppressed",
    "release_time",
]

# Dimensions of the tidy shape (date, these, value, unit).
_TIDY_DIMS = ["vector", "table", "coordinate", "title"]

# Row key of a stored extract, and the values compared for revisions.
_KEY = ["vector", "date"]
_COMPARED = ["value", "symbol", "status", "scalar_factor_code"]

_log = package_logger(_PACKAGE)

# Marks the handlers the CLI installs, so a second call replaces them.
_CLI_HANDLER_FLAG = "_pystatcan_cli_handler"


class StatCanError(RuntimeError):
    """An error answer from the Statistics Canada Web Data Service."""


class ReleaseWindowError(StatCanError):
    """
    HTTP 409: the method is locked while the daily release is prepared.

    Statistics Canada updates its data every business day at 08:30 Eastern
    time. From 00:00 to 08:30 ET some methods answer 409, and the methods about
    today's release (changed series and tables) answer 409 until that release
    is out, which on days without a release means all day. The client does not
    retry: try again after 08:30 ET.
    """


class TableUnavailableError(StatCanError):
    """
    A table is being published (WDS status 6) or is not available (status 7).

    Attributes:
        code (int): The WDS response status code, 6 or 7.
    """

    def __init__(self, message: str, code: int) -> None:
        """
        Keep the message and the status code.

        Args:
            message (str): The error message.
            code (int): The WDS response status code.
        """
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------- #
# Argument parsing
# --------------------------------------------------------------------------- #
# Separators between several values given as one string.
_SEPARATORS = re.compile(r"[,;\s]+")


def _split(values: object) -> list[object]:
    """
    Turn one value, a separated string or an iterable into a flat list.

    Args:
        values (object): ``"v1, v2"``, ``"v1;v2"``, ``123``, or an iterable
            of those.

    Returns:
        list[object]: The single values, empty strings dropped.
    """
    if isinstance(values, str):
        return [v for v in _SEPARATORS.split(values.strip()) if v]
    if isinstance(values, Iterable):
        out: list[object] = []
        for value in values:
            out.extend(_split(value))
        return out
    return [values]


def _vector_id(value: object) -> int:
    """
    Read a vector as its number.

    Args:
        value (object): ``"v41690973"``, ``"V41690973"``, ``"41690973"`` or
            ``41690973``.

    Returns:
        int: The vector number.

    Raises:
        ValueError: If the value is not a vector.
    """
    text = str(value).strip()
    match = re.fullmatch(r"[vV]?(\d{1,12})", text)
    if isinstance(value, bool) or match is None or int(match.group(1)) == 0:
        msg = f"Not a vector: {value!r} (expected e.g. 'v41690973' or 41690973)."
        raise ValueError(msg)
    return int(match.group(1))


def _vector_ids(vectors: object) -> list[int]:
    """
    Read one or several vectors, dropping repeats but keeping the order.

    Args:
        vectors (object): A vector, a separated string or an iterable.

    Returns:
        list[int]: The vector numbers.

    Raises:
        ValueError: If no vector is given or one is not a vector.
    """
    ids = list(dict.fromkeys(_vector_id(v) for v in _split(vectors)))
    if not ids:
        msg = "No vector given."
        raise ValueError(msg)
    return ids


def _product_id(table: object) -> int:
    """
    Read a table as its eight-digit product id.

    The table number as printed on the website, ``18-10-0004-01``, ends with a
    two-digit view number that the WDS does not use; it is dropped.

    Args:
        table (object): ``18100004``, ``"18-10-0004-01"``, ``"1810000401"`` or
            ``"18100004"``.

    Returns:
        int: The product id.

    Raises:
        ValueError: If the value is not a table number.
    """
    digits = re.sub(r"[\s-]", "", str(table))
    eight, ten = 8, 10
    if (
        isinstance(table, bool)
        or not digits.isdigit()
        or len(digits) not in {eight, ten}
    ):
        msg = f"Not a table number: {table!r} (expected e.g. 18100004 or '18-10-0004-01')."
        raise ValueError(msg)
    return int(digits[:eight])


def table_number(product_id: object) -> str:
    """
    Spell a product id as the table number printed on the website.

    Args:
        product_id (object): A table, in any spelling :func:`_product_id`
            reads.

    Returns:
        str: For example ``"18-10-0004-01"`` for ``18100004``.
    """
    text = f"{_product_id(product_id):08d}"
    return f"{text[:2]}-{text[2:4]}-{text[4:]}-01"


def _coordinate(value: object) -> str:
    """
    Spell a coordinate with all ten positions.

    Args:
        value (object): Member ids joined by dots, such as ``"2.2"``; missing
            trailing positions are zeros.

    Returns:
        str: The coordinate, such as ``"2.2.0.0.0.0.0.0.0.0"``.

    Raises:
        ValueError: If it is not a dotted list of at most ten member ids.
    """
    parts = str(value).strip().split(".")
    if not all(p.isdigit() for p in parts) or len(parts) > _COORDINATE_LENGTH:
        msg = f"Not a coordinate: {value!r} (expected member ids joined by dots, e.g. '2.2')."
        raise ValueError(msg)
    parts += ["0"] * (_COORDINATE_LENGTH - len(parts))
    return ".".join(str(int(p)) for p in parts)


def _coordinates(values: object) -> list[str]:
    """
    Read one or several coordinates, dropping repeats but keeping the order.

    Args:
        values (object): A coordinate, a string of several separated by
            commas, semicolons or spaces, or an iterable.

    Returns:
        list[str]: The coordinates with all ten positions.

    Raises:
        ValueError: If no coordinate is given.
    """
    if isinstance(values, float):
        # Fire, or a caller, may pass 2.2 as a number.
        values = repr(values)
    coords = list(dict.fromkeys(_coordinate(v) for v in _split(values)))
    if not coords:
        msg = "No coordinate given."
        raise ValueError(msg)
    return coords


def _periods(value: int) -> int:
    """
    Check a number of latest periods.

    Args:
        value (int): The number of periods.

    Returns:
        int: The same number.

    Raises:
        ValueError: If it is not a positive whole number.
    """
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        msg = f"periods must be a positive whole number, got {value!r}."
        raise ValueError(msg)
    return value


# A full date: an end bound given as a day is inclusive and kept as is.
_FULL_DATE = re.compile(r"^\s*\d{4}-\d{2}-\d{2}")


def _start_date(label: object) -> dt.date:
    """
    Return the first day of a period label.

    Args:
        label (object): ``2024``, ``2024-Q2``, ``2024-06``, ``2024-06-15`` or a
            date.

    Returns:
        dt.date: The first day of the period.
    """
    return period_start(str(label)).date()


def _end_date(label: object) -> dt.date:
    """
    Return the last day of a period label (a full date is kept as is).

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
    Spell a release-time bound as the WDS wants it, ``YYYY-MM-DDTHH:MM``.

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
    Return today's date in Ottawa, where the WDS dates its releases.

    Returns:
        dt.date: Today, Eastern time.
    """
    return dt.datetime.now(tz=ZoneInfo("America/Toronto")).date()


def _chunks(items: Sequence[Any], size: int) -> list[Sequence[Any]]:
    """
    Split a list into consecutive batches.

    Args:
        items (Sequence[Any]): The list.
        size (int): The batch size.

    Returns:
        list[Sequence[Any]]: The batches.
    """
    return [items[i : i + size] for i in range(0, len(items), size)]


# --------------------------------------------------------------------------- #
# Answers
# --------------------------------------------------------------------------- #
def _message(resp: requests.Response) -> str:
    """
    Return the WDS's message from an error answer, or the start of its body.

    Args:
        resp (requests.Response): The answer.

    Returns:
        str: The ``message`` field of a JSON answer, else up to 200 characters
        of text (HTML error pages give their title).
    """
    try:
        payload = resp.json()
    except ValueError:
        text = resp.text or ""
        title = re.search(r"<title>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
        return (title.group(1) if title else text).strip()[:200]
    if isinstance(payload, dict) and "message" in payload:
        return str(payload["message"])
    return str(payload)[:200]


def _check_http(resp: requests.Response, what: str) -> None:
    """
    Raise the right error for an HTTP error answer.

    Args:
        resp (requests.Response): The answer.
        what (str): What was asked, for the message.

    Raises:
        ReleaseWindowError: On HTTP 409.
        StatCanError: On any other status of 400 or more.
    """
    status = resp.status_code
    if status == _HTTP_CONFLICT:
        msg = (
            f"{what}: the WDS answered HTTP 409 ({_message(resp)}). Statistics "
            "Canada releases data every business day at 08:30 Eastern time; "
            "from 00:00 to 08:30 ET some methods are locked while the release "
            "is prepared, and the lists of today's changes are refused until "
            "the release is out (all day on days without one). Try again "
            "after 08:30 ET."
        )
        raise ReleaseWindowError(msg)
    if status >= _HTTP_ERROR:
        msg = f"{what}: HTTP {status}: {_message(resp)}"
        raise StatCanError(msg)


def _json(resp: requests.Response, what: str) -> Any:  # ruff: ignore[any-type] - decoded JSON
    """
    Decode a JSON answer.

    Args:
        resp (requests.Response): The answer.
        what (str): What was asked, for the message.

    Returns:
        Any: The decoded JSON.

    Raises:
        StatCanError: If the answer is not JSON.
    """
    try:
        return resp.json()
    except ValueError as exc:
        msg = f"{what}: the WDS did not answer JSON: {_message(resp)}"
        raise StatCanError(msg) from exc


def _failure(obj: object) -> str:
    """
    Describe one failed item of a list answer.

    Args:
        obj (object): The item's ``object``: a message or a dict.

    Returns:
        str: A short description.
    """
    if not isinstance(obj, dict):
        return str(obj)
    code = obj.get("responseStatusCode")
    what = (
        _RESPONSE_STATUS.get(code, f"status {code}")
        if isinstance(code, int)
        else "failed"
    )
    if obj.get("vectorId"):
        return f"v{obj['vectorId']}: {what}"
    if obj.get("productId"):
        coordinate = f" {obj['coordinate']}" if obj.get("coordinate") else ""
        return f"table {obj['productId']}{coordinate}: {what}"
    return what


def _raise_unavailable(obj: Mapping[str, Any], what: str) -> None:
    """
    Raise :class:`TableUnavailableError` for WDS status 6 or 7.

    Args:
        obj (Mapping[str, Any]): An item's ``object``.
        what (str): What was asked, for the message.

    Raises:
        TableUnavailableError: If the status is 6 or 7.
    """
    code = obj.get("responseStatusCode")
    table = obj.get("productId") or "?"
    if code == _BEING_PUBLISHED:
        msg = (
            f"{what}: table {table} is being published right now (WDS status 6). "
            "Try again in a few minutes."
        )
        raise TableUnavailableError(msg, code)
    if code == _UNAVAILABLE:
        msg = (
            f"{what}: table {table} is not available (WDS status 7). Statistics "
            "Canada: 1-800-263-1136, STATCAN.infostats-infostats.STATCAN@canada.ca."
        )
        raise TableUnavailableError(msg, code)


def _objects(payload: object, what: str) -> list[dict[str, Any]]:
    """
    Unpack a list answer of ``{"status", "object"}`` items.

    Args:
        payload (object): The decoded answer.
        what (str): What was asked, for messages.

    Returns:
        list[dict[str, Any]]: The objects of the successful items.

    Raises:
        StatCanError: If the answer is not a list, or any item failed (the
            message names up to ten of them).
    """
    if not isinstance(payload, list):
        msg = f"{what}: unexpected answer: {str(payload)[:200]}"
        raise StatCanError(msg)
    found: list[dict[str, Any]] = []
    failed: list[str] = []
    for item in payload:
        obj = item.get("object") if isinstance(item, dict) else item
        if isinstance(obj, dict):
            _raise_unavailable(obj, what)
        ok = isinstance(item, dict) and item.get("status") == "SUCCESS"
        if ok and isinstance(obj, dict) and obj.get("responseStatusCode") in {None, 0}:
            found.append(obj)
        else:
            failed.append(_failure(obj))
    if failed:
        shown = "; ".join(failed[:_SHOWN])
        more = f" (and {len(failed) - _SHOWN} more)" if len(failed) > _SHOWN else ""
        msg = f"{what}: {len(failed)} item(s) failed: {shown}{more}"
        raise StatCanError(msg)
    return found


def _envelope(payload: object, what: str) -> Any:  # ruff: ignore[any-type] - the object is a list, dict or str
    """
    Unpack a single ``{"status", "object"}`` answer.

    Args:
        payload (object): The decoded answer.
        what (str): What was asked, for messages.

    Returns:
        Any: Its ``object``.

    Raises:
        StatCanError: If the status is not ``SUCCESS``.
    """
    if isinstance(payload, dict) and payload.get("status") == "SUCCESS":
        return payload.get("object")
    detail = payload.get("object", payload) if isinstance(payload, dict) else payload
    msg = f"{what}: {str(detail)[:200]}"
    raise StatCanError(msg)


# --------------------------------------------------------------------------- #
# Frames
# --------------------------------------------------------------------------- #
def _points(objects: Iterable[Mapping[str, Any]]) -> pd.DataFrame:
    """
    Flatten series objects with ``vectorDataPoint`` lists into raw rows.

    Args:
        objects (Iterable[Mapping[str, Any]]): Objects of a data answer.

    Returns:
        pd.DataFrame: One row per data point with the raw codes.
    """
    rows = [
        {
            "vector_id": int(obj["vectorId"]),
            "table": f"{int(obj['productId']):08d}",
            "coordinate": obj.get("coordinate"),
            "ref_per": point.get("refPer"),
            "value": point.get("value"),
            "decimals": point.get("decimals"),
            "scalar_factor_code": point.get("scalarFactorCode"),
            "symbol_code": point.get("symbolCode"),
            "status_code": point.get("statusCode"),
            "security_level_code": point.get("securityLevelCode"),
            "release_time": point.get("releaseTime"),
            "frequency_code": point.get("frequencyCode"),
        }
        for obj in objects
        for point in obj.get("vectorDataPoint") or []
    ]
    return pd.DataFrame(rows, columns=list(rows[0]) if rows else ["vector_id"])


def _empty_data() -> pd.DataFrame:
    """
    Return an empty data frame with the default columns and dtypes.

    Returns:
        pd.DataFrame: No rows.
    """
    frame = pd.DataFrame({c: pd.Series(dtype="string") for c in _DATA_COLUMNS})
    frame["date"] = pd.Series(dtype="datetime64[ns]")
    frame["release_time"] = pd.Series(dtype="datetime64[ns]")
    frame["value"] = pd.Series(dtype="float64")
    for col in ("scalar_factor_code", "decimals"):
        frame[col] = pd.Series(dtype="Int64")
    frame["suppressed"] = pd.Series(dtype="boolean")
    return frame


def _code_map(
    rows: Iterable[Mapping[str, Any]], code: str, text: str
) -> dict[str, str | None]:
    """
    Build a code -> text lookup from a code set.

    Args:
        rows (Iterable[Mapping[str, Any]]): The code set's rows.
        code (str): The code field.
        text (str): The text field.

    Returns:
        dict[str, str | None]: Text by code, codes as strings.
    """
    return {str(row[code]): row.get(text) for row in rows}


def _mapped(codes: pd.Series, lookup: Mapping[str, str | None]) -> pd.Series:
    """
    Map integer codes to text through a lookup; unknown codes stay missing.

    Args:
        codes (pd.Series): The codes.
        lookup (Mapping[str, str | None]): Text by code.

    Returns:
        pd.Series: The text, as ``string``.
    """
    text = codes.map(lambda c: None if pd.isna(c) else lookup.get(str(int(c))))
    return text.astype("string")


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class StatCan:  # ruff: ignore[too-many-public-methods] - one method per WDS method, plus exports
    """
    Client for the Statistics Canada Web Data Service.

    Construct once and reuse. Requests share one HTTP session and wait on one
    throttle held to :data:`WDS_LIMIT` (25 requests a second), shared by every
    client in the process. Every call goes to the WDS; the code sets, the
    table list, table metadata and series information are memoized in memory
    for the life of the client.

    Args:
        timeout (float): Seconds to wait for an answer.
        requests_per_second (float | None): Request rate, at most 25 a second;
            ``None`` or ``0`` for that rate. A faster one raises
            :class:`~wrapkit.http.RateLimitError`.
        max_retries (int): Retries for 429/5xx answers and dropped connections.
            HTTP 409 (release window) is never retried.
        batch_size (int): Vectors or coordinates per request, at most
            :data:`VECTORS_PER_REQUEST`.
        session (requests.Session | None): Optional pre-built HTTP session,
            used as passed.
    """

    def __init__(
        self,
        timeout: float = 60.0,
        requests_per_second: float | None = None,
        max_retries: int = 4,
        batch_size: int = VECTORS_PER_REQUEST,
        session: requests.Session | None = None,
    ) -> None:
        """
        Set up the client; no request is sent.

        Args:
            timeout (float): Seconds to wait for an answer.
            requests_per_second (float | None): Request rate, at most the
                limit's; ``None`` for the limit's rate.
            max_retries (int): Retries for 429/5xx answers and dropped
                connections.
            batch_size (int): Vectors or coordinates per request.
            session (requests.Session | None): Optional pre-built HTTP session.

        Raises:
            ValueError: If ``batch_size`` is not between 1 and
                :data:`VECTORS_PER_REQUEST`.
        """
        if not 1 <= batch_size <= VECTORS_PER_REQUEST:
            msg = f"batch_size must be between 1 and {VECTORS_PER_REQUEST}, got {batch_size!r}."
            raise ValueError(msg)
        self.timeout = timeout
        self.batch_size = batch_size
        self._policy = RetryPolicy(max_retries=max_retries)
        if session is None:
            session = requests.Session()
            session.headers["User-Agent"] = _USER_AGENT
        self.session = session
        self._throttle = Throttle(requests_per_second, _log, limit=WDS_LIMIT, key=_HOST)
        # In-memory memos (never on disk).
        self._codes: dict[str, list[dict[str, Any]]] | None = None
        self._cubes: list[dict[str, Any]] | None = None
        self._meta: dict[int, dict[str, Any]] = {}
        self._series: dict[int, dict[str, Any]] = {}

    def __repr__(self) -> str:
        """
        Describe the client.

        Returns:
            str: ``StatCan(timeout=..., batch_size=...)``.
        """
        return f"StatCan(timeout={self.timeout!r}, batch_size={self.batch_size!r})"

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    def _get(
        self, method: str, what: str, params: Mapping[str, str] | None = None
    ) -> Any:  # ruff: ignore[any-type] - decoded JSON
        """
        GET one WDS method, retrying transient failures.

        Args:
            method (str): The method and any path arguments, such as
                ``getCodeSets`` or ``getChangedCubeList/2026-11-16``.
            what (str): What is asked, for log lines and messages.
            params (Mapping[str, str] | None): Query parameters.

        Returns:
            Any: The decoded JSON answer.
        """
        resp = get_with_retries(
            self.session,
            BASE_URL + method,
            policy=self._policy,
            throttle=self._throttle,
            logger=_log,
            label=what,
            params=dict(params or {}),
            timeout=self.timeout,
        )
        _check_http(resp, what)
        return _json(resp, what)

    def _post(self, method: str, body: object, what: str) -> Any:  # ruff: ignore[any-type] - decoded JSON
        """
        POST a JSON body to one WDS method, retrying transient failures.

        Every attempt waits on the throttle. 429 and 5xx answers and dropped
        connections are retried with backoff; a numeric ``Retry-After`` is
        waited out in full up to the policy's ``max_retry_after``.

        Args:
            method (str): The method, such as ``getCubeMetadata``.
            body (object): The JSON body.
            what (str): What is asked, for log lines and messages.

        Returns:
            Any: The decoded JSON answer.

        Raises:
            requests.RequestException: The last transport error, once retries
                are used up, or at once when retrying cannot help.
        """
        policy = self._policy
        attempt = 1
        while True:
            self._throttle.wait()
            try:
                resp = self.session.post(
                    BASE_URL + method, json=body, timeout=self.timeout
                )
            except requests.RequestException as exc:
                retryable = isinstance(exc, RETRY_ERRORS) and not isinstance(
                    exc, requests.exceptions.SSLError
                )
                if attempt > policy.max_retries or not retryable:
                    raise
                reason = type(exc).__name__
                wait = policy.wait(attempt)
            else:
                header = resp.headers.get("Retry-After")
                if (
                    resp.status_code not in policy.statuses
                    or attempt > policy.max_retries
                    or policy.gives_up(resp.status_code, header)
                ):
                    _log.debug("HTTP %s for %s", resp.status_code, what)
                    _check_http(resp, what)
                    return _json(resp, what)
                reason = f"HTTP {resp.status_code}"
                wait = policy.wait(attempt, resp.status_code, header)
            attempt += 1
            _log.warning(
                "Retrying POST %s in %.1fs (attempt %d/%d): %s",
                what,
                wait,
                attempt,
                policy.max_retries + 1,
                reason,
            )
            time.sleep(wait)

    # ------------------------------------------------------------------ #
    # Code sets and tables
    # ------------------------------------------------------------------ #
    def _code_sets(self) -> dict[str, list[dict[str, Any]]]:
        """
        Return the raw code sets, fetched once per client.

        Returns:
            dict[str, list[dict[str, Any]]]: Rows by code set name.
        """
        if self._codes is None:
            self._codes = _envelope(self._get("getCodeSets", "code sets"), "code sets")
        return self._codes

    def code_sets(self) -> dict[str, pd.DataFrame]:
        """
        Return every WDS code set as a DataFrame.

        The code sets name the codes used in answers: ``scalar`` (scalar
        factors), ``frequency``, ``symbol``, ``status``, ``uom`` (units of
        measure), ``survey``, ``subject``, ``classificationType``,
        ``securityLevel``, ``terminated`` and ``wdsResponseStatus``.

        Returns:
            dict[str, pd.DataFrame]: One frame per code set, columns as the WDS
            names them.
        """
        return {name: pd.DataFrame(rows) for name, rows in self._code_sets().items()}

    def code_set(self, name: str) -> pd.DataFrame:
        """
        Return one code set as a DataFrame.

        Args:
            name (str): The code set, such as ``"uom"`` or ``"status"``.

        Returns:
            pd.DataFrame: Its rows.

        Raises:
            ValueError: If there is no such code set.
        """
        codes = self._code_sets()
        if name not in codes:
            msg = f"No code set {name!r}; choose from {', '.join(sorted(codes))}."
            raise ValueError(msg)
        return pd.DataFrame(codes[name])

    def _lookups(self) -> dict[str, dict[str, str | None]]:
        """
        Return the code -> text lookups used to label data points.

        Returns:
            dict[str, dict[str, str | None]]: ``scalar``, ``frequency``,
            ``symbol``, ``status`` and ``uom`` lookups (English).
        """
        codes = self._code_sets()
        return {
            "scalar": _code_map(
                codes.get("scalar", []), "scalarFactorCode", "scalarFactorDescEn"
            ),
            "frequency": _code_map(
                codes.get("frequency", []), "frequencyCode", "frequencyDescEn"
            ),
            "symbol": _code_map(
                codes.get("symbol", []), "symbolCode", "symbolRepresentationEn"
            ),
            "status": _code_map(
                codes.get("status", []), "statusCode", "statusRepresentationEn"
            ),
            "uom": _code_map(codes.get("uom", []), "memberUomCode", "memberUomEn"),
        }

    def tables(self, search: str | None = None) -> pd.DataFrame:
        """
        List the tables, optionally those whose title holds every search word.

        The full list (about 8,000 tables, ``getAllCubesListLite``) is fetched
        once per client.

        Args:
            search (str | None): Words that must all appear in the English
                title (case-insensitive), or a table number.

        Returns:
            pd.DataFrame: ``table`` (product id), ``table_number``,
            ``cansim_id``, ``title``, ``frequency``, ``start``, ``end``,
            ``release_time``, ``archived`` (bool), ``subjects`` and ``surveys``
            (codes joined by ``;``).
        """
        if self._cubes is None:
            self._cubes = list(self._get("getAllCubesListLite", "table list"))
        frequency = self._lookups()["frequency"]
        rows = [
            {
                "table": f"{int(cube['productId']):08d}",
                "table_number": table_number(cube["productId"]),
                "cansim_id": cube.get("cansimId"),
                "title": cube.get("cubeTitleEn"),
                "frequency": frequency.get(str(cube.get("frequencyCode"))),
                "start": cube.get("cubeStartDate"),
                "end": cube.get("cubeEndDate"),
                "release_time": cube.get("releaseTime"),
                # "1" is archived, "2" current (code set "archived" in the guide).
                "archived": str(cube.get("archived")) == "1",
                "subjects": ";".join(cube.get("subjectCode") or []),
                "surveys": ";".join(cube.get("surveyCode") or []),
            }
            for cube in self._cubes
        ]
        frame = pd.DataFrame(rows)
        if frame.empty:
            return frame
        for col in ("start", "end", "release_time"):
            stamps = pd.to_datetime(frame[col], utc=True, errors="coerce")
            frame[col] = stamps.dt.tz_convert(None).astype("datetime64[ns]")
        if search:
            words = search.lower().split()
            digits = re.sub(r"[\s-]", "", search)
            title = frame["title"].fillna("").str.lower()
            hit = pd.Series(data=True, index=frame.index)
            for word in words:
                hit &= title.str.contains(word, regex=False)
            if digits.isdigit():
                hit |= frame["table"].eq(digits[:8])
            frame = frame[hit]
        return frame.reset_index(drop=True)

    def metadata(self, table: object) -> dict[str, Any]:
        """
        Return a table's raw metadata (``getCubeMetadata``).

        Args:
            table (object): The table: ``18100004`` or ``"18-10-0004-01"``.

        Returns:
            dict[str, Any]: The metadata object: titles, dates, frequency,
            dimensions and their members, footnotes, corrections.
        """
        pid = _product_id(table)
        if pid not in self._meta:
            what = f"metadata of table {pid}"
            found = _objects(
                self._post("getCubeMetadata", [{"productId": pid}], what), what
            )
            self._meta[pid] = found[0]
        return self._meta[pid]

    def dimensions(self, table: object) -> pd.DataFrame:
        """
        Return a table's dimensions and their members, one row per member.

        A member's position in a coordinate is its ``dimension_position``, and
        its id goes in that position: member 2 of dimension 1 and member 2 of
        dimension 2 make coordinate ``2.2``.

        Args:
            table (object): The table: ``18100004`` or ``"18-10-0004-01"``.

        Returns:
            pd.DataFrame: ``dimension_position``, ``dimension``, ``member_id``,
            ``parent_member_id``, ``member``, ``classification_code``,
            ``terminated`` (bool) and ``unit``.
        """
        meta = self.metadata(table)
        uom = self._lookups()["uom"]
        rows = [
            {
                "dimension_position": dim.get("dimensionPositionId"),
                "dimension": dim.get("dimensionNameEn"),
                "member_id": member.get("memberId"),
                "parent_member_id": member.get("parentMemberId"),
                "member": member.get("memberNameEn"),
                "classification_code": member.get("classificationCode"),
                "terminated": bool(member.get("terminated")),
                "unit": uom.get(str(member.get("memberUomCode"))),
            }
            for dim in meta.get("dimension") or []
            for member in dim.get("member") or []
        ]
        frame = pd.DataFrame(rows)
        for col in ("dimension_position", "member_id", "parent_member_id"):
            if col in frame:
                frame[col] = frame[col].astype("Int64")
        return frame

    # ------------------------------------------------------------------ #
    # Series information
    # ------------------------------------------------------------------ #
    def _info_objects(self, ids: Sequence[int]) -> list[dict[str, Any]]:
        """
        Return the series information of vectors, fetching unknown ones.

        Args:
            ids (Sequence[int]): Vector numbers.

        Returns:
            list[dict[str, Any]]: The series objects, in the order asked.
        """
        missing = [v for v in ids if v not in self._series]
        for batch in _chunks(missing, self.batch_size):
            what = f"series information of {len(batch)} vector(s)"
            body = [{"vectorId": v} for v in batch]
            for obj in _objects(
                self._post("getSeriesInfoFromVector", body, what), what
            ):
                self._series[int(obj["vectorId"])] = obj
        return [self._series[v] for v in ids if v in self._series]

    def _info_frame(self, objects: Iterable[Mapping[str, Any]]) -> pd.DataFrame:
        """
        Build the series-information frame.

        Args:
            objects (Iterable[Mapping[str, Any]]): Series objects.

        Returns:
            pd.DataFrame: See :meth:`series_info`.
        """
        look = self._lookups()
        rows = [
            {
                "vector": f"v{int(obj['vectorId'])}",
                "table": f"{int(obj['productId']):08d}",
                "coordinate": obj.get("coordinate"),
                "title": obj.get("SeriesTitleEn"),
                "frequency": look["frequency"].get(str(obj.get("frequencyCode"))),
                "unit": look["uom"].get(str(obj.get("memberUomCode"))),
                "scalar_factor": look["scalar"].get(str(obj.get("scalarFactorCode"))),
                "scalar_factor_code": obj.get("scalarFactorCode"),
                "decimals": obj.get("decimals"),
                "terminated": bool(obj.get("terminated")),
            }
            for obj in objects
        ]
        frame = pd.DataFrame(rows)
        for col in ("scalar_factor_code", "decimals"):
            if col in frame:
                frame[col] = frame[col].astype("Int64")
        return frame

    def series_info(self, vectors: object) -> pd.DataFrame:
        """
        Return information on series named by vector (``getSeriesInfoFromVector``).

        Args:
            vectors (object): One or several vectors: ``"v41690973"``,
                ``41690973``, ``"v41690973, v2062811"`` or a list.

        Returns:
            pd.DataFrame: ``vector``, ``table``, ``coordinate``, ``title``
            (member names joined by ``;``), ``frequency``, ``unit``,
            ``scalar_factor``, ``scalar_factor_code``, ``decimals`` and
            ``terminated``.
        """
        return self._info_frame(self._info_objects(_vector_ids(vectors)))

    def series_info_by_coordinate(
        self, table: object, coordinates: object
    ) -> pd.DataFrame:
        """
        Return information on series named by table and coordinate.

        Uses ``getSeriesInfoFromCubePidCoord``. A short coordinate (``"2.2"``)
        is padded with zeros to ten positions.

        Args:
            table (object): The table: ``18100004`` or ``"18-10-0004-01"``.
            coordinates (object): One or several coordinates; several in one
                string are separated by commas, semicolons or spaces.

        Returns:
            pd.DataFrame: As :meth:`series_info`.
        """
        pid = _product_id(table)
        found: list[dict[str, Any]] = []
        for batch in _chunks(_coordinates(coordinates), self.batch_size):
            what = f"series information of {len(batch)} coordinate(s) of table {pid}"
            body = [{"productId": pid, "coordinate": c} for c in batch]
            objects = _objects(
                self._post("getSeriesInfoFromCubePidCoord", body, what), what
            )
            for obj in objects:
                self._series[int(obj["vectorId"])] = obj
            found.extend(objects)
        return self._info_frame(found)

    # ------------------------------------------------------------------ #
    # Data points
    # ------------------------------------------------------------------ #
    def _finish(
        self,
        objects: list[dict[str, Any]],
        *,
        labels: bool,
        scale: bool,
        tidy: bool,
        as_polars: bool,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Turn the objects of a data answer into the returned frame.

        Args:
            objects (list[dict[str, Any]]): Series objects with data points.
            labels (bool): Add ``title`` and ``unit`` from the series
                information (one request per batch of new vectors).
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Return the shared tidy shape.
            as_polars (bool): Return a polars DataFrame.

        Returns:
            pd.DataFrame | pl.DataFrame: See :meth:`latest`.
        """
        raw = _points(objects)
        if raw.empty:
            frame = _empty_data()
        else:
            look = self._lookups()
            info: dict[int, Mapping[str, Any]] = {}
            if labels:
                ids = list(dict.fromkeys(raw["vector_id"].tolist()))
                info = {int(o["vectorId"]): o for o in self._info_objects(ids)}
            frame = self._data_frame(raw, look, info, scale=scale)
        if tidy:
            frame = _tidy(frame)
        return _to_polars(frame, _DIST) if as_polars else frame

    @staticmethod
    def _data_frame(
        raw: pd.DataFrame,
        look: Mapping[str, Mapping[str, str | None]],
        info: Mapping[int, Mapping[str, Any]],
        *,
        scale: bool,
    ) -> pd.DataFrame:
        """
        Label and type the raw data rows.

        Args:
            raw (pd.DataFrame): Rows from :func:`_points`.
            look (Mapping[str, Mapping[str, str | None]]): Code lookups.
            info (Mapping[int, Mapping[str, Any]]): Series information by
                vector number (empty without labels).
            scale (bool): Multiply values by their scalar factor.

        Returns:
            pd.DataFrame: The default data shape, sorted by vector and date.
        """
        ids = raw["vector_id"]
        value = pd.to_numeric(raw["value"], errors="coerce").astype("float64")
        factor = pd.to_numeric(raw["scalar_factor_code"], errors="coerce").astype(
            "Int64"
        )
        unit = _mapped(
            ids.map(lambda v: info.get(v, {}).get("memberUomCode")), look["uom"]
        )
        if scale:
            value *= 10.0 ** factor.fillna(0).astype("float64")
            # Some units name the factor ("Persons in thousands"): drop it.
            unit = _drop_factor(unit, _mapped(factor, look["scalar"]))
            factor = factor.where(factor.isna(), 0)
        frame = pd.DataFrame(
            {
                "date": pd.to_datetime(raw["ref_per"], errors="coerce"),
                "vector": ("v" + ids.astype(str)).astype("string"),
                "table": raw["table"].astype("string"),
                "coordinate": raw["coordinate"].astype("string"),
                "title": ids.map(lambda v: info.get(v, {}).get("SeriesTitleEn")).astype(
                    "string"
                ),
                "frequency": _mapped(raw["frequency_code"], look["frequency"]),
                "value": value,
                "unit": unit,
                "scalar_factor": _mapped(factor, look["scalar"]),
                "scalar_factor_code": factor,
                "decimals": pd.to_numeric(raw["decimals"], errors="coerce").astype(
                    "Int64"
                ),
                "symbol": _mapped(raw["symbol_code"], look["symbol"]),
                "status": _mapped(raw["status_code"], look["status"]),
                "suppressed": pd.to_numeric(raw["security_level_code"], errors="coerce")
                .fillna(0)
                .gt(0)
                .astype("boolean"),
                "release_time": pd.to_datetime(raw["release_time"], errors="coerce"),
            }
        )
        frame["date"] = frame["date"].astype("datetime64[ns]")
        frame["release_time"] = frame["release_time"].astype("datetime64[ns]")
        order = frame.assign(_id=ids).sort_values(["_id", "date"], kind="stable").index
        return frame.loc[order].reset_index(drop=True)

    @overload
    def latest(
        self,
        vectors: object,
        periods: int = ...,
        *,
        labels: bool = ...,
        scale: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def latest(
        self,
        vectors: object,
        periods: int = ...,
        *,
        labels: bool = ...,
        scale: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def latest(
        self,
        vectors: object,
        periods: int = 1,
        *,
        labels: bool = True,
        scale: bool = False,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch the latest ``periods`` data points of vectors.

        Uses ``getDataFromVectorsAndLatestNPeriods``, in batches of
        ``batch_size`` vectors.

        Args:
            vectors (object): One or several vectors: ``"v41690973"``,
                ``41690973``, ``"v41690973, v2062811"`` or a list.
            periods (int): Latest reference periods per vector.
            labels (bool): Add the series ``title`` (member names joined by
                ``;``) and ``unit`` from the series information, one extra
                request per batch of vectors not seen before by this client.
            scale (bool): Multiply each value by its scalar factor (a value in
                thousands times 1,000) and report the factor as units.
            tidy (bool): Return the shared tidy shape (``date``, ``vector``,
                ``table``, ``coordinate``, ``title``, ``value``, ``unit``);
                without ``scale`` the unit names the scalar factor, as in
                ``Persons (thousands)``.
            as_polars (bool): Return a polars DataFrame (needs the ``polars``
                extra).

        Returns:
            pd.DataFrame | pl.DataFrame: One row per vector and reference
            period: ``date`` (start of the reference period), ``vector``,
            ``table`` (product id), ``coordinate``, ``title``, ``frequency``,
            ``value`` (as published unless ``scale``), ``unit``,
            ``scalar_factor``, ``scalar_factor_code``, ``decimals``,
            ``symbol`` (``p`` preliminary, ``r`` revised, else missing),
            ``status`` (``..``, ``E``, ``F``, ... else missing),
            ``suppressed`` and ``release_time`` (Eastern time).
        """
        n = _periods(periods)
        found: list[dict[str, Any]] = []
        for batch in _chunks(_vector_ids(vectors), self.batch_size):
            what = f"latest {n} period(s) of {len(batch)} vector(s)"
            body = [{"vectorId": v, "latestN": n} for v in batch]
            found += _objects(
                self._post("getDataFromVectorsAndLatestNPeriods", body, what), what
            )
        return self._finish(
            found, labels=labels, scale=scale, tidy=tidy, as_polars=as_polars
        )

    @overload
    def latest_by_coordinate(
        self,
        table: object,
        coordinates: object,
        periods: int = ...,
        *,
        labels: bool = ...,
        scale: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def latest_by_coordinate(
        self,
        table: object,
        coordinates: object,
        periods: int = ...,
        *,
        labels: bool = ...,
        scale: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def latest_by_coordinate(
        self,
        table: object,
        coordinates: object,
        periods: int = 1,
        *,
        labels: bool = True,
        scale: bool = False,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch the latest ``periods`` data points of series named by coordinate.

        Uses ``getDataFromCubePidCoordAndLatestNPeriods``. A short coordinate
        (``"2.2"``) is padded with zeros to ten positions.

        Args:
            table (object): The table: ``18100004`` or ``"18-10-0004-01"``.
            coordinates (object): One or several coordinates; several in one
                string are separated by commas, semicolons or spaces.
            periods (int): Latest reference periods per series.
            labels (bool): Add ``title`` and ``unit`` (see :meth:`latest`).
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Return the shared tidy shape.
            as_polars (bool): Return a polars DataFrame.

        Returns:
            pd.DataFrame | pl.DataFrame: As :meth:`latest`.
        """
        pid, n = _product_id(table), _periods(periods)
        found: list[dict[str, Any]] = []
        for batch in _chunks(_coordinates(coordinates), self.batch_size):
            what = f"latest {n} period(s) of {len(batch)} coordinate(s) of table {pid}"
            body = [{"productId": pid, "coordinate": c, "latestN": n} for c in batch]
            found += _objects(
                self._post("getDataFromCubePidCoordAndLatestNPeriods", body, what), what
            )
        return self._finish(
            found, labels=labels, scale=scale, tidy=tidy, as_polars=as_polars
        )

    @overload
    def get_data(
        self,
        vectors: object,
        start: object,
        end: object = ...,
        *,
        labels: bool = ...,
        scale: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def get_data(
        self,
        vectors: object,
        start: object,
        end: object = ...,
        *,
        labels: bool = ...,
        scale: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def get_data(
        self,
        vectors: object,
        start: object,
        end: object = None,
        *,
        labels: bool = True,
        scale: bool = False,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch the data points of vectors over a range of reference periods.

        Uses ``getDataFromVectorByReferencePeriodRange`` (GET), in batches of
        ``batch_size`` vectors. A period bound covers its whole period:
        ``start="2020"`` starts on 2020-01-01 and ``end="2024-06"`` ends on
        2024-06-30.

        Args:
            vectors (object): One or several vectors (see :meth:`latest`).
            start (object): First reference period: ``2020``, ``2020-Q1``,
                ``2020-01``, ``2020-01-15`` or a date.
            end (object): Last reference period, same spellings; ``None`` for
                today.
            labels (bool): Add ``title`` and ``unit`` (see :meth:`latest`).
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Return the shared tidy shape.
            as_polars (bool): Return a polars DataFrame.

        Returns:
            pd.DataFrame | pl.DataFrame: As :meth:`latest`.

        Raises:
            ValueError: If ``end`` is before ``start``.
        """
        first = _start_date(start)
        last = _today() if end is None else _end_date(end)
        if last < first:
            msg = f"end ({last}) is before start ({first})."
            raise ValueError(msg)
        found: list[dict[str, Any]] = []
        for batch in _chunks(_vector_ids(vectors), self.batch_size):
            what = f"{len(batch)} vector(s) from {first} to {last}"
            params = {
                "vectorIds": ",".join(str(v) for v in batch),
                "startRefPeriod": first.isoformat(),
                "endReferencePeriod": last.isoformat(),
            }
            found += _objects(
                self._get("getDataFromVectorByReferencePeriodRange", what, params), what
            )
        return self._finish(
            found, labels=labels, scale=scale, tidy=tidy, as_polars=as_polars
        )

    @overload
    def released(
        self,
        vectors: object,
        start: object,
        end: object = ...,
        *,
        labels: bool = ...,
        scale: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def released(
        self,
        vectors: object,
        start: object,
        end: object = ...,
        *,
        labels: bool = ...,
        scale: bool = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def released(
        self,
        vectors: object,
        start: object,
        end: object = None,
        *,
        labels: bool = True,
        scale: bool = False,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch the data points of vectors released within a time range.

        Uses ``getBulkVectorDataByRange``, in batches of ``batch_size``
        vectors: every data point whose release time falls in the range,
        whatever its reference period (new periods and revisions alike).
        Release times are Eastern time; a day without a time covers the whole
        day.

        Args:
            vectors (object): One or several vectors (see :meth:`latest`).
            start (object): Start of the release range: ``2026-11-01``,
                ``2026-11-16T08:30`` or a period such as ``2026-11``.
            end (object): End of the range, same spellings; ``None`` for the
                end of today.
            labels (bool): Add ``title`` and ``unit`` (see :meth:`latest`).
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Return the shared tidy shape.
            as_polars (bool): Return a polars DataFrame.

        Returns:
            pd.DataFrame | pl.DataFrame: As :meth:`latest`.

        Raises:
            ValueError: If ``end`` is before ``start``.
        """
        first = _release_bound(start, end=False)
        last = _release_bound(_today().isoformat() if end is None else end, end=True)
        if last < first:
            msg = f"end ({last}) is before start ({first})."
            raise ValueError(msg)
        found: list[dict[str, Any]] = []
        for batch in _chunks(_vector_ids(vectors), self.batch_size):
            what = f"{len(batch)} vector(s) released from {first} to {last}"
            body = {
                "vectorIds": [str(v) for v in batch],
                "startDataPointReleaseDate": first,
                "endDataPointReleaseDate": last,
            }
            found += _objects(self._post("getBulkVectorDataByRange", body, what), what)
        return self._finish(
            found, labels=labels, scale=scale, tidy=tidy, as_polars=as_polars
        )

    # ------------------------------------------------------------------ #
    # Changes
    # ------------------------------------------------------------------ #
    def changed_series(self) -> pd.DataFrame:
        """
        List the series updated in today's release (``getChangedSeriesList``).

        Before the 08:30 (Eastern) release, and all day on days without a
        release, the WDS refuses with HTTP 409 and
        :class:`ReleaseWindowError` is raised.

        Returns:
            pd.DataFrame: ``vector``, ``table``, ``coordinate`` and
            ``release_time``; empty when the WDS finds none.

        Raises:
            StatCanError: On an error answer other than "not found"
                (:class:`ReleaseWindowError` for HTTP 409).
        """
        what = "series changed today"
        try:
            objects = _objects(self._get("getChangedSeriesList", what), what)
        except StatCanError as exc:
            if f"HTTP {_HTTP_NOT_FOUND}" not in str(exc):
                raise
            objects = []
        frame = pd.DataFrame(
            {
                "vector": [f"v{int(o['vectorId'])}" for o in objects],
                "table": [f"{int(o['productId']):08d}" for o in objects],
                "coordinate": [o.get("coordinate") for o in objects],
                "release_time": [o.get("releaseTime") for o in objects],
            }
        )
        frame["release_time"] = pd.to_datetime(frame["release_time"]).astype(
            "datetime64[ns]"
        )
        return frame.astype(
            {"vector": "string", "table": "string", "coordinate": "string"}
        )

    def changed_tables(self, date: object = None) -> pd.DataFrame:
        """
        List the tables updated on a day (``getChangedCubeList``).

        Args:
            date (object): The day (``2026-11-16`` or a date); ``None`` for
                today. Today's list is refused with HTTP 409
                (:class:`ReleaseWindowError`) before the 08:30 (Eastern)
                release.

        Returns:
            pd.DataFrame: ``table`` and ``release_time``; empty when no table
            changed.

        Raises:
            StatCanError: On an error answer other than "not found"
                (:class:`ReleaseWindowError` for HTTP 409).
        """
        day = _today() if date is None else _start_date(date)
        what = f"tables changed on {day}"
        try:
            objects = _envelope(
                self._get(f"getChangedCubeList/{day.isoformat()}", what), what
            )
        except StatCanError as exc:
            if f"HTTP {_HTTP_NOT_FOUND}" not in str(exc):
                raise
            objects = []
        frame = pd.DataFrame(
            {
                "table": [f"{int(o['productId']):08d}" for o in objects or []],
                "release_time": [o.get("releaseTime") for o in objects or []],
            }
        )
        frame["release_time"] = pd.to_datetime(frame["release_time"]).astype(
            "datetime64[ns]"
        )
        return frame.astype({"table": "string"})

    # ------------------------------------------------------------------ #
    # Full tables
    # ------------------------------------------------------------------ #
    def table_csv_url(self, table: object, language: str = "en") -> str:
        """
        Return the URL of a table's full CSV download (``getFullTableDownloadCSV``).

        Args:
            table (object): The table: ``18100004`` or ``"18-10-0004-01"``.
            language (str): ``"en"`` or ``"fr"``.

        Returns:
            str: The URL of a zip holding the table's CSV and its metadata CSV.

        Raises:
            ValueError: If ``language`` is not ``"en"`` or ``"fr"``.
            StatCanError: If the answer holds no URL.
        """
        if language not in {"en", "fr"}:
            msg = f"language must be 'en' or 'fr', got {language!r}."
            raise ValueError(msg)
        pid = _product_id(table)
        what = f"full-table CSV of table {pid}"
        url = _envelope(
            self._get(f"getFullTableDownloadCSV/{pid}/{language}", what), what
        )
        if not isinstance(url, str) or not url.startswith("https://"):
            msg = f"{what}: unexpected answer {url!r}"
            raise StatCanError(msg)
        return url

    @overload
    def download_table(
        self, table: object, path: None = ..., language: str = ...
    ) -> bytes: ...

    @overload
    def download_table(
        self, table: object, path: str | Path, language: str = ...
    ) -> Path: ...

    def download_table(
        self, table: object, path: str | Path | None = None, language: str = "en"
    ) -> bytes | Path:
        """
        Download a table's full CSV zip, to memory or to a file.

        Nothing is kept anywhere else: without ``path`` the zip's bytes are
        returned, with ``path`` they are written there. Read the table with
        ``pandas.read_csv(io.BytesIO(data), compression="zip")`` only after
        opening the zip, which holds two files (``<pid>.csv`` and
        ``<pid>_MetaData.csv``); see the README.

        Args:
            table (object): The table: ``18100004`` or ``"18-10-0004-01"``.
            path (str | Path | None): Where to write the zip; ``None`` to
                return its bytes.
            language (str): ``"en"`` or ``"fr"``.

        Returns:
            bytes | Path: The zip's bytes, or the path written.

        Raises:
            StatCanError: If the download fails.
        """
        url = self.table_csv_url(table, language)
        what = f"download of table {_product_id(table)}"
        resp = get_with_retries(
            self.session,
            url,
            policy=self._policy,
            throttle=self._throttle,
            logger=_log,
            label=what,
            timeout=self.timeout,
            stream=path is not None,
        )
        if resp.status_code >= _HTTP_ERROR:
            msg = f"{what}: HTTP {resp.status_code}"
            raise StatCanError(msg)
        if path is None:
            return resp.content
        out = Path(path)
        with out.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=1 << 20):
                fh.write(chunk)
        _log.info("Wrote %s", out)
        return out

    # ------------------------------------------------------------------ #
    # Export and incremental updates
    # ------------------------------------------------------------------ #
    def _write(
        self,
        path: str | Path,
        fmt: Literal["csv", "excel", "parquet", "json"],
        vectors: object,
        **kwargs: Any,
    ) -> Path:
        """
        Fetch with :meth:`get_data` and write the frame.

        Args:
            path (str | Path): Destination.
            fmt (Literal["csv", "excel", "parquet", "json"]): The format.
            vectors (object): The vectors.
            **kwargs (Any): Forwarded to :meth:`get_data` (``start``, ``end``,
                ``labels``, ``scale``, ``tidy``).

        Returns:
            Path: The path written.
        """
        kwargs.pop("as_polars", None)
        frame = self.get_data(vectors, **kwargs)
        out = write_frame(frame, path, fmt)
        _log.info("Wrote %d rows to %s", len(frame), out)
        return out

    def to_csv(self, path: str | Path, vectors: object, **kwargs: Any) -> Path:
        """
        Fetch data (:meth:`get_data`) and write it to a CSV file.

        Args:
            path (str | Path): Destination.
            vectors (object): The vectors.
            **kwargs (Any): ``start``, ``end`` and the options of
                :meth:`get_data`.

        Returns:
            Path: The path written.
        """
        return self._write(path, "csv", vectors, **kwargs)

    def to_excel(self, path: str | Path, vectors: object, **kwargs: Any) -> Path:
        """
        Fetch data (:meth:`get_data`) and write it to an Excel file.

        Args:
            path (str | Path): Destination.
            vectors (object): The vectors.
            **kwargs (Any): ``start``, ``end`` and the options of
                :meth:`get_data`.

        Returns:
            Path: The path written.
        """
        return self._write(path, "excel", vectors, **kwargs)

    def to_parquet(self, path: str | Path, vectors: object, **kwargs: Any) -> Path:
        """
        Fetch data (:meth:`get_data`) and write it to a Parquet file.

        Args:
            path (str | Path): Destination.
            vectors (object): The vectors.
            **kwargs (Any): ``start``, ``end`` and the options of
                :meth:`get_data`.

        Returns:
            Path: The path written.
        """
        return self._write(path, "parquet", vectors, **kwargs)

    def to_json(self, path: str | Path, vectors: object, **kwargs: Any) -> Path:
        """
        Fetch data (:meth:`get_data`) and write it to a JSON file of records.

        Args:
            path (str | Path): Destination.
            vectors (object): The vectors.
            **kwargs (Any): ``start``, ``end`` and the options of
                :meth:`get_data`.

        Returns:
            Path: The path written.
        """
        return self._write(path, "json", vectors, **kwargs)

    @staticmethod
    def _compared(frame: pd.DataFrame) -> list[str]:
        """
        Return the columns compared for revisions.

        Args:
            frame (pd.DataFrame): A fetched frame in either shape.

        Returns:
            list[str]: The value columns present.
        """
        return [c for c in (*_COMPARED, "unit") if c in frame.columns]

    def new_observations(
        self,
        existing: pd.DataFrame | str | Path,
        vectors: object,
        start: object,
        end: object = None,
        *,
        include_revisions: bool = True,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        Fetch only the rows missing from (or revised since) an earlier extract.

        Rows are keyed by ``vector`` and ``date``. With ``include_revisions``
        a row whose value, symbol, status or scalar factor changed is
        returned too.

        Args:
            existing (pd.DataFrame | str | Path): The earlier extract, as a
                frame or a CSV path (a missing file counts as empty).
            vectors (object): The vectors.
            start (object): First reference period (see :meth:`get_data`).
            end (object): Last reference period; ``None`` for today.
            include_revisions (bool): Also return revised rows.
            **kwargs (Any): Options of :meth:`get_data` (``labels``,
                ``scale``, ``tidy``); use the same ones on every run.

        Returns:
            pd.DataFrame: The new (and revised) rows.
        """
        kwargs.pop("as_polars", None)
        fresh: pd.DataFrame = self.get_data(vectors, start, end, **kwargs)
        compared = self._compared(fresh)
        stored = read_existing(existing, fresh, ["value", "scalar_factor_code"])
        return select_new(
            fresh, stored, _KEY, compared, include_revisions=include_revisions
        )

    def update_csv(
        self,
        path: str | Path,
        vectors: object,
        start: object,
        end: object = None,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        Create or update a CSV extract with new and revised rows.

        The first run writes everything fetched. Later runs fetch the range
        again, replace revised rows, add new ones and keep stored rows the
        range no longer covers. Rows are keyed by ``vector`` and ``date``.

        Args:
            path (str | Path): The CSV file.
            vectors (object): The vectors.
            start (object): First reference period (see :meth:`get_data`).
            end (object): Last reference period; ``None`` for today.
            **kwargs (Any): Options of :meth:`get_data` (``labels``,
                ``scale``, ``tidy``); use the same ones on every run.

        Returns:
            pd.DataFrame: The rows added or revised (all rows on the first
            run).
        """
        path = Path(path)
        kwargs.pop("as_polars", None)
        fresh: pd.DataFrame = self.get_data(vectors, start, end, **kwargs)
        if not path.exists() or path.stat().st_size == 0:
            if fresh.empty:
                _log.info("No data fetched; %s not written", path)
                return fresh
            fresh.to_csv(path, index=False)
            _log.info("Created %s with %d rows", path, len(fresh))
            return fresh
        stored = read_existing(path, fresh, ["value", "scalar_factor_code"])
        changed = select_new(fresh, stored, _KEY, self._compared(fresh))
        if changed.empty:
            _log.info("%s is already up to date", path)
            return changed
        combined = upsert(stored, fresh, _KEY, _KEY, date_cols=("date", "release_time"))
        combined.to_csv(path, index=False)
        _log.info(
            "Upserted %d rows into %s (%d rows)", len(changed), path, len(combined)
        )
        return changed


def _drop_factor(unit: pd.Series, factor: pd.Series) -> pd.Series:
    """
    Remove a trailing "in <factor>" from units, once values are scaled.

    Args:
        unit (pd.Series): Units, such as ``Persons in thousands``.
        factor (pd.Series): The published scalar factors, such as
            ``thousands``.

    Returns:
        pd.Series: The units without the factor (``Persons``), as ``string``.
    """
    cleaned = [
        re.sub(rf"\s+in\s+{re.escape(f)}$", "", u, flags=re.IGNORECASE)
        if isinstance(u, str) and isinstance(f, str)
        else u
        for u, f in zip(unit.astype(object), factor.astype(object), strict=True)
    ]
    return pd.Series(cleaned, index=unit.index, dtype="string")


def _tidy(frame: pd.DataFrame) -> pd.DataFrame:
    """
    Put a data frame into the shared tidy shape.

    The unit names the scalar factor when it is not "units" and the unit does
    not already name it, as in ``Dollars (millions)`` (but ``Persons in
    thousands`` stays as is), so no information is lost.

    Args:
        frame (pd.DataFrame): A frame in the default shape.

    Returns:
        pd.DataFrame: ``date``, ``vector``, ``table``, ``coordinate``,
        ``title``, ``value``, ``unit``.
    """
    out = frame.copy()
    scaled = out["scalar_factor_code"].fillna(0).ne(0)
    unit = out["unit"].fillna("")
    factor = out["scalar_factor"].fillna("")
    named = pd.Series(
        [f.lower() in u.lower() for u, f in zip(unit, factor, strict=True)],
        index=out.index,
    )
    combined = (unit + " (" + factor + ")").str.replace(r"^ \(", "(", regex=True)
    out["unit"] = unit.where(~scaled | named, combined)
    return tidy_frame(out, _TIDY_DIMS)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _configure_logging(level: str = "WARNING", log_file: str | None = None) -> None:
    """
    Attach the CLI's console (and optional file) handlers to the package logger.

    Args:
        level (str): Console threshold: ``DEBUG``, ``INFO``, ``WARNING`` or
            ``ERROR``.
        log_file (str | None): A log file to append to, or ``None``.
    """
    configure_logging(_log, level, log_file, flag=_CLI_HANDLER_FLAG)


def _show(frame: pd.DataFrame, out: str | None) -> str:
    """
    Render a frame, or write it to ``out`` (format by extension).

    Args:
        frame (pd.DataFrame): The result.
        out (str | None): Destination; a bare name goes into ``outputs/``.

    Returns:
        str: The table as text, or a status line.
    """
    if out is None:
        return frame.to_string(index=False)
    path = write_frame(frame, resolve_out(out))
    return f"Wrote {len(frame):,} rows -> {path}"


class _Cli:
    """
    Command-line facade over :class:`StatCan`.

    `python-fire <https://github.com/google/python-fire>`_ turns each method
    into a subcommand. Methods return text, because Fire would otherwise print
    a DataFrame's attributes. ``--log-level`` and ``--log-file`` are global
    flags.
    """

    def __init__(self, log_level: str = "WARNING", log_file: str | None = None) -> None:
        """
        Set up CLI logging and a client.

        Args:
            log_level (str): Console log threshold (``DEBUG``, ``INFO``,
                ``WARNING`` or ``ERROR``).
            log_file (str | None): Append a full DEBUG log to this file; a bare
                name is written into ``outputs/``.
        """
        _configure_logging(log_level, resolve_out(log_file) if log_file else None)
        self._client = StatCan()

    def tables(self, search: str | None = None, out: str | None = None) -> str:
        """
        List tables, optionally those whose title holds every search word.

        Args:
            search (str | None): Words of the title, or a table number.
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The table list or a status line.
        """
        frame = self._client.tables(as_text(search))
        if out is None:
            frame = frame[
                ["table", "table_number", "title", "frequency", "end", "archived"]
            ]
        return _show(frame, out)

    def dimensions(self, table: str, out: str | None = None) -> str:
        """
        List a table's dimensions and members.

        Args:
            table (str): The table: ``18100004`` or ``18-10-0004-01``.
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The members or a status line.
        """
        return _show(self._client.dimensions(table), out)

    def series_info(self, vectors: str, out: str | None = None) -> str:
        """
        Show information on series named by vector.

        Args:
            vectors (str): Vectors separated by commas, such as
                ``v41690973,v2062811``.
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The series information or a status line.
        """
        return _show(self._client.series_info(vectors), out)

    def latest(
        self,
        vectors: str,
        periods: int = 1,
        out: str | None = None,
        *,
        scale: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        Fetch the latest data points of vectors.

        Args:
            vectors (str): Vectors separated by commas.
            periods (int): Latest reference periods per vector.
            out (str | None): Write to this file (``.csv``, ``.xlsx``,
                ``.parquet``, ``.json``) instead of printing.
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Use the shared tidy shape.

        Returns:
            str: The data or a status line.
        """
        frame = self._client.latest(vectors, periods, scale=scale, tidy=tidy)
        return _show(frame, out)

    def coordinate(
        self,
        table: str,
        coordinates: str,
        periods: int = 1,
        out: str | None = None,
        *,
        scale: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        Fetch the latest data points of series named by table and coordinate.

        Args:
            table (str): The table.
            coordinates (str): Coordinates separated by commas, such as
                ``2.2,2.3`` (padded with zeros to ten positions).
            periods (int): Latest reference periods per series.
            out (str | None): Write to this file instead of printing.
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Use the shared tidy shape.

        Returns:
            str: The data or a status line.
        """
        frame = self._client.latest_by_coordinate(
            table, coordinates, periods, scale=scale, tidy=tidy
        )
        return _show(frame, out)

    def data(
        self,
        vectors: str,
        start: str,
        end: str | None = None,
        out: str | None = None,
        *,
        scale: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        Fetch the data points of vectors over a range of reference periods.

        Args:
            vectors (str): Vectors separated by commas.
            start (str): First reference period (``2020``, ``2020-01``, ...).
            end (str | None): Last reference period; omit for today.
            out (str | None): Write to this file instead of printing.
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Use the shared tidy shape.

        Returns:
            str: The data or a status line.
        """
        frame = self._client.get_data(vectors, start, end, scale=scale, tidy=tidy)
        return _show(frame, out)

    def released(
        self,
        vectors: str,
        start: str,
        end: str | None = None,
        out: str | None = None,
        *,
        scale: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        Fetch the data points of vectors released within a time range.

        Args:
            vectors (str): Vectors separated by commas.
            start (str): Start of the release range (``2026-11-01`` or
                ``2026-11-16T08:30``).
            end (str | None): End of the range; omit for today.
            out (str | None): Write to this file instead of printing.
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Use the shared tidy shape.

        Returns:
            str: The data or a status line.
        """
        frame = self._client.released(vectors, start, end, scale=scale, tidy=tidy)
        return _show(frame, out)

    def changed_series(self, out: str | None = None) -> str:
        """
        List the series updated in today's release.

        Args:
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The list or a status line.
        """
        return _show(self._client.changed_series(), out)

    def changed_tables(self, date: str | None = None, out: str | None = None) -> str:
        """
        List the tables updated on a day.

        Args:
            date (str | None): The day; omit for today.
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The list or a status line.
        """
        return _show(self._client.changed_tables(date), out)

    def code_set(self, name: str, out: str | None = None) -> str:
        """
        Show one code set (``uom``, ``status``, ``symbol``, ``scalar``, ...).

        Args:
            name (str): The code set.
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The code set or a status line.
        """
        return _show(self._client.code_set(name), out)

    def download_table(
        self, table: str, path: str | None = None, language: str = "en"
    ) -> str:
        """
        Download a table's full CSV zip.

        Args:
            table (str): The table.
            path (str | None): Destination; omit for ``<pid>-<language>.zip``
                in ``outputs/``.
            language (str): ``en`` or ``fr``.

        Returns:
            str: A status line.
        """
        name = path or f"{_product_id(table):08d}-{language}.zip"
        written = self._client.download_table(table, resolve_out(name), language)
        return f"Wrote {written}"

    def update_csv(
        self,
        path: str,
        vectors: str,
        start: str,
        end: str | None = None,
        *,
        scale: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        Create or update a CSV extract with new and revised rows.

        Args:
            path (str): The CSV; a bare name is written into ``outputs/``.
            vectors (str): Vectors separated by commas.
            start (str): First reference period.
            end (str | None): Last reference period; omit for today.
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Use the shared tidy shape.

        Returns:
            str: A status line with the number of rows added or revised.
        """
        out = resolve_out(path)
        changed = self._client.update_csv(
            out, vectors, start, end, scale=scale, tidy=tidy
        )
        return f"Wrote {len(changed):,} new/revised rows -> {out}"


#: CLI parameters kept as typed: Fire would read ``2.2`` as a number,
#: ``2020`` as an int and ``v1,v2`` as a tuple.
_TEXT_PARAMS = (
    "vectors",
    "table",
    "coordinates",
    "start",
    "end",
    "date",
    "search",
    "name",
)

#: Every boolean CLI flag, pinned to ``True`` when given bare.
_BOOL_FLAGS = ("scale", "tidy")


def _keep_text() -> None:
    """Make Fire pass the parameters in :data:`_TEXT_PARAMS` as raw text."""
    set_parse_fns(_Cli, dict.fromkeys(_TEXT_PARAMS, str))


def main() -> None:
    """
    Run the ``statcan`` command-line interface.

    An expected error (bad argument, WDS error, release window, HTTP failure)
    prints ``Error: ...`` and exits with code 1.
    """
    _keep_text()
    run(
        _Cli,
        name="statcan",
        logger=_log,
        expected=(ValueError, StatCanError, requests.RequestException),
        argv=sys.argv[1:],
        bool_flags=_BOOL_FLAGS,
    )


if __name__ == "__main__":
    main()
