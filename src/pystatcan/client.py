"""
This module provides the client for the Statistics Canada Web Data Service (WDS).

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

This is the only module that makes HTTP requests. Every request waits on one
throttle held to :data:`WDS_LIMIT` and shared by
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
"""

from __future__ import annotations  # For postponed evaluation of annotations

import os  # For the rights of the folder a download is written in
import re  # For normalising search words
import secrets  # For the name of that folder
import shutil  # For removing that folder
import threading  # For counting the attempts of a request per thread
import time  # For the wait before a download is repeated
import zipfile  # For checking a downloaded zip
from contextlib import closing  # For closing a streamed answer
from dataclasses import replace  # For the retries left to a download
from pathlib import Path  # For the output paths
from typing import (
    TYPE_CHECKING,  # For type-only imports
    Any,  # For untyped JSON values
    Literal,  # For the output format and shape options
    overload,  # For the typed data overloads
    override,  # For marking BaseClient hook overrides
)

import pandas as pd  # For building and typing DataFrames
from wrapkit.client import BaseClient  # For the shared HTTP client base
from wrapkit.frames import as_polars as _to_polars  # For converting results to polars
from wrapkit.http import (
    RETRY_ERRORS,  # For the transport errors worth another try
    RateLimit,  # For the WDS request limit
    RetryEvent,  # For logging the retry of a download
)
from wrapkit.incremental import (
    read_existing,  # For reading a prior extract
    select_new,  # For picking new rows
    update_frame,  # For updating a CSV
)
from wrapkit.io import write_frame  # For writing frames to files
from wrapkit.log import package_logger  # For the package logger

from pystatcan.answers import (
    _HTTP_ERROR,  # For the HTTP error status
    _HTTP_NOT_FOUND,  # For the "not found" status
    _SHOWN,  # For how many series a message names
    _changed_series,  # For unpacking the changed-series list
    _check_http,  # For raising the right HTTP error
    _envelope,  # For unpacking single answers
    _json,  # For decoding JSON answers
    _objects,  # For unpacking list answers
)
from pystatcan.exceptions import StatCanError  # For the base error
from pystatcan.frames import (
    _COMPARED,  # For the columns compared for revisions
    _KEY,  # For the row key
    _code_map,  # For the code lookups
    _drop_factor,  # For dropping a scaled unit's factor
    _empty_data,  # For the empty data frame
    _mapped,  # For mapping codes to text
    _place,  # For sorting series without a vector
    _points,  # For flattening data points
    _series_key,  # For naming a series, with or without a vector
    _spanned,  # For naming series whose periods run into another year
    _tidy,  # For the tidy shape
    _vector_name,  # For spelling vectors
)
from pystatcan.periods import (
    _end_date,  # For range ends
    _release_bound,  # For release bounds
    _start_date,  # For range starts
    _today,  # For today's date
)
from pystatcan.selection import (
    _chunks,  # For splitting vector lists into batches
    _coordinates,  # For padding coordinates
    _periods,  # For checking period counts
    _product_id,  # For reading tables as product ids
    _vector_ids,  # For reading vectors
    table_number,  # For printing table numbers
)

if TYPE_CHECKING:
    from collections.abc import (
        Iterable,  # For the series objects type hint
        Mapping,  # For the parameter, lookup and object type hints
        Sequence,  # For the vector numbers type hint
    )

    # polars is an optional extra, imported lazily at runtime (as_polars).
    import polars as pl  # For the polars DataFrame type hint
    import requests  # For the session and response type hints
    from wrapkit.http import RetryPolicy  # For the retry rules type hint

    from pystatcan.frames import _SeriesKey  # For the series memo's key type hint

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

# The label of a full-table download: its errors have their own message.
_DOWNLOAD = "download of table "

# Columns of a stored CSV parsed back into numbers before comparing.
_NUMBERS = ["value", "scalar_factor_code"]

_log = package_logger(_PACKAGE)


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class StatCan(BaseClient):  # ruff: ignore[too-many-public-methods] - one method per WDS method, plus exports
    """
    This class is the client for the Statistics Canada Web Data Service.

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

    The session, User-Agent, timeout, retries and throttle come from
    :class:`wrapkit.client.BaseClient`; use the client in a ``with`` block,
    or call ``close()``, to close a session it created.
    """

    distribution = _DIST
    project_url = "https://github.com/hmorao95/pystatcan-client"
    default_base_url = BASE_URL
    default_timeout = 60.0
    rate_limit = WDS_LIMIT
    throttle_key = _HOST
    logger = _log
    error_class = StatCanError
    # A caller's session keeps its own User-Agent; the client's goes on a
    # session it creates (and on a caller's that still has requests' own).
    force_user_agent = False

    def __init__(
        self,
        timeout: float = 60.0,
        requests_per_second: float | None = None,
        max_retries: int = 4,
        batch_size: int = VECTORS_PER_REQUEST,
        session: requests.Session | None = None,
    ) -> None:
        """
        This method sets up the client; no request is sent.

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
            RateLimitError: If ``requests_per_second`` is faster than
                :data:`WDS_LIMIT`.
        """  # ruff: ignore[extraneous-docstring-exception] - RateLimitError is raised by wrapkit's Throttle
        if not 1 <= batch_size <= VECTORS_PER_REQUEST:
            msg = f"batch_size must be between 1 and {VECTORS_PER_REQUEST}, got {batch_size!r}."
            raise ValueError(msg)
        # Read by _retry_policy. As an option of BaseClient it would also
        # replace the retries left that _save gives a repeated download.
        self._max_retries = max_retries
        # The attempt that got the last answer, per thread (see _save).
        self._answered = threading.local()
        # BaseClient builds the throttle: WDS_LIMIT, shared under _HOST.
        super().__init__(
            timeout=timeout,
            requests_per_second=requests_per_second,
            session=session,
        )
        if session is None:
            # A session the client creates carries its User-Agent itself.
            self.session.headers["User-Agent"] = self.user_agent
        self.batch_size = batch_size
        # In-memory memos (never on disk).
        self._codes: dict[str, list[dict[str, Any]]] | None = None
        self._cubes: list[dict[str, Any]] | None = None
        self._meta: dict[int, dict[str, Any]] = {}
        self._series: dict[_SeriesKey, dict[str, Any]] = {}

    @override
    def _repr_fields(self) -> dict[str, object]:
        """
        This method returns what ``repr`` shows: the timeout and the batch size.

        Returns:
            dict[str, object]: ``timeout`` and ``batch_size``, giving
            ``StatCan(timeout=..., batch_size=...)``.
        """
        return {**super()._repr_fields(), "batch_size": self.batch_size}

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    @override
    def _retry_policy(self) -> RetryPolicy:
        """
        This method returns the retry rules: wrapkit's, with this client's ``max_retries``.

        Returns:
            RetryPolicy: The rules.
        """
        return replace(self.retry_policy, max_retries=self._max_retries)

    @override
    def _on_answer(self, resp: requests.Response, attempt: int) -> None:
        """
        This method notes which attempt got an answer, for :meth:`_save`.

        Args:
            resp (requests.Response): The answer.
            attempt (int): The attempt, starting at 1.
        """
        del resp
        self._answered.attempt = attempt

    @override
    def _announce(
        self,
        method: str,
        label: str,
        pairs: list[tuple[str, Any]],
        body: object = None,
    ) -> None:
        """
        This method logs nothing before a request: wrapkit's answer line names it.

        The client never logged a request line; the DEBUG line wrapkit
        writes for each answer (``HTTP 200 for <what> in 0.12s``) is its log
        of every request.

        Args:
            method (str): The HTTP method.
            label (str): What is asked.
            pairs (list[tuple[str, Any]]): The query parameters.
            body (object): The JSON body of a POST.
        """
        del method, label, pairs, body

    @override
    def _check(self, resp: requests.Response, label: str) -> None:
        """
        This method raises the right error for an HTTP error answer.

        A full-table download names only the status; any other answer goes
        through :func:`~pystatcan.answers._check_http` (HTTP 409 is the
        release window).

        Args:
            resp (requests.Response): The final answer (after retries).
            label (str): What is asked.

        Raises:
            StatCanError: For a download that failed (status 400 or more).
        """
        if label.startswith(_DOWNLOAD):
            if resp.status_code >= _HTTP_ERROR:
                msg = f"{label}: HTTP {resp.status_code}"
                raise StatCanError(msg)
            return
        _check_http(resp, label)

    @override
    def _decode_json(self, resp: requests.Response, label: str) -> Any:
        """
        This method decodes a JSON answer, raising :class:`StatCanError` when it is not JSON.

        Args:
            resp (requests.Response): The answer.
            label (str): What is asked.

        Returns:
            Any: The decoded JSON.
        """
        return _json(resp, label)

    def _get(
        self, method: str, what: str, params: Mapping[str, str] | None = None
    ) -> Any:  # ruff: ignore[any-type] - decoded JSON
        """
        This method gets one WDS method, retrying transient failures.

        Args:
            method (str): The method and any path arguments, such as
                ``getCodeSets`` or ``getChangedCubeList/2026-11-16``.
            what (str): What is asked, for log lines and messages.
            params (Mapping[str, str] | None): Query parameters.

        Returns:
            Any: The decoded JSON answer.
        """
        resp = self._send("GET", method, params=dict(params or {}), label=what)
        return self._decode_json(resp, what)

    def _post(self, method: str, body: object, what: str) -> Any:  # ruff: ignore[any-type] - decoded JSON
        """
        This method posts a JSON body to one WDS method, retrying transient failures.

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
        """  # ruff: ignore[extraneous-docstring-exception] - raised by BaseClient._send
        resp = self._send("POST", method, json=body, label=what)
        return self._decode_json(resp, what)

    # ------------------------------------------------------------------ #
    # Code sets and tables
    # ------------------------------------------------------------------ #
    def _code_sets(self) -> dict[str, list[dict[str, Any]]]:
        """
        This method returns the raw code sets, fetched once per client.

        Returns:
            dict[str, list[dict[str, Any]]]: Rows by code set name.
        """
        if self._codes is None:
            self._codes = _envelope(self._get("getCodeSets", "code sets"), "code sets")
        return self._codes

    def code_sets(self) -> dict[str, pd.DataFrame]:
        """
        This method returns every WDS code set as a DataFrame.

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
        This method returns one code set as a DataFrame.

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
        This method returns the code -> text lookups used to label data points.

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
        This method lists the tables, optionally those whose title holds every search word.

        The full list (about 8,000 tables, ``getAllCubesListLite``) is fetched
        once per client.

        Args:
            search (str | None): Words that must all appear in the English
                title (case-insensitive), or a table number.

        Returns:
            pd.DataFrame: ``table`` (product id), ``table_number``,
            ``cansim_id``, ``title``, ``frequency``, ``start`` and ``end``
            (first and last reference period, as dates), ``release_time``
            (Eastern time), ``archived`` (bool), ``subjects`` and ``surveys``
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
            # The list gives UTC instants: a date is midnight in Ottawa (04:00
            # or 05:00 UTC), a release at 08:30 Eastern is 12:30 or 13:30 UTC.
            stamps = pd.to_datetime(frame[col], utc=True, errors="coerce")
            local = stamps.dt.tz_convert("America/Toronto").dt.tz_localize(None)
            if col != "release_time":
                # Toronto's own offset before 1895 is not a whole number of
                # hours: rounding brings those dates back to midnight too.
                local = local.dt.round("D")
            frame[col] = local.astype("datetime64[ns]")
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
        This method returns a table's raw metadata (``getCubeMetadata``).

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
        This method returns a table's dimensions and their members, one row per member.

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
    def _info_objects(self, keys: Sequence[_SeriesKey]) -> list[dict[str, Any]]:
        """
        This method returns the information of series, fetching unknown ones.

        Args:
            keys (Sequence[_SeriesKey]): Vector numbers, or the table and
                coordinate of series without a vector.

        Returns:
            list[dict[str, Any]]: The series objects, in the order asked.
        """
        missing = [k for k in keys if k not in self._series]
        vectors = [k for k in missing if not isinstance(k, tuple)]
        for batch in _chunks(vectors, self.batch_size):
            what = f"series information of {len(batch)} vector(s)"
            body = [{"vectorId": v} for v in batch]
            self._remember(
                _objects(self._post("getSeriesInfoFromVector", body, what), what)
            )
        by_table: dict[int, list[str]] = {}
        for key in missing:
            if isinstance(key, tuple):
                by_table.setdefault(key[0], []).append(key[1])
        for pid, coordinates in by_table.items():
            self._info_by_coordinate(pid, coordinates)
        return [self._series[k] for k in keys if k in self._series]

    def _info_by_coordinate(
        self, pid: int, coordinates: Sequence[str]
    ) -> list[dict[str, Any]]:
        """
        This method fetches the information of series named by coordinate.

        Args:
            pid (int): The table's product id.
            coordinates (Sequence[str]): Coordinates with all ten positions.

        Returns:
            list[dict[str, Any]]: The series objects, as the WDS answers them.
        """
        found: list[dict[str, Any]] = []
        for batch in _chunks(coordinates, self.batch_size):
            what = f"series information of {len(batch)} coordinate(s) of table {pid}"
            body = [{"productId": pid, "coordinate": c} for c in batch]
            found += _objects(
                self._post("getSeriesInfoFromCubePidCoord", body, what), what
            )
        self._remember(found)
        return found

    def _remember(self, objects: Iterable[dict[str, Any]]) -> None:
        """
        This method keeps series information in memory for later calls.

        Args:
            objects (Iterable[dict[str, Any]]): Series objects.
        """
        for obj in objects:
            self._series[_series_key(obj)] = obj

    def _info_frame(self, objects: Iterable[Mapping[str, Any]]) -> pd.DataFrame:
        """
        This method builds the series-information frame.

        Args:
            objects (Iterable[Mapping[str, Any]]): Series objects.

        Returns:
            pd.DataFrame: See :meth:`series_info`.
        """
        look = self._lookups()
        rows = [
            {
                "vector": _vector_name(obj["vectorId"]),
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
        This method returns information on series named by vector (``getSeriesInfoFromVector``).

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
        This method returns information on series named by table and coordinate.

        Uses ``getSeriesInfoFromCubePidCoord``. A short coordinate (``"2.2"``)
        is padded with zeros to ten positions.

        Args:
            table (object): The table: ``18100004`` or ``"18-10-0004-01"``.
            coordinates (object): One or several coordinates, as text (the
                number 2.10 is 2.1); several in one string are separated by
                commas, semicolons or spaces.

        Returns:
            pd.DataFrame: As :meth:`series_info`; ``vector`` is missing for
            the series of a table without vectors (such as the 2021 census
            tables).
        """
        found = self._info_by_coordinate(_product_id(table), _coordinates(coordinates))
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
        This method turns the objects of a data answer into the returned frame.

        Args:
            objects (list[dict[str, Any]]): Series objects with data points.
            labels (bool): Add ``title`` and ``unit`` from the series
                information (one request per batch of new series).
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
            info: dict[_SeriesKey, Mapping[str, Any]] = {}
            if labels:
                keys = list(dict.fromkeys(raw["series"].tolist()))
                info = {_series_key(o): o for o in self._info_objects(keys)}
            frame = self._data_frame(raw, look, info, scale=scale)
            if spanned := _spanned(raw):
                more = len(spanned) - _SHOWN
                _log.warning(
                    "%d series with reference periods that run into another year; "
                    "'date' holds the first year only: %s%s",
                    len(spanned),
                    ", ".join(spanned[:_SHOWN]),
                    f" and {more} more" if more > 0 else "",
                )
        if tidy:
            frame = _tidy(frame)
        return _to_polars(frame, _DIST) if as_polars else frame

    @staticmethod
    def _data_frame(
        raw: pd.DataFrame,
        look: Mapping[str, Mapping[str, str | None]],
        info: Mapping[_SeriesKey, Mapping[str, Any]],
        *,
        scale: bool,
    ) -> pd.DataFrame:
        """
        This method labels and types the raw data rows.

        Args:
            raw (pd.DataFrame): Rows from :func:`_points`.
            look (Mapping[str, Mapping[str, str | None]]): Code lookups.
            info (Mapping[_SeriesKey, Mapping[str, Any]]): Series information
                by series key (empty without labels).
            scale (bool): Multiply values by their scalar factor.

        Returns:
            pd.DataFrame: The default data shape, sorted by vector and date
            (series without a vector by coordinate and date).
        """
        ids, series = raw["vector_id"], raw["series"]
        value = pd.to_numeric(raw["value"], errors="coerce").astype("float64")
        factor = pd.to_numeric(raw["scalar_factor_code"], errors="coerce").astype(
            "Int64"
        )
        unit = _mapped(
            series.map(lambda k: info.get(k, {}).get("memberUomCode")), look["uom"]
        )
        if scale:
            value *= 10.0 ** factor.fillna(0).astype("float64")
            # Some units name the factor ("Persons in thousands"): drop it.
            unit = _drop_factor(unit, _mapped(factor, look["scalar"]))
            factor = factor.where(factor.isna(), 0)
        frame = pd.DataFrame(
            {
                "date": pd.to_datetime(raw["ref_per"], errors="coerce"),
                "vector": ids.map(_vector_name).astype("string"),
                "table": raw["table"].astype("string"),
                "coordinate": raw["coordinate"].astype("string"),
                "title": series.map(
                    lambda k: info.get(k, {}).get("SeriesTitleEn")
                ).astype("string"),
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
        order = frame.assign(_id=ids, _place=series.map(_place)).sort_values(
            ["_id", "_place", "date"], kind="stable"
        )
        return frame.loc[order.index].reset_index(drop=True)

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
        This method fetches the latest ``periods`` data points of vectors.

        Uses ``getDataFromVectorsAndLatestNPeriods``, in batches of
        ``batch_size`` vectors.

        Args:
            vectors (object): One or several vectors: ``"v41690973"``,
                ``41690973``, ``"v41690973, v2062811"`` or a list.
            periods (int): Latest reference periods per vector.
            labels (bool): Add the series ``title`` (member names joined by
                ``;``) and ``unit`` from the series information, one extra
                request per batch of series not seen before by this client.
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
            period: ``date`` (start of the reference period; of a fiscal,
            school or multi-year period such as 2023/2024 the first year
            only, and a warning is logged), ``vector``, ``table`` (product id),
            ``coordinate``, ``title``, ``frequency``,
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
        This method fetches the latest ``periods`` data points of series named by coordinate.

        Uses ``getDataFromCubePidCoordAndLatestNPeriods``. A short coordinate
        (``"2.2"``) is padded with zeros to ten positions.

        Args:
            table (object): The table: ``18100004`` or ``"18-10-0004-01"``.
            coordinates (object): One or several coordinates, as text (the
                number 2.10 is 2.1); several in one string are separated by
                commas, semicolons or spaces.
            periods (int): Latest reference periods per series.
            labels (bool): Add ``title`` and ``unit`` (see :meth:`latest`).
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Return the shared tidy shape.
            as_polars (bool): Return a polars DataFrame.

        Returns:
            pd.DataFrame | pl.DataFrame: As :meth:`latest`. The series of a
            table without vectors (such as the 2021 census tables) have a
            missing ``vector`` and are told apart by ``coordinate``.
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
        This method fetches the data points of vectors over a range of reference periods.

        Uses ``getDataFromVectorByReferencePeriodRange`` (GET), in batches of
        ``batch_size`` vectors. A period bound covers its whole period:
        ``start="2020"`` starts on 2020-01-01 and ``end="2024-06"`` ends on
        2024-06-30.

        Args:
            vectors (object): One or several vectors (see :meth:`latest`).
            start (object): First reference period: ``2020``, ``2020-Q1``,
                ``2020-01``, ``2020-01-15`` (or ``20200115``, ``2020/1/15``) or
                a date. A day that can be read in two ways, such as
                ``01/09/2025``, is refused.
            end (object): Last reference period, same spellings; ``None`` for
                today.
            labels (bool): Add ``title`` and ``unit`` (see :meth:`latest`).
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Return the shared tidy shape.
            as_polars (bool): Return a polars DataFrame.

        Returns:
            pd.DataFrame | pl.DataFrame: As :meth:`latest`.

        Raises:
            ValueError: If ``end`` is before ``start``, or either is not a
                date or can be read in two ways.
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
        This method fetches the data points of vectors released within a time range.

        Uses ``getBulkVectorDataByRange``, in batches of ``batch_size``
        vectors: every data point whose release time falls in the range,
        whatever its reference period (new periods and revisions alike).
        Release times are Eastern time; a day without a time covers the whole
        day, and so does a datetime or timestamp object at midnight. A time
        with a zone (``2026-11-16T13:30Z``, ``datetime.now(UTC)``) is converted
        to Eastern time; a time without one is Eastern time.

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
            ValueError: If ``end`` is before ``start``, or either is not a
                date or can be read in two ways.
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
        This method lists the series updated in today's release (``getChangedSeriesList``).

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
            objects = _changed_series(self._get("getChangedSeriesList", what), what)
        except StatCanError as exc:
            if f"HTTP {_HTTP_NOT_FOUND}" not in str(exc):
                raise
            objects = []
        frame = pd.DataFrame(
            {
                "vector": [_vector_name(o["vectorId"]) for o in objects],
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
        This method lists the tables updated on a day (``getChangedCubeList``).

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
        This method returns the URL of a table's full CSV download (``getFullTableDownloadCSV``).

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
        This method downloads a table's full CSV zip, to memory or to a file.

        Nothing is kept anywhere else: without ``path`` the zip's bytes are
        returned, with ``path`` they are written there, once the whole zip has
        arrived: a download that fails leaves an earlier file as it was. Read
        the table with ``pandas.read_csv(io.BytesIO(data), compression="zip")``
        only after opening the zip, which holds two files (``<pid>.csv`` and
        ``<pid>_MetaData.csv``); see the README.

        Args:
            table (object): The table: ``18100004`` or ``"18-10-0004-01"``.
            path (str | Path | None): Where to write the zip; ``None`` to
                return its bytes.
            language (str): ``"en"`` or ``"fr"``.

        Returns:
            bytes | Path: The zip's bytes, or the path written.

        Raises:
            StatCanError: If the download fails, or what arrives for ``path``
                is not a whole zip.
        """
        url = self.table_csv_url(table, language)
        what = f"{_DOWNLOAD}{_product_id(table)}"
        if path is None:
            # _check raises the download's own error message.
            return self._send("GET", url, label=what).content
        out = Path(path)
        # Not tempfile's folder: on Windows it is private, and so would be the
        # file moved out of it; and where no folder may be made, tempfile
        # tries other names without end instead of raising.
        folder = out.parent / f".pystatcan-{secrets.token_hex(8)}"
        folder.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        try:
            whole = folder / out.name
            self._save(url, what, whole)
            if not zipfile.is_zipfile(whole):
                msg = f"{what}: the answer is not a whole zip file; {out} not written"
                raise StatCanError(msg)
            whole.replace(out)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        _log.info("Wrote %s", out)
        return out

    def _save(self, url: str, what: str, path: Path) -> None:
        """
        This method writes the body of a download to a file, starting again when the connection drops.

        ``_send`` retries until the answer begins; a body that breaks off
        later is retried here. Both share the client's ``max_retries``.

        Args:
            url (str): The URL of the zip.
            what (str): What is asked, for log lines and messages.
            path (Path): The file to write.

        Raises:
            requests.RequestException: The transport error, once the retries
                are used up.
        """  # ruff: ignore[extraneous-docstring-exception,undocumented-raised-exception] - RETRY_ERRORS are RequestExceptions
        total = self._policy.max_retries
        used = 0
        while True:
            self._answered.attempt = 1
            policy = replace(self._policy, max_retries=total - used)
            resp = self._send("GET", url, label=what, stream=True, retry_policy=policy)
            used += self._answered.attempt
            try:
                with closing(resp), path.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=1 << 20):
                        fh.write(chunk)
            except RETRY_ERRORS as exc:
                if used > total:
                    raise
                wait = self._policy.wait(used)
                reason = type(exc).__name__
                self._on_retry(
                    RetryEvent("GET", what, wait, used + 1, total + 1, reason)
                )
                time.sleep(wait)
            else:
                return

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
        This method fetches with :meth:`get_data` and writes the frame.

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
        This method fetches data (:meth:`get_data`) and writes it to a CSV file.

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
        This method fetches data (:meth:`get_data`) and writes it to an Excel file.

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
        This method fetches data (:meth:`get_data`) and writes it to a Parquet file.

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
        This method fetches data (:meth:`get_data`) and writes it to a JSON file of records.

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
        This method returns the columns compared for revisions.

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
        This method fetches only the rows missing from (or revised since) an earlier extract.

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
        stored = read_existing(existing, fresh, _NUMBERS)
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
        This method creates or updates a CSV extract with new and revised rows.

        The first run writes everything fetched. Later runs fetch the range
        again, replace revised rows, add new ones and keep stored rows the
        range no longer covers. Rows are keyed by ``vector`` and ``date``.
        The update is wrapkit's ``update_frame``: the file is sorted by the
        key and has the same bytes on every run, and a stored file with
        other columns (the tidy shape against the default one) raises
        ``wrapkit.incremental.SchemaChangeError``.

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
        if fresh.empty:
            # Nothing fetched adds nothing: leave the file as it is (and do
            # not create a header-only file on a first run).
            if not path.exists() or path.stat().st_size == 0:
                _log.info("No data fetched; %s not written", path)
            else:
                _log.info("%s is already up to date", path)
            return fresh
        result = update_frame(
            path,
            fresh,
            _KEY,
            value_cols=self._compared(fresh),
            number_cols=_NUMBERS,
            date_cols=("date", "release_time"),
        )
        if result.created:
            _log.info("Created %s with %d rows", path, result.rows)
        elif not result.written:
            _log.info("%s is already up to date", path)
        else:
            _log.info(
                "Upserted %d rows into %s (%d rows)",
                len(result.changes),
                path,
                result.rows,
            )
        return result.changes
