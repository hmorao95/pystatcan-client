"""
Tests for :mod:`pystatcan`, on trimmed real WDS answers (``tests/fixtures``).

No test calls the network: a fake session serves the fixtures by WDS method.
The one live smoke test is marked ``live`` and runs only with
``pytest -m live``.
"""

from __future__ import annotations

import copy
import datetime as dt
import io
import json
import zipfile
from pathlib import Path
from typing import Any, cast

import fire
import pandas as pd
import pytest
import requests
from wrapkit.http import RateLimitError

import pystatcan
from pystatcan import core
from pystatcan.core import (
    ReleaseWindowError,
    StatCan,
    StatCanError,
    TableUnavailableError,
)

FIXTURES = Path(__file__).parent / "fixtures"

CPI = 41690973
LFS = 2062811


def _load(name: str) -> Any:
    """Read a fixture as JSON."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class _Resp:
    """A minimal stand-in for :class:`requests.Response`."""

    def __init__(
        self,
        status: int,
        body: object = None,
        *,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Keep the status and body (JSON or raw bytes)."""
        self.status_code = status
        self._body = body
        if content is None:
            content = b"" if body is None else json.dumps(body).encode()
        self.content = content
        self.text = content.decode("utf-8", errors="replace")
        self.headers = headers or {}

    def json(self) -> Any:
        """Decode the body."""
        return json.loads(self.content)

    def iter_content(self, chunk_size: int = 1) -> list[bytes]:
        """Yield the body in chunks."""
        return [
            self.content[i : i + chunk_size]
            for i in range(0, len(self.content), chunk_size)
        ]


class _FakeSession:
    """Answers by WDS method name and records every call."""

    def __init__(self, routes: dict[str, Any]) -> None:
        """Keep the method -> answer routes."""
        self.routes = routes
        self.calls: list[tuple[str, str, Any]] = []
        self.headers: dict[str, str] = {}

    def _answer(self, url: str, payload: Any) -> _Resp:
        """Pick the answer for a URL."""
        name = url.removeprefix(core.BASE_URL)
        key = next(
            (
                k
                for k in self.routes
                if name == k or name.startswith(k + "/") or url == k
            ),
            None,
        )
        if key is None:
            return _Resp(404, {"message": "Not data found"})
        route = self.routes[key]
        if isinstance(route, list):
            return cast("_Resp", route.pop(0) if len(route) > 1 else route[0])
        if callable(route):
            return cast("_Resp", route(payload))
        return cast("_Resp", route)

    def get(self, url: str, params: Any = None, **_kwargs: Any) -> _Resp:
        """Answer a GET."""
        self.calls.append(("GET", url, params))
        return self._answer(url, params)

    def post(self, url: str, json: Any = None, **_kwargs: Any) -> _Resp:
        """Answer a POST."""
        self.calls.append(("POST", url, json))
        return self._answer(url, json)


def _ok(name: str) -> _Resp:
    """A 200 answer holding a fixture."""
    return _Resp(200, _load(name))


def _base_routes() -> dict[str, Any]:
    """Routes every data call needs: code sets and series information."""
    return {
        "getCodeSets": _ok("code_sets.json"),
        "getSeriesInfoFromVector": _ok("series_info_vectors.json"),
    }


def _client(routes: dict[str, Any], **kwargs: Any) -> tuple[StatCan, _FakeSession]:
    """A client on a fake session."""
    session = _FakeSession({**_base_routes(), **routes})
    options: dict[str, Any] = {"max_retries": 0}
    options.update(kwargs)
    client = StatCan(session=cast("requests.Session", session), **options)
    return client, session


def _methods(session: _FakeSession) -> list[str]:
    """The WDS methods called, in order."""
    return [
        url.removeprefix(core.BASE_URL).split("/")[0] for _, url, _ in session.calls
    ]


# --------------------------------------------------------------------------- #
# Package surface
# --------------------------------------------------------------------------- #
def test_exports() -> None:
    """The package re-exports the public names."""
    assert pystatcan.StatCan is StatCan
    assert set(pystatcan.__all__) == set(core.__all__)
    assert pystatcan.WDS_LIMIT.requests_per_second == pytest.approx(25.0)
    assert "user-guide" in pystatcan.WDS_LIMIT.source


def test_version_matches_citation() -> None:
    """The version in pyproject.toml, CITATION.cff and the README agree."""
    root = Path(__file__).parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    citation = (root / "CITATION.cff").read_text("utf-8")
    readme = (root / "README.md").read_text("utf-8")
    version = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert f'version: "{version}"' in citation
    assert f"(v{version})" in readme


def test_repr_and_default_session() -> None:
    """A default client builds its own session with the User-Agent."""
    client = StatCan()
    assert "StatCan(" in repr(client)
    assert "pystatcan-client" in str(client.session.headers["User-Agent"])


def test_rate_limit_enforced() -> None:
    """A faster rate than 25 a second is refused; slower is fine."""
    with pytest.raises(RateLimitError):
        StatCan(requests_per_second=50)
    assert StatCan(requests_per_second=5)._throttle.interval == pytest.approx(0.2)
    assert StatCan()._throttle.interval == pytest.approx(0.04)


@pytest.mark.parametrize("size", [0, 101])
def test_batch_size_bounds(size: int) -> None:
    """batch_size must be within 1..VECTORS_PER_REQUEST."""
    with pytest.raises(ValueError, match="batch_size"):
        StatCan(batch_size=size)


# --------------------------------------------------------------------------- #
# Argument parsing
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("v41690973", [CPI]),
        (CPI, [CPI]),
        ("V41690973, 2062811", [CPI, LFS]),
        (["v41690973", "v41690973;v2062811"], [CPI, LFS]),
        (("v1", 2), [1, 2]),
    ],
)
def test_vector_ids(given: object, expected: list[int]) -> None:
    """Vectors are read in every spelling, repeats dropped."""
    assert core._vector_ids(given) == expected


@pytest.mark.parametrize("bad", ["x1", "v0", "", True, "v1.5"])
def test_vector_ids_bad(bad: object) -> None:
    """Non-vectors are refused."""
    with pytest.raises(ValueError, match="vector"):
        core._vector_ids(bad)


@pytest.mark.parametrize(
    "given", [18100004, "18100004", "18-10-0004-01", "1810000401", " 18-10-0004 "]
)
def test_product_id(given: object) -> None:
    """Table numbers are read in every spelling."""
    assert core._product_id(given) == 18100004
    assert pystatcan.table_number(given) == "18-10-0004-01"


@pytest.mark.parametrize("bad", ["1810", "abc", True, 123456789])
def test_product_id_bad(bad: object) -> None:
    """Non-tables are refused."""
    with pytest.raises(ValueError, match="table number"):
        core._product_id(bad)


def test_coordinates() -> None:
    """Coordinates are padded to ten positions; numbers are read too."""
    assert core._coordinates("2.2") == ["2.2.0.0.0.0.0.0.0.0"]
    assert core._coordinates(2.2) == ["2.2.0.0.0.0.0.0.0.0"]
    assert core._coordinates("2.2; 2.3 ,2.2") == [
        "2.2.0.0.0.0.0.0.0.0",
        "2.3.0.0.0.0.0.0.0.0",
    ]
    with pytest.raises(ValueError, match="coordinate"):
        core._coordinates("2.x")
    with pytest.raises(ValueError, match="coordinate"):
        core._coordinates(".".join(["1"] * 11))
    with pytest.raises(ValueError, match="No coordinate"):
        core._coordinates("")


@pytest.mark.parametrize("bad", [0, -1, True, 1.5])
def test_periods_bad(bad: Any) -> None:
    """The number of periods must be a positive int."""
    with pytest.raises(ValueError, match="periods"):
        core._periods(bad)


def test_dates() -> None:
    """Period bounds cover their whole period; full dates are kept."""
    assert core._start_date("2020") == dt.date(2020, 1, 1)
    assert core._end_date("2020") == dt.date(2020, 12, 31)
    assert core._end_date("2024-Q2") == dt.date(2024, 6, 30)
    assert core._end_date("2024-06-15") == dt.date(2024, 6, 15)
    assert core._release_bound("2026-11-16", end=False) == "2026-11-16T00:00"
    assert core._release_bound("2026-11", end=True) == "2026-11-30T23:59"
    assert core._release_bound("2026-11-16T08:30", end=True) == "2026-11-16T08:30"
    assert isinstance(core._today(), dt.date)


# --------------------------------------------------------------------------- #
# Code sets and tables
# --------------------------------------------------------------------------- #
def test_code_sets_memoized() -> None:
    """Code sets are fetched once per client."""
    client, session = _client({})
    sets = client.code_sets()
    assert {"scalar", "status", "symbol", "uom"} <= set(sets)
    assert client.code_set("scalar").shape[0] == 10
    with pytest.raises(ValueError, match="No code set"):
        client.code_set("nope")
    assert _methods(session) == ["getCodeSets"]


def test_tables_and_search() -> None:
    """The table list is labelled and searchable by words or number."""
    client, session = _client({"getAllCubesListLite": _ok("cubes_list_lite.json")})
    frame = client.tables()
    assert len(frame) == 5
    cpi = frame[frame["table"] == "18100004"].iloc[0]
    assert cpi["table_number"] == "18-10-0004-01"
    assert cpi["frequency"] == "Monthly"
    assert not cpi["archived"]
    assert frame.loc[frame["table"] == "10100001", "archived"].iloc[0]
    assert str(frame["release_time"].dtype) == "datetime64[ns]"
    hits = client.tables("consumer PRICE index")
    assert set(hits["table"]) >= {"18100004"}
    assert all("price" in t.lower() for t in hits["title"])
    assert client.tables("18-10-0004-01")["table"].tolist() == ["18100004"]
    assert _methods(session).count("getAllCubesListLite") == 1


def test_tables_empty() -> None:
    """An empty list gives an empty frame."""
    client, _ = _client({"getAllCubesListLite": _Resp(200, [])})
    assert client.tables().empty


def test_metadata_and_dimensions() -> None:
    """Metadata is memoized and dimensions flatten to one row per member."""
    client, session = _client({"getCubeMetadata": _ok("cube_metadata_18100004.json")})
    meta = client.metadata("18-10-0004-01")
    assert meta["cubeTitleEn"].startswith("Consumer Price Index")
    dims = client.dimensions(18100004)
    assert list(dims.columns) == [
        "dimension_position",
        "dimension",
        "member_id",
        "parent_member_id",
        "member",
        "classification_code",
        "terminated",
        "unit",
    ]
    assert dims.iloc[0][["dimension", "member"]].tolist() == ["Geography", "Canada"]
    assert _methods(session).count("getCubeMetadata") == 1
    assert session.calls[0][2] == [{"productId": 18100004}]


def test_metadata_failure_named() -> None:
    """A failed item in a list answer raises, naming it."""
    client, _ = _client({"getCubeMetadata": _ok("cube_not_available.json")})
    with pytest.raises(StatCanError, match="CUBE_NOT_AVAILABLE"):
        client.metadata(99999999)


def test_mixed_answer_raises() -> None:
    """One failed item among good ones fails the call."""
    payload = _load("cube_metadata_mixed.json")
    with pytest.raises(StatCanError, match="1 item"):
        core._objects(payload, "x")


# --------------------------------------------------------------------------- #
# Series information
# --------------------------------------------------------------------------- #
def test_series_info() -> None:
    """Series information is labelled from the code sets and memoized."""
    client, session = _client({})
    info = client.series_info("v2062811, v41690973")
    lfs = info[info["vector"] == "v2062811"].iloc[0]
    assert lfs["table"] == "14100287"
    assert lfs["scalar_factor"] == "thousands"
    assert lfs["unit"] == "Persons in thousands"
    assert lfs["title"].startswith("Canada;Employment")
    client.series_info(CPI)
    assert _methods(session).count("getSeriesInfoFromVector") == 1


def test_series_info_by_coordinate() -> None:
    """Coordinates are padded and sent with the table."""
    client, session = _client(
        {"getSeriesInfoFromCubePidCoord": _ok("series_info_coord.json")}
    )
    info = client.series_info_by_coordinate("18-10-0004-01", "2.2")
    assert info["vector"].tolist() == ["v41690973"]
    assert info["unit"].tolist() == ["2002=100"]
    body = next(
        b for m, u, b in session.calls if u.endswith("getSeriesInfoFromCubePidCoord")
    )
    assert body == [{"productId": 18100004, "coordinate": "2.2.0.0.0.0.0.0.0.0"}]


# --------------------------------------------------------------------------- #
# Data points
# --------------------------------------------------------------------------- #
def test_latest() -> None:
    """Latest periods come back one row per vector and period, labelled."""
    client, session = _client(
        {"getDataFromVectorsAndLatestNPeriods": _ok("latest_n_lfs.json")}
    )
    frame = client.latest("v2062811", periods=3)
    assert list(frame.columns) == core._DATA_COLUMNS
    assert len(frame) == 3
    row = frame.iloc[-1]
    assert row["date"] == pd.Timestamp("2026-11-01")
    assert row["value"] == pytest.approx(21124.0)
    assert row["scalar_factor"] == "thousands"
    assert row["scalar_factor_code"] == 3
    assert row["unit"] == "Persons in thousands"
    assert row["frequency"] == "Monthly"
    assert pd.isna(row["symbol"])
    assert pd.isna(row["status"])
    assert not row["suppressed"]
    assert row["release_time"] == pd.Timestamp("2026-12-04 08:30")
    body = session.calls[0][2]
    assert body == [{"vectorId": LFS, "latestN": 3}]


def test_latest_scale_and_tidy() -> None:
    """Scaling multiplies out the factor; tidy names the factor in the unit."""
    client, _ = _client(
        {"getDataFromVectorsAndLatestNPeriods": _ok("latest_n_lfs.json")}
    )
    scaled = client.latest(LFS, 3, scale=True)
    assert scaled["value"].iloc[-1] == pytest.approx(21_124_000.0)
    assert scaled["scalar_factor"].iloc[-1] == "units"
    assert scaled["unit"].iloc[-1] == "Persons"
    tidy = client.latest(LFS, 3, tidy=True)
    assert list(tidy.columns) == [
        "date",
        "vector",
        "table",
        "coordinate",
        "title",
        "value",
        "unit",
    ]
    assert tidy["unit"].iloc[0] == "Persons in thousands"
    tidy_scaled = client.latest(LFS, 3, tidy=True, scale=True)
    assert tidy_scaled["unit"].iloc[0] == "Persons"
    payload = copy.deepcopy(_load("series_info_vectors.json"))
    payload[0]["object"]["memberUomCode"] = 17
    client, _ = _client(
        {
            "getDataFromVectorsAndLatestNPeriods": _ok("latest_n_lfs.json"),
            "getSeriesInfoFromVector": _Resp(200, payload),
        }
    )
    assert client.latest(LFS, 3, tidy=True)["unit"].iloc[0] == "2002=100 (thousands)"


def test_latest_without_labels() -> None:
    """labels=False skips the series information request."""
    client, session = _client(
        {"getDataFromVectorsAndLatestNPeriods": _ok("latest_n_cpi.json")}
    )
    frame = client.latest([CPI, "v41690914"], 3, labels=False)
    assert frame["vector"].unique().tolist() == ["v41690914", "v41690973"]
    assert frame["title"].isna().all()
    assert "getSeriesInfoFromVector" not in _methods(session)


def test_latest_batches() -> None:
    """Long vector lists are split by batch_size."""
    client, session = _client(
        {"getDataFromVectorsAndLatestNPeriods": _ok("latest_n_cpi.json")}, batch_size=1
    )
    client.latest([CPI, 41690914], labels=False)
    assert _methods(session).count("getDataFromVectorsAndLatestNPeriods") == 2


def test_status_symbol_and_suppression() -> None:
    """Status, symbol and security codes map to their published signs."""
    payload = copy.deepcopy(_load("latest_n_lfs.json"))
    points = payload[0]["object"]["vectorDataPoint"]
    points[0].update(statusCode=7, symbolCode=1)
    points[1].update(securityLevelCode=1, value=None, statusCode=1)
    client, _ = _client({"getDataFromVectorsAndLatestNPeriods": _Resp(200, payload)})
    frame = client.latest(LFS, 3)
    assert frame["status"].tolist()[:2] == ["E", ".."]
    assert frame["symbol"].iloc[0] == "p"
    assert frame["suppressed"].tolist() == [False, True, False]
    assert pd.isna(frame["value"].iloc[1])


def test_latest_by_coordinate() -> None:
    """Coordinate data uses the table and padded coordinates."""
    client, session = _client(
        {"getDataFromCubePidCoordAndLatestNPeriods": _ok("coord_latest_n.json")}
    )
    frame = client.latest_by_coordinate(18100004, "2.2", periods=2)
    assert frame["value"].tolist() == [170.0, 170.4]
    assert frame["unit"].tolist() == ["2002=100", "2002=100"]
    body = session.calls[0][2]
    assert body == [
        {"productId": 18100004, "coordinate": "2.2.0.0.0.0.0.0.0.0", "latestN": 2}
    ]


def test_get_data() -> None:
    """A reference-period range is a GET with whole-period bounds."""
    client, session = _client(
        {"getDataFromVectorByReferencePeriodRange": _ok("ref_period_range.json")}
    )
    frame = client.get_data("v41690973,v41690914", "2026-06", "2026-08")
    assert len(frame) == 6
    method, _, params = session.calls[0]
    assert method == "GET"
    assert params == {
        "vectorIds": "41690973,41690914",
        "startRefPeriod": "2026-06-01",
        "endReferencePeriod": "2026-08-31",
    }
    with pytest.raises(ValueError, match="before start"):
        client.get_data(CPI, "2024", "2023")


def test_get_data_polars() -> None:
    """as_polars returns a polars DataFrame."""
    client, _ = _client(
        {"getDataFromVectorByReferencePeriodRange": _ok("ref_period_range.json")}
    )
    frame = client.get_data(CPI, "2026-06", as_polars=True)
    assert type(frame).__module__.startswith("polars")
    assert len(frame) == 6


def test_released() -> None:
    """A release range is a POST with time bounds."""
    client, session = _client({"getBulkVectorDataByRange": _ok("bulk_by_release.json")})
    frame = client.released([CPI, 41690914], "2026-10-01", "2026-11-30")
    assert not frame.empty
    body = session.calls[0][2]
    assert body == {
        "vectorIds": [str(CPI), "41690914"],
        "startDataPointReleaseDate": "2026-10-01T00:00",
        "endDataPointReleaseDate": "2026-11-30T23:59",
    }
    client.released(CPI, "2026-11-01")
    with pytest.raises(ValueError, match="before start"):
        client.released(CPI, "2026-11-02", "2026-11-01")


def test_empty_data() -> None:
    """No data points give an empty frame with the columns."""
    client, _ = _client({"getDataFromVectorsAndLatestNPeriods": _Resp(200, [])})
    frame = client.latest(CPI)
    assert frame.empty
    assert list(frame.columns) == core._DATA_COLUMNS
    assert client.latest(CPI, tidy=True).empty


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
def test_release_window_409() -> None:
    """HTTP 409 raises ReleaseWindowError at once, explaining the window."""
    client, session = _client(
        {"getChangedSeriesList": _Resp(409, _load("not_released_409.json"))},
        max_retries=3,
    )
    with pytest.raises(
        ReleaseWindowError,
        match=r"08:30 Eastern.*not released yet|not released yet.*08:30",
    ):
        client.changed_series()
    assert len(session.calls) == 1


def test_release_window_409_post() -> None:
    """A POST answered 409 is not retried either."""
    client, session = _client(
        {"getCubeMetadata": _Resp(409, {"message": "locked"})}, max_retries=3
    )
    with pytest.raises(ReleaseWindowError):
        client.metadata(18100004)
    assert len(session.calls) == 1


@pytest.mark.parametrize(
    ("code", "text"), [(6, "being published"), (7, "not available")]
)
def test_table_unavailable(code: int, text: str) -> None:
    """WDS status 6 and 7 raise TableUnavailableError."""
    payload = [
        {
            "status": "FAILED",
            "object": {"responseStatusCode": code, "productId": 18100004},
        }
    ]
    client, _ = _client({"getCubeMetadata": _Resp(200, payload)})
    with pytest.raises(TableUnavailableError, match=text) as info:
        client.metadata(18100004)
    assert info.value.code == code


def test_vector_failed() -> None:
    """An invalid vector is named in the error."""
    client, _ = _client(
        {"getDataFromVectorsAndLatestNPeriods": _ok("vector_failed.json")}
    )
    with pytest.raises(StatCanError, match=r"v2099999999: request failed"):
        client.latest(2099999999)


def test_many_failures_truncated() -> None:
    """At most ten failures are named."""
    payload = [
        {"status": "FAILED", "object": {"responseStatusCode": 4, "vectorId": i}}
        for i in range(1, 13)
    ]
    with pytest.raises(StatCanError, match=r"12 item\(s\).*and 2 more"):
        core._objects(payload, "x")


def test_failure_descriptions() -> None:
    """Failures without a vector name the table, or just the status."""
    assert core._failure(
        {"responseStatusCode": 2, "productId": 1, "coordinate": "1.1"}
    ) == ("table 1 1.1: invalid table and series combination")
    assert core._failure({"responseStatusCode": 99}) == "status 99"
    assert core._failure({}) == "failed"


def test_bad_answers() -> None:
    """Non-list and non-SUCCESS answers raise."""
    with pytest.raises(StatCanError, match="unexpected"):
        core._objects({"message": "x"}, "x")
    with pytest.raises(StatCanError, match="nope"):
        core._envelope({"status": "FAILED", "object": "nope"}, "x")
    with pytest.raises(StatCanError):
        core._envelope("text", "x")


def test_http_406_message() -> None:
    """A 406 with a JSON message raises StatCanError with it."""
    client, _ = _client(
        {"getSeriesInfoFromCubePidCoord": _Resp(406, _load("bad_coordinate_406.json"))}
    )
    with pytest.raises(StatCanError, match="not valid"):
        client.series_info_by_coordinate(18100004, "2.2")


def test_http_400_html_title() -> None:
    """An HTML error page is summarised by its title."""
    html = b"<html><head><title>HTTP Status 400 - Bad Request</title></head></html>"
    client, _ = _client(
        {"getDataFromVectorByReferencePeriodRange": _Resp(400, content=html)}
    )
    with pytest.raises(StatCanError, match="Bad Request"):
        client.get_data(CPI, "2026")


def test_not_json() -> None:
    """A 200 answer that is not JSON raises StatCanError."""
    client, _ = _client({"getCodeSets": _Resp(200, content=b"oops")})
    with pytest.raises(StatCanError, match="did not answer JSON: oops"):
        client.code_sets()


def test_message_of_odd_json() -> None:
    """A JSON error without a message field is shown as is."""
    assert core._message(cast("requests.Response", _Resp(500, [1, 2]))) == "[1, 2]"


def test_post_retries_5xx_and_transport(sleeps: list[float]) -> None:
    """POSTs retry 5xx and dropped connections, then succeed."""
    calls: list[int] = []

    def flaky(_body: Any) -> _Resp:
        calls.append(1)
        if len(calls) == 1:
            raise requests.ConnectionError
        if len(calls) == 2:
            return _Resp(503, {"message": "busy"}, headers={"Retry-After": "2"})
        return _ok("cube_metadata_18100004.json")

    client, _ = _client({"getCubeMetadata": flaky}, max_retries=3)
    client.metadata(18100004)
    assert len(calls) == 3
    assert 2.0 in sleeps


def test_post_gives_up() -> None:
    """Retries end with the last error."""

    def down(_body: Any) -> _Resp:
        raise requests.ConnectionError

    client, _ = _client({"getCubeMetadata": down}, max_retries=1)
    with pytest.raises(requests.ConnectionError):
        client.metadata(18100004)
    client, _ = _client(
        {"getCubeMetadata": _Resp(503, {"message": "down"})}, max_retries=1
    )
    with pytest.raises(StatCanError, match="HTTP 503"):
        client.metadata(18100004)


# --------------------------------------------------------------------------- #
# Changes
# --------------------------------------------------------------------------- #
def test_changed_tables() -> None:
    """The changed-table list is dated by the URL."""
    client, session = _client({"getChangedCubeList": _ok("changed_cube_list.json")})
    frame = client.changed_tables("2026-11-16")
    assert len(frame) > 3
    assert frame["table"].str.len().eq(8).all()
    assert session.calls[0][1].endswith("getChangedCubeList/2026-11-16")
    client.changed_tables()


def test_changed_tables_none() -> None:
    """A 404 'not found' is an empty list; other errors propagate."""
    client, _ = _client({"getChangedCubeList": _Resp(404, _load("not_found_404.json"))})
    assert client.changed_tables("2026-12-05").empty
    client, _ = _client({"getChangedCubeList": _Resp(500, {"message": "boom"})})
    with pytest.raises(StatCanError, match="500"):
        client.changed_tables("2026-12-05")


def test_changed_series() -> None:
    """The changed-series list parses; a 404 means none."""
    payload = [
        {
            "status": "SUCCESS",
            "object": {
                "responseStatusCode": 0,
                "vectorId": CPI,
                "productId": 18100004,
                "coordinate": "2.2.0.0.0.0.0.0.0.0",
                "releaseTime": "2026-11-16T08:30",
            },
        }
    ]
    client, _ = _client({"getChangedSeriesList": _Resp(200, payload)})
    frame = client.changed_series()
    assert frame.iloc[0][["vector", "table"]].tolist() == ["v41690973", "18100004"]
    client, _ = _client({})
    assert client.changed_series().empty
    client, _ = _client({"getChangedSeriesList": _Resp(500, {"message": "boom"})})
    with pytest.raises(StatCanError, match="500"):
        client.changed_series()


# --------------------------------------------------------------------------- #
# Full tables
# --------------------------------------------------------------------------- #
def _zip_bytes() -> bytes:
    """A small zip shaped like a full-table download."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("18100004.csv", "REF_DATE,VALUE\n2026-10,170.4\n")
        zf.writestr("18100004_MetaData.csv", "Cube Title\nCPI\n")
    return buffer.getvalue()


def _zip_routes() -> dict[str, Any]:
    """The URL answer and the zip itself."""
    return {
        "getFullTableDownloadCSV": _ok("full_table_csv.json"),
        "https://www150.statcan.gc.ca/n1/tbl/csv/18100004-eng.zip": _Resp(
            200, content=_zip_bytes()
        ),
    }


def test_download_table_memory_and_path(tmp_path: Path) -> None:
    """The zip goes to memory or to the given path, nowhere else."""
    client, session = _client(_zip_routes())
    assert (
        client.table_csv_url("18-10-0004-01")
        == "https://www150.statcan.gc.ca/n1/tbl/csv/18100004-eng.zip"
    )
    data = client.download_table(18100004)
    assert zipfile.ZipFile(io.BytesIO(data)).namelist() == [
        "18100004.csv",
        "18100004_MetaData.csv",
    ]
    out = client.download_table(18100004, tmp_path / "cpi.zip")
    assert out.read_bytes() == data
    assert session.calls[0][1].endswith("getFullTableDownloadCSV/18100004/en")


def test_download_table_errors() -> None:
    """Bad language, odd answers and HTTP errors raise."""
    client, _ = _client(
        {"getFullTableDownloadCSV": _Resp(200, {"status": "SUCCESS", "object": 5})}
    )
    with pytest.raises(ValueError, match="language"):
        client.table_csv_url(18100004, "de")
    with pytest.raises(StatCanError, match="unexpected"):
        client.table_csv_url(18100004)
    routes = _zip_routes()
    routes["https://www150.statcan.gc.ca/n1/tbl/csv/18100004-eng.zip"] = _Resp(
        404, content=b""
    )
    client, _ = _client(routes)
    with pytest.raises(StatCanError, match="HTTP 404"):
        client.download_table(18100004)


# --------------------------------------------------------------------------- #
# Export and incremental updates
# --------------------------------------------------------------------------- #
def _range_client() -> tuple[StatCan, _FakeSession]:
    """A client whose range answer is the CPI fixture."""
    return _client(
        {"getDataFromVectorByReferencePeriodRange": _ok("ref_period_range.json")}
    )


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("to_csv", ".csv"),
        ("to_excel", ".xlsx"),
        ("to_parquet", ".parquet"),
        ("to_json", ".json"),
    ],
)
def test_exports_write(tmp_path: Path, method: str, suffix: str) -> None:
    """Each writer fetches and writes a file."""
    client, _ = _range_client()
    out = getattr(client, method)(
        tmp_path / f"x{suffix}", CPI, start="2026-06", as_polars=True
    )
    assert out.exists()
    assert out.stat().st_size > 0


def test_update_csv_and_new_observations(tmp_path: Path) -> None:
    """The first run writes all; then only revised rows change."""
    path = tmp_path / "cpi.csv"
    client, _ = _range_client()
    first = client.update_csv(path, CPI, "2026-06", "2026-08")
    assert len(first) == 6
    again = client.update_csv(path, CPI, "2026-06", "2026-08")
    assert again.empty

    payload = copy.deepcopy(_load("ref_period_range.json"))
    payload[0]["object"]["vectorDataPoint"][0]["value"] = 999.9
    client, _ = _client(
        {"getDataFromVectorByReferencePeriodRange": _Resp(200, payload)}
    )
    new = client.new_observations(path, CPI, "2026-06", "2026-08", as_polars=True)
    assert new["value"].tolist() == [999.9]
    changed = client.update_csv(path, CPI, "2026-06", "2026-08")
    assert changed["value"].tolist() == [999.9]
    stored = pd.read_csv(path)
    assert len(stored) == 6
    assert 999.9 in stored["value"].tolist()


def test_update_csv_nothing_fetched(tmp_path: Path) -> None:
    """No data and no file: nothing is written."""
    client, _ = _client({"getDataFromVectorByReferencePeriodRange": _Resp(200, [])})
    path = tmp_path / "none.csv"
    assert client.update_csv(path, CPI, "2026").empty
    assert not path.exists()


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _FakeSession:
    """Make the CLI use a fake session, writing bare names under tmp_path."""
    routes = {
        "getAllCubesListLite": _ok("cubes_list_lite.json"),
        "getCubeMetadata": _ok("cube_metadata_18100004.json"),
        "getDataFromVectorsAndLatestNPeriods": _ok("latest_n_lfs.json"),
        "getDataFromCubePidCoordAndLatestNPeriods": _ok("coord_latest_n.json"),
        "getDataFromVectorByReferencePeriodRange": _ok("ref_period_range.json"),
        "getBulkVectorDataByRange": _ok("bulk_by_release.json"),
        "getChangedCubeList": _ok("changed_cube_list.json"),
        **_zip_routes(),
    }
    session = _FakeSession({**_base_routes(), **routes})
    real = StatCan

    def fake() -> StatCan:
        return real(session=cast("requests.Session", session))

    monkeypatch.setattr(core, "StatCan", fake)
    monkeypatch.chdir(tmp_path)
    core._keep_text()
    return session


def _run(*args: str) -> Any:
    """Drive the CLI through Fire."""
    return fire.Fire(core._Cli, command=list(args))


def test_cli_commands(cli: _FakeSession, tmp_path: Path) -> None:
    """Every command returns text or writes a file."""
    assert "18-10-0004-01" in _run("tables", "--search", "consumer price")
    assert "Geography" in _run("dimensions", "18-10-0004-01")
    assert "Persons" in _run("series-info", "v2062811,v41690973")
    assert "21124.0" in _run("latest", "v2062811", "--periods", "3")
    assert "170.4" in _run("coordinate", "18100004", "2.2", "--periods", "2")
    assert "168.5" in _run("data", "v41690973", "2026-06", "2026-08")
    assert "170.3" in _run("released", "v41690973", "2026-10-01", "--tidy=True")
    assert "Wrote" in _run("changed-tables", "2026-11-16", "--out", "changed.csv")
    assert (tmp_path / "outputs" / "changed.csv").exists()
    assert "units" in _run("code-set", "scalar")
    assert "Wrote" in _run("download-table", "18100004")
    assert (tmp_path / "outputs" / "18100004-en.zip").exists()
    assert "6 new/revised" in _run(
        "update-csv", "cpi.csv", "v41690973", "2026-06", "2026-08", "--scale=True"
    )
    assert "Wrote" in _run("tables", "--out", "tables.json")


def test_cli_changed_series(cli: _FakeSession) -> None:
    """The changed-series command prints an empty list on 404."""
    assert "vector" in _run("changed-series")


def test_main_exit_code(
    monkeypatch: pytest.MonkeyPatch,
    cli: _FakeSession,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An expected error prints a message and exits 1."""
    monkeypatch.setattr("sys.argv", ["statcan", "latest", "notavector"])
    with pytest.raises(SystemExit) as info:
        core.main()
    assert info.value.code == 1
    assert "Error: Not a vector" in capsys.readouterr().err


def test_main_success(
    monkeypatch: pytest.MonkeyPatch,
    cli: _FakeSession,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A bare --tidy flag before a positional argument still works."""
    monkeypatch.setattr("sys.argv", ["statcan", "latest", "--tidy", "v2062811"])
    core.main()
    assert "Persons in thousands" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# Live
# --------------------------------------------------------------------------- #
@pytest.mark.live
def test_live_smoke() -> None:
    """The real WDS answers a small request (a few requests, well under 25/s)."""
    client = StatCan()
    frame = client.latest("v41690973", periods=2)
    assert len(frame) == 2
    assert frame["table"].iloc[0] == "18100004"
    assert frame["unit"].iloc[0] == "2002=100"
    assert frame["value"].notna().all()
