"""
This module tests :mod:`pystatcan.client`, on trimmed real WDS answers.

No test calls the network: a fake session serves the fixtures by WDS method.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import copy  # For changing copies of fixtures
import datetime as dt  # For a release time with a zone
import errno  # For the error of a refused folder
import io  # For reading the downloaded zip
import logging  # For the DEBUG level caplog captures
import os  # For the operating system, and for refusing a folder
import subprocess  # ruff: ignore[suspicious-subprocess-import] - for asking Windows for the rights of a file
import zipfile  # For checking the downloaded zip
from pathlib import Path  # For the download and export paths
from typing import Any  # For untyped request bodies

import pandas as pd  # For timestamps, missing values and reading CSVs
import pytest  # For parametrize, raises, approx and caplog
import requests  # For the connection error a dropped request raises
from wrapkit.http import RateLimitError  # For the rate-limit error
from wrapkit.incremental import SchemaChangeError  # For the shape-change error
from wrapkit.testing import (
    FakeResponse as WrapkitResponse,  # For wrapkit's canned response
)
from wrapkit.testing import FakeSession as WrapkitSession  # For wrapkit's fake session

from fakes import (
    CPI,  # For the CPI vector
    LFS,  # For the LFS vector
    ZIP_URL,  # For the URL of the zip
    BrokenResponse,  # For a download that breaks off
    FakeResponse,  # For canned responses
    FakeSession,  # For the fake session's type
    called_methods,  # For the WDS methods called
    load_fixture,  # For loading fixtures
    make_client,  # For a client on a fake session
    ok_answer,  # For 200 answers
    range_client,  # For a client answering a range
    zip_bytes,  # For the zip a download returns
    zip_routes,  # For the download routes
)
from pystatcan import (
    ReleaseWindowError,  # For the release-window error
    StatCan,  # For the client under test
    StatCanError,  # For the base error
    TableUnavailableError,  # For the unavailable-table error
    answers,  # For the answer helpers
    frames,  # For the data-point columns
)
from pystatcan.client import BASE_URL  # For the WDS base URL


def test_repr_and_default_session() -> None:
    """This function checks that a default client builds its own session with the User-Agent."""
    client = StatCan()
    assert "StatCan(" in repr(client)
    assert "pystatcan-client" in str(client.session.headers["User-Agent"])
    assert (
        repr(StatCan(timeout=5, batch_size=20)) == "StatCan(timeout=5, batch_size=20)"
    )


def test_callers_session_keeps_its_user_agent() -> None:
    """This function checks that a caller's session with its own User-Agent keeps it (force_user_agent off)."""
    session = WrapkitSession(WrapkitResponse(json={"status": "SUCCESS", "object": {}}))
    session.headers["User-Agent"] = "my-app/1.0"
    StatCan(session=session).code_sets()
    ((_, url, kwargs),) = session.calls
    assert url == f"{BASE_URL}getCodeSets"
    assert "headers" not in kwargs


def test_session_without_user_agent_gets_the_clients() -> None:
    """This function checks that a session with requests' own User-Agent sends the client's."""
    session = WrapkitSession(WrapkitResponse(json={"status": "SUCCESS", "object": {}}))
    sc = StatCan(session=session)
    sc.code_sets()
    ((_, _, kwargs),) = session.calls
    assert kwargs["headers"]["User-Agent"] == sc.user_agent


def test_only_the_answers_are_logged(caplog: pytest.LogCaptureFixture) -> None:
    """This function checks that no request line is logged: wrapkit's DEBUG answer line names each GET and POST."""
    client, _ = make_client(
        {"getCubeMetadata": ok_answer("cube_metadata_18100004.json")}
    )
    with caplog.at_level(logging.DEBUG, logger="pystatcan"):
        client.metadata(18100004)
    messages = [r.getMessage() for r in caplog.records]
    assert messages
    assert all(m.startswith("HTTP 200 for ") for m in messages)
    assert any(
        m.startswith("HTTP 200 for metadata of table 18100004 in ") for m in messages
    )


def test_own_session_is_closed() -> None:
    """This function checks that a session the client created is closed with it; a caller's is left open."""
    closed: list[bool] = []
    sc = StatCan()
    sc.session.close = lambda: closed.append(True)  # type: ignore[method-assign]
    with sc:
        pass
    assert closed == [True]
    session = WrapkitSession()
    with StatCan(session=session):
        pass
    assert not session.closed


def test_rate_limit_enforced() -> None:
    """This function checks that a faster rate than 25 a second is refused; slower is fine."""
    with pytest.raises(RateLimitError):
        StatCan(requests_per_second=50)
    assert StatCan(requests_per_second=5)._throttle.interval == pytest.approx(0.2)
    assert StatCan()._throttle.interval == pytest.approx(0.04)


@pytest.mark.parametrize("size", [0, 101])
def test_batch_size_bounds(size: int) -> None:
    """This function checks that batch_size must be within 1..VECTORS_PER_REQUEST."""
    with pytest.raises(ValueError, match="batch_size"):
        StatCan(batch_size=size)


# --------------------------------------------------------------------------- #
# Code sets and tables
# --------------------------------------------------------------------------- #
def test_code_sets_memoized() -> None:
    """This function checks that code sets are fetched once per client."""
    client, session = make_client({})
    sets = client.code_sets()
    assert {"scalar", "status", "symbol", "uom"} <= set(sets)
    assert client.code_set("scalar").shape[0] == 10
    with pytest.raises(ValueError, match="No code set"):
        client.code_set("nope")
    assert called_methods(session) == ["getCodeSets"]


def test_tables_and_search() -> None:
    """This function checks that the table list is labelled and searchable by words or number."""
    client, session = make_client(
        {"getAllCubesListLite": ok_answer("cubes_list_lite.json")}
    )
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
    assert called_methods(session).count("getAllCubesListLite") == 1


def test_tables_dates_and_release_time_are_eastern() -> None:
    """This function checks that the list's UTC instants become dates and Eastern release times."""
    payload = copy.deepcopy(load_fixture("cubes_list_lite.json"))[1:3]
    # Toronto was 5 h 17 min 32 s behind UTC before 1895.
    payload[1]["cubeStartDate"] = "1871-01-01T05:00:00Z"
    client, _ = make_client({"getAllCubesListLite": FakeResponse(200, payload)})
    frame = client.tables()
    lfs, old = frame.iloc[0], frame.iloc[1]
    assert lfs["start"] == pd.Timestamp("1976-01-01")
    assert lfs["end"] == pd.Timestamp("2026-11-01")
    assert lfs["release_time"] == pd.Timestamp("2026-12-04 08:30")
    assert old["start"] == pd.Timestamp("1871-01-01")


def test_tables_empty() -> None:
    """This function checks that an empty list gives an empty frame."""
    client, _ = make_client({"getAllCubesListLite": FakeResponse(200, [])})
    assert client.tables().empty


def test_metadata_and_dimensions() -> None:
    """This function checks that metadata is memoized and dimensions flatten to one row per member."""
    client, session = make_client(
        {"getCubeMetadata": ok_answer("cube_metadata_18100004.json")}
    )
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
    assert called_methods(session).count("getCubeMetadata") == 1
    assert session.calls[0][2] == [{"productId": 18100004}]


def test_metadata_failure_named() -> None:
    """This function checks that a failed item in a list answer raises, naming it."""
    client, _ = make_client({"getCubeMetadata": ok_answer("cube_not_available.json")})
    with pytest.raises(StatCanError, match="CUBE_NOT_AVAILABLE"):
        client.metadata(99999999)


# --------------------------------------------------------------------------- #
# Series information
# --------------------------------------------------------------------------- #
def test_series_info() -> None:
    """This function checks that series information is labelled from the code sets and memoized."""
    client, session = make_client({})
    info = client.series_info("v2062811, v41690973")
    lfs = info[info["vector"] == "v2062811"].iloc[0]
    assert lfs["table"] == "14100287"
    assert lfs["scalar_factor"] == "thousands"
    assert lfs["unit"] == "Persons in thousands"
    assert lfs["title"].startswith("Canada;Employment")
    client.series_info(CPI)
    assert called_methods(session).count("getSeriesInfoFromVector") == 1


def test_series_info_by_coordinate() -> None:
    """This function checks that coordinates are padded and sent with the table."""
    client, session = make_client(
        {"getSeriesInfoFromCubePidCoord": ok_answer("series_info_coord.json")}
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
    """This function checks that latest periods come back one row per vector and period, labelled."""
    client, session = make_client(
        {"getDataFromVectorsAndLatestNPeriods": ok_answer("latest_n_lfs.json")}
    )
    frame = client.latest("v2062811", periods=3)
    assert list(frame.columns) == frames._DATA_COLUMNS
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
    """This function checks that scaling multiplies out the factor; tidy names the factor in the unit."""
    client, _ = make_client(
        {"getDataFromVectorsAndLatestNPeriods": ok_answer("latest_n_lfs.json")}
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
    payload = copy.deepcopy(load_fixture("series_info_vectors.json"))
    payload[0]["object"]["memberUomCode"] = 17
    client, _ = make_client(
        {
            "getDataFromVectorsAndLatestNPeriods": ok_answer("latest_n_lfs.json"),
            "getSeriesInfoFromVector": FakeResponse(200, payload),
        }
    )
    assert client.latest(LFS, 3, tidy=True)["unit"].iloc[0] == "2002=100 (thousands)"


def test_latest_without_labels() -> None:
    """This function checks that labels=False skips the series information request."""
    client, session = make_client(
        {"getDataFromVectorsAndLatestNPeriods": ok_answer("latest_n_cpi.json")}
    )
    frame = client.latest([CPI, "v41690914"], 3, labels=False)
    assert frame["vector"].unique().tolist() == ["v41690914", "v41690973"]
    assert frame["title"].isna().all()
    assert "getSeriesInfoFromVector" not in called_methods(session)


def test_latest_batches() -> None:
    """This function checks that long vector lists are split by batch_size."""
    client, session = make_client(
        {"getDataFromVectorsAndLatestNPeriods": ok_answer("latest_n_cpi.json")},
        batch_size=1,
    )
    client.latest([CPI, 41690914], labels=False)
    assert called_methods(session).count("getDataFromVectorsAndLatestNPeriods") == 2


def test_status_symbol_and_suppression() -> None:
    """This function checks that status, symbol and security codes map to their published signs."""
    payload = copy.deepcopy(load_fixture("latest_n_lfs.json"))
    points = payload[0]["object"]["vectorDataPoint"]
    points[0].update(statusCode=7, symbolCode=1)
    points[1].update(securityLevelCode=1, value=None, statusCode=1)
    client, _ = make_client(
        {"getDataFromVectorsAndLatestNPeriods": FakeResponse(200, payload)}
    )
    frame = client.latest(LFS, 3)
    assert frame["status"].tolist()[:2] == ["E", ".."]
    assert frame["symbol"].iloc[0] == "p"
    assert frame["suppressed"].tolist() == [False, True, False]
    assert pd.isna(frame["value"].iloc[1])


def test_latest_by_coordinate() -> None:
    """This function checks that coordinate data uses the table and padded coordinates."""
    client, session = make_client(
        {"getDataFromCubePidCoordAndLatestNPeriods": ok_answer("coord_latest_n.json")}
    )
    frame = client.latest_by_coordinate(18100004, "2.2", periods=2)
    assert frame["value"].tolist() == [170.0, 170.4]
    assert frame["unit"].tolist() == ["2002=100", "2002=100"]
    body = session.calls[0][2]
    assert body == [
        {"productId": 18100004, "coordinate": "2.2.0.0.0.0.0.0.0.0", "latestN": 2}
    ]


def _no_vector_client(**kwargs: Any) -> tuple[StatCan, FakeSession]:
    """This function returns a client on a made-up WDS whose series all have vector 0."""

    def series(query: dict[str, Any]) -> dict[str, Any]:
        """This function names a made-up series after its table and coordinate."""
        return {
            "responseStatusCode": 0,
            "productId": query["productId"],
            "coordinate": query["coordinate"],
            "vectorId": 0,
            "frequencyCode": 18,
            "scalarFactorCode": 0,
        }

    def data(body: list[dict[str, Any]]) -> FakeResponse:
        """This function answers two data points per series, the member id as value."""
        points = [{"refPer": "2016-01-01"}, {"refPer": "2021-01-01"}]
        return FakeResponse(
            200,
            [
                {
                    "status": "SUCCESS",
                    "object": {
                        **series(q),
                        "vectorDataPoint": [
                            {**p, "value": int(q["coordinate"].split(".")[0])}
                            for p in points
                        ],
                    },
                }
                for q in body
            ],
        )

    def info(body: list[dict[str, Any]]) -> FakeResponse:
        """This function answers a title naming the table and member."""
        return FakeResponse(
            200,
            [
                {
                    "status": "SUCCESS",
                    "object": {
                        **series(q),
                        "SeriesTitleEn": f"{q['productId']}/{q['coordinate'][:-16]}",
                        "memberUomCode": 17,
                    },
                }
                for q in body
            ],
        )

    return make_client(
        {
            "getDataFromCubePidCoordAndLatestNPeriods": data,
            "getSeriesInfoFromCubePidCoord": info,
            "getSeriesInfoFromVector": ok_answer("vector_failed.json"),
        },
        **kwargs,
    )


@pytest.mark.parametrize("ask_info_first", [False, True])
def test_latest_by_coordinate_without_vectors(*, ask_info_first: bool) -> None:
    """This function checks that series without a vector keep their own title, unit and place."""
    client, session = _no_vector_client(batch_size=2)
    coordinates = "10.1,2.1,1.1"
    if ask_info_first:
        info = client.series_info_by_coordinate(98100001, coordinates)
        assert info["vector"].isna().all()
        assert info["title"].tolist() == [
            "98100001/10.1",
            "98100001/2.1",
            "98100001/1.1",
        ]
    frame = client.latest_by_coordinate(98100001, coordinates, periods=2)
    assert frame["vector"].isna().all()
    assert frame["title"].tolist() == [
        "98100001/1.1",
        "98100001/1.1",
        "98100001/2.1",
        "98100001/2.1",
        "98100001/10.1",
        "98100001/10.1",
    ]
    assert frame["value"].tolist() == [1, 1, 2, 2, 10, 10]
    assert frame["date"].dt.year.tolist() == [2016, 2021] * 3
    assert set(frame["unit"]) == {"2002=100"}
    # Two batches of information, asked once.
    client.latest_by_coordinate(98100001, coordinates)
    assert called_methods(session).count("getSeriesInfoFromCubePidCoord") == 2
    assert "getSeriesInfoFromVector" not in called_methods(session)


def test_series_without_vectors_are_kept_apart_by_table() -> None:
    """This function checks that the same coordinate of two tables gets each table's title."""
    client, _ = _no_vector_client()
    for table in (98100001, 98100002):
        frame = client.latest_by_coordinate(table, "1.1", tidy=True)
        assert frame["title"].tolist() == [f"{table}/1.1"] * 2


def test_get_data() -> None:
    """This function checks that a reference-period range is a GET with whole-period bounds."""
    client, session = make_client(
        {"getDataFromVectorByReferencePeriodRange": ok_answer("ref_period_range.json")}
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
    """This function checks that as_polars returns a polars DataFrame."""
    client, _ = make_client(
        {"getDataFromVectorByReferencePeriodRange": ok_answer("ref_period_range.json")}
    )
    frame = client.get_data(CPI, "2026-06", as_polars=True)
    assert type(frame).__module__.startswith("polars")
    assert len(frame) == 6


def test_released() -> None:
    """This function checks that a release range is a POST with time bounds."""
    client, session = make_client(
        {"getBulkVectorDataByRange": ok_answer("bulk_by_release.json")}
    )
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


@pytest.mark.parametrize("end", ["2026-08-01", "20260801", "2026/8/1", "1 Aug 2026"])
def test_get_data_end_is_that_day_in_every_spelling(end: str) -> None:
    """This function checks that an end on the first of a month asks for that month's figure."""
    client, session = range_client()
    client.get_data(CPI, end, end)
    params = session.calls[0][2]
    assert params["startRefPeriod"] == "2026-08-01"
    assert params["endReferencePeriod"] == "2026-08-01"


def test_get_data_refuses_an_unclear_date() -> None:
    """This function checks that a date that can be read in two ways is refused before any request."""
    client, session = range_client()
    with pytest.raises(ValueError, match="2026-09-01"):
        client.get_data(CPI, "2026-01", "01/09/2026")
    with pytest.raises(ValueError, match="2026-09-01"):
        client.get_data(CPI, "01/09/2026")
    assert not session.calls


def test_released_bounds_with_a_zone_and_at_midnight() -> None:
    """This function checks that a UTC start is sent in Eastern time and a midnight timestamp ends with its day."""
    client, session = make_client(
        {"getBulkVectorDataByRange": ok_answer("bulk_by_release.json")}
    )
    since = dt.datetime(2026, 9, 14, 12, 0, tzinfo=dt.UTC)
    client.released(CPI, since, pd.Timestamp("2026-09-30"))
    body = session.calls[0][2]
    assert body["startDataPointReleaseDate"] == "2026-09-14T08:00"
    assert body["endDataPointReleaseDate"] == "2026-09-30T23:59"


def _spanned_payload() -> Any:
    """This function returns the range fixture with every point's period ending a year after its start."""
    payload = copy.deepcopy(load_fixture("ref_period_range.json"))
    for item in payload:
        points = item["object"]["vectorDataPoint"]
        for year, point in enumerate(points, start=2021):
            point.update(
                refPer=f"{year}-01-01", refPer2=f"{year + 1}-01-01", frequencyCode=12
            )
    return payload


@pytest.mark.parametrize("tidy", [False, True])
def test_periods_that_span_years_are_reported(
    caplog: pytest.LogCaptureFixture, *, tidy: bool
) -> None:
    """This function checks that a fiscal or school year is reported by name, and the columns stay as they were."""
    client, _ = make_client(
        {
            "getDataFromVectorByReferencePeriodRange": FakeResponse(
                200, _spanned_payload()
            )
        }
    )
    with caplog.at_level(logging.WARNING, logger="pystatcan"):
        frame = client.get_data("v41690973, v41690914", "2021", tidy=tidy)
    (message,) = [r.getMessage() for r in caplog.records]
    assert "2 series" in message
    assert "v41690973 (2023/2024)" in message
    assert "first year only" in message
    plain, _ = range_client()
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="pystatcan"):
        ordinary = plain.get_data("v41690973, v41690914", "2026-06", tidy=tidy)
    assert not caplog.records
    assert list(frame.columns) == list(ordinary.columns)


def test_periods_that_span_years_are_reported_ten_at_a_time(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """This function checks that the message names ten series and counts the others."""
    one = _spanned_payload()[0]
    payload = []
    for vector in range(1, 13):
        item = copy.deepcopy(one)
        item["object"]["vectorId"] = vector
        payload.append(item)
    client, _ = make_client(
        {"getDataFromVectorByReferencePeriodRange": FakeResponse(200, payload)}
    )
    with caplog.at_level(logging.WARNING, logger="pystatcan"):
        client.get_data(list(range(1, 13)), "2021", labels=False)
    (message,) = [r.getMessage() for r in caplog.records]
    assert message.startswith("12 series")
    assert message.endswith("v10 (2023/2024) and 2 more")


def test_update_csv_keeps_one_row_per_spanned_period(tmp_path: Path) -> None:
    """This function checks that a stored file of fiscal years goes on: no second row for a period."""
    path = tmp_path / "fiscal.csv"
    payload = _spanned_payload()
    client, _ = make_client(
        {"getDataFromVectorByReferencePeriodRange": FakeResponse(200, payload)}
    )
    client.update_csv(path, "v41690973, v41690914", "2021")
    before = path.read_bytes()
    assert client.update_csv(path, "v41690973, v41690914", "2021").empty
    assert path.read_bytes() == before
    payload[0]["object"]["vectorDataPoint"][-1]["value"] = 999.9
    client, _ = make_client(
        {"getDataFromVectorByReferencePeriodRange": FakeResponse(200, payload)}
    )
    assert len(client.update_csv(path, "v41690973, v41690914", "2021")) == 1
    stored = pd.read_csv(path)
    assert len(stored) == 6
    assert not stored.duplicated(["vector", "date"]).any()


def test_empty_data() -> None:
    """This function checks that no data points give an empty frame with the columns."""
    client, _ = make_client(
        {"getDataFromVectorsAndLatestNPeriods": FakeResponse(200, [])}
    )
    frame = client.latest(CPI)
    assert frame.empty
    assert list(frame.columns) == frames._DATA_COLUMNS
    assert client.latest(CPI, tidy=True).empty


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
def test_release_window_409() -> None:
    """This function checks that HTTP 409 raises ReleaseWindowError at once, explaining the window."""
    client, session = make_client(
        {
            "getChangedSeriesList": FakeResponse(
                409, load_fixture("not_released_409.json")
            )
        },
        max_retries=3,
    )
    with pytest.raises(
        ReleaseWindowError,
        match=r"08:30 Eastern.*not released yet|not released yet.*08:30",
    ):
        client.changed_series()
    assert len(session.calls) == 1


def test_release_window_409_post() -> None:
    """This function checks that a POST answered 409 is not retried either."""
    client, session = make_client(
        {"getCubeMetadata": FakeResponse(409, {"message": "locked"})}, max_retries=3
    )
    with pytest.raises(ReleaseWindowError):
        client.metadata(18100004)
    assert len(session.calls) == 1


@pytest.mark.parametrize(
    ("code", "text"), [(6, "being published"), (7, "not available")]
)
def test_table_unavailable(code: int, text: str) -> None:
    """This function checks that WDS status 6 and 7 raise TableUnavailableError."""
    payload = [
        {
            "status": "FAILED",
            "object": {"responseStatusCode": code, "productId": 18100004},
        }
    ]
    client, _ = make_client({"getCubeMetadata": FakeResponse(200, payload)})
    with pytest.raises(TableUnavailableError, match=text) as info:
        client.metadata(18100004)
    assert info.value.code == code


def test_vector_failed() -> None:
    """This function checks that an invalid vector is named in the error."""
    client, _ = make_client(
        {"getDataFromVectorsAndLatestNPeriods": ok_answer("vector_failed.json")}
    )
    with pytest.raises(StatCanError, match=r"v2099999999: request failed"):
        client.latest(2099999999)


def test_many_failures_truncated() -> None:
    """This function checks that at most ten failures are named."""
    payload = [
        {"status": "FAILED", "object": {"responseStatusCode": 4, "vectorId": i}}
        for i in range(1, 13)
    ]
    with pytest.raises(StatCanError, match=r"12 item\(s\).*and 2 more"):
        answers._objects(payload, "x")


def test_http_406_message() -> None:
    """This function checks that a 406 with a JSON message raises StatCanError with it."""
    client, _ = make_client(
        {
            "getSeriesInfoFromCubePidCoord": FakeResponse(
                406, load_fixture("bad_coordinate_406.json")
            )
        }
    )
    with pytest.raises(StatCanError, match="not valid"):
        client.series_info_by_coordinate(18100004, "2.2")


def test_http_400_html_title() -> None:
    """This function checks that an HTML error page is summarised by its title."""
    html = b"<html><head><title>HTTP Status 400 - Bad Request</title></head></html>"
    client, _ = make_client(
        {"getDataFromVectorByReferencePeriodRange": FakeResponse(400, content=html)}
    )
    with pytest.raises(StatCanError, match="Bad Request"):
        client.get_data(CPI, "2026")


def test_not_json() -> None:
    """This function checks that a 200 answer that is not JSON raises StatCanError."""
    client, _ = make_client({"getCodeSets": FakeResponse(200, content=b"oops")})
    with pytest.raises(StatCanError, match="did not answer JSON: oops"):
        client.code_sets()


def test_post_retries_5xx_and_transport(sleeps: list[float]) -> None:
    """This function checks that POSTs retry 5xx and dropped connections, then succeed."""
    calls: list[int] = []

    def flaky(_body: Any) -> FakeResponse:
        calls.append(1)
        if len(calls) == 1:
            raise requests.ConnectionError
        if len(calls) == 2:
            return FakeResponse(503, {"message": "busy"}, headers={"Retry-After": "2"})
        return ok_answer("cube_metadata_18100004.json")

    client, _ = make_client({"getCubeMetadata": flaky}, max_retries=3)
    client.metadata(18100004)
    assert len(calls) == 3
    assert 2.0 in sleeps


def test_post_gives_up() -> None:
    """This function checks that retries end with the last error."""

    def down(_body: Any) -> FakeResponse:
        raise requests.ConnectionError

    client, _ = make_client({"getCubeMetadata": down}, max_retries=1)
    with pytest.raises(requests.ConnectionError) as excinfo:
        client.metadata(18100004)
    assert excinfo.value.__cause__ is None
    client, _ = make_client(
        {"getCubeMetadata": FakeResponse(503, {"message": "down"})}, max_retries=1
    )
    with pytest.raises(StatCanError, match="HTTP 503"):
        client.metadata(18100004)


# --------------------------------------------------------------------------- #
# Changes
# --------------------------------------------------------------------------- #
def test_changed_tables() -> None:
    """This function checks that the changed-table list is dated by the URL."""
    client, session = make_client(
        {"getChangedCubeList": ok_answer("changed_cube_list.json")}
    )
    frame = client.changed_tables("2026-11-16")
    assert len(frame) > 3
    assert frame["table"].str.len().eq(8).all()
    assert session.calls[0][1].endswith("getChangedCubeList/2026-11-16")
    client.changed_tables()


def test_changed_tables_none() -> None:
    """This function checks that a 404 'not found' is an empty list; other errors propagate."""
    client, _ = make_client(
        {"getChangedCubeList": FakeResponse(404, load_fixture("not_found_404.json"))}
    )
    assert client.changed_tables("2026-12-05").empty
    client, _ = make_client(
        {"getChangedCubeList": FakeResponse(500, {"message": "boom"})}
    )
    with pytest.raises(StatCanError, match="500"):
        client.changed_tables("2026-12-05")


def test_changed_series() -> None:
    """
    This function checks that the changed-series list parses; a 404 means none.

    The payload is made up after the shape other public clients report of real
    answers; ``test_answers.py`` covers the other two shapes.
    """
    series = {
        "responseStatusCode": 0,
        "vectorId": CPI,
        "productId": 18100004,
        "coordinate": "2.2.0.0.0.0.0.0.0.0",
        "releaseTime": "2026-11-16T08:30",
    }
    payload = {"status": "SUCCESS", "object": [series, {**series, "vectorId": 0}]}
    client, _ = make_client({"getChangedSeriesList": FakeResponse(200, payload)})
    frame = client.changed_series()
    assert frame.iloc[0][["vector", "table"]].tolist() == ["v41690973", "18100004"]
    assert frame["release_time"].eq(pd.Timestamp("2026-11-16 08:30")).all()
    assert frame["vector"].isna().tolist() == [False, True]
    client, _ = make_client({})
    assert client.changed_series().empty
    client, _ = make_client(
        {"getChangedSeriesList": FakeResponse(500, {"message": "boom"})}
    )
    with pytest.raises(StatCanError, match="500"):
        client.changed_series()


def test_download_table_memory_and_path(tmp_path: Path) -> None:
    """This function checks that the zip goes to memory or to the given path, nowhere else."""
    client, session = make_client(zip_routes())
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
    """This function checks that bad language, odd answers and HTTP errors raise."""
    client, _ = make_client(
        {
            "getFullTableDownloadCSV": FakeResponse(
                200, {"status": "SUCCESS", "object": 5}
            )
        }
    )
    with pytest.raises(ValueError, match="language"):
        client.table_csv_url(18100004, "de")
    with pytest.raises(StatCanError, match="unexpected"):
        client.table_csv_url(18100004)
    routes = zip_routes()
    routes["https://www150.statcan.gc.ca/n1/tbl/csv/18100004-eng.zip"] = FakeResponse(
        404, content=b""
    )
    client, _ = make_client(routes)
    with pytest.raises(StatCanError, match="HTTP 404"):
        client.download_table(18100004)


def _good_zip(tmp_path: Path) -> tuple[Path, bytes]:
    """This function writes an earlier good zip, which a failed download must leave alone."""
    path = tmp_path / "cpi.zip"
    path.write_bytes(zip_bytes())
    return path, path.read_bytes()


def test_download_to_a_file_is_repeated_when_the_connection_drops(
    tmp_path: Path,
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """This function checks that a body that breaks off is asked for again, after a wait, and replaces the file whole."""
    monkeypatch.setattr("pystatcan.client.time.sleep", sleeps.append)
    path = tmp_path / "cpi.zip"
    path.write_bytes(b"the earlier file")
    broken = BrokenResponse(200, content=zip_bytes())
    client, session = make_client(
        zip_routes(broken, FakeResponse(200, content=zip_bytes())), max_retries=2
    )
    with caplog.at_level(logging.WARNING, logger="pystatcan"):
        assert client.download_table(18100004, path) == path
    assert path.read_bytes() == zip_bytes()
    assert [url for _, url, _ in session.calls].count(ZIP_URL) == 2
    assert broken.closed
    assert any(wait > 0 for wait in sleeps)
    assert "Retrying GET download of table 18100004" in caplog.text
    assert [p.name for p in tmp_path.iterdir()] == ["cpi.zip"]


@pytest.mark.parametrize("busy", [0, 1, 2])
def test_download_to_a_file_keeps_to_the_retries_and_the_earlier_file(
    tmp_path: Path, sleeps: list[float], monkeypatch: pytest.MonkeyPatch, busy: int
) -> None:
    """This function checks that busy answers and broken bodies share max_retries, and the earlier file stays."""
    monkeypatch.setattr("pystatcan.client.time.sleep", sleeps.append)
    path, before = _good_zip(tmp_path)
    answers_given: list[FakeResponse] = [FakeResponse(503, {"message": "busy"})] * busy
    client, session = make_client(
        zip_routes(*answers_given, BrokenResponse(200, content=zip_bytes())),
        max_retries=2,
    )
    with pytest.raises(requests.exceptions.ChunkedEncodingError):
        client.download_table(18100004, path)
    assert [url for _, url, _ in session.calls].count(ZIP_URL) == 3
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["cpi.zip"]


@pytest.mark.skipif(os.name != "nt", reason="icacls is a Windows program")
def test_download_to_a_file_has_the_rights_of_its_folder(tmp_path: Path) -> None:
    """This function checks that on Windows a download can be opened by whoever may open a file written directly in the folder."""
    icacls = Path(os.environ["SYSTEMROOT"]) / "System32" / "icacls.exe"

    def rights(name: str, *change: str) -> bytes:
        """This function returns the rights of a file or folder, or changes them."""
        done = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true] - a fixed Windows program
            [icacls, name, *change], cwd=tmp_path, capture_output=True, check=True
        )
        return done.stdout.replace(name.encode(), b"")

    # pytest's own folder is private: let every user read what is put in this one.
    folder = tmp_path / "shared"
    folder.mkdir()
    rights("shared", "/grant", "*S-1-5-32-545:(OI)(CI)R")
    (folder / "direct.zip").write_bytes(zip_bytes())
    client, _ = make_client(zip_routes())
    client.download_table(18100004, folder / "loaded.zip")
    assert rights("shared/loaded.zip") == rights("shared/direct.zip")


def test_download_to_a_file_stops_when_no_folder_may_be_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that a refused folder raises at once and leaves the earlier file."""
    path, before = _good_zip(tmp_path)
    asked: list[object] = []

    def refuse(folder: object, *_: object) -> None:
        """This function refuses the first folder, and fails the test on a second."""
        asked.append(folder)
        assert len(asked) == 1, "a refused folder was asked for again"
        raise PermissionError(errno.EACCES, "Access is denied", str(folder))

    client, _ = make_client(zip_routes())
    monkeypatch.setattr(os, "mkdir", refuse)
    with pytest.raises(PermissionError, match="Access is denied"):
        client.download_table(18100004, path)
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["cpi.zip"]


@pytest.mark.parametrize(
    "content", [b"<html>maintenance</html>", zip_bytes()[:150], b""]
)
def test_download_to_a_file_refuses_what_is_not_a_whole_zip(
    tmp_path: Path, content: bytes
) -> None:
    """This function checks that a page or a cut zip answered with status 200 leaves the earlier file."""
    path, before = _good_zip(tmp_path)
    client, _ = make_client(zip_routes(FakeResponse(200, content=content)))
    with pytest.raises(StatCanError, match="not a whole zip"):
        client.download_table(18100004, path)
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["cpi.zip"]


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
    """This function checks that each writer fetches and writes a file."""
    client, _ = range_client()
    out = getattr(client, method)(
        tmp_path / f"x{suffix}", CPI, start="2026-06", as_polars=True
    )
    assert out.exists()
    assert out.stat().st_size > 0


def test_update_csv_and_new_observations(tmp_path: Path) -> None:
    """This function checks that the first run writes all; then only revised rows change."""
    path = tmp_path / "cpi.csv"
    client, _ = range_client()
    first = client.update_csv(path, CPI, "2026-06", "2026-08")
    assert len(first) == 6
    again = client.update_csv(path, CPI, "2026-06", "2026-08")
    assert again.empty

    payload = copy.deepcopy(load_fixture("ref_period_range.json"))
    payload[0]["object"]["vectorDataPoint"][0]["value"] = 999.9
    client, _ = make_client(
        {"getDataFromVectorByReferencePeriodRange": FakeResponse(200, payload)}
    )
    new = client.new_observations(path, CPI, "2026-06", "2026-08", as_polars=True)
    assert new["value"].tolist() == [999.9]
    changed = client.update_csv(path, CPI, "2026-06", "2026-08")
    assert changed["value"].tolist() == [999.9]
    stored = pd.read_csv(path)
    assert len(stored) == 6
    assert 999.9 in stored["value"].tolist()


def test_update_csv_nothing_fetched(tmp_path: Path) -> None:
    """This function checks that with no data and no file, nothing is written."""
    client, _ = make_client(
        {"getDataFromVectorByReferencePeriodRange": FakeResponse(200, [])}
    )
    path = tmp_path / "none.csv"
    assert client.update_csv(path, CPI, "2026").empty
    assert not path.exists()


def test_update_csv_refuses_another_shape(tmp_path: Path) -> None:
    """This function checks that a stored file of another shape raises, and an empty pull leaves it."""
    path = tmp_path / "cpi.csv"
    client, _ = range_client()
    client.update_csv(path, CPI, "2026-06", "2026-08")
    written = path.read_bytes()
    assert b"\r\n" not in written
    with pytest.raises(SchemaChangeError):
        client.update_csv(path, CPI, "2026-06", "2026-08", tidy=True)
    assert path.read_bytes() == written
    empty, _ = make_client(
        {"getDataFromVectorByReferencePeriodRange": FakeResponse(200, [])}
    )
    assert empty.update_csv(path, CPI, "2026").empty
    assert path.read_bytes() == written
