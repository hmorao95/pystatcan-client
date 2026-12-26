"""This module tests :mod:`pystatcan.cli`; the network is faked."""

from __future__ import annotations  # For postponed evaluation of annotations

from pathlib import Path  # For output file paths
from typing import (
    Any,  # For untyped Fire results
    cast,  # For passing a fake as a session
)

import fire  # For running CLI commands through Fire
import pytest  # For fixtures, raises, capsys and monkeypatch
import requests  # For the session type the fake stands in for

from fakes import (
    FakeResponse,  # For canned responses
    FakeSession,  # For the fake session
    base_routes,  # For the shared routes
    ok_answer,  # For 200 answers
    zip_routes,  # For the download routes
)
from pystatcan import (
    StatCan,  # For the client the CLI builds
)
from pystatcan import cli as cli_module  # For the CLI module under test


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeSession:
    """This function makes the CLI use a fake session, writing bare names under tmp_path."""
    routes = {
        "getAllCubesListLite": ok_answer("cubes_list_lite.json"),
        "getCubeMetadata": ok_answer("cube_metadata_18100004.json"),
        "getDataFromVectorsAndLatestNPeriods": ok_answer("latest_n_lfs.json"),
        "getDataFromCubePidCoordAndLatestNPeriods": ok_answer("coord_latest_n.json"),
        "getDataFromVectorByReferencePeriodRange": ok_answer("ref_period_range.json"),
        "getBulkVectorDataByRange": ok_answer("bulk_by_release.json"),
        "getChangedCubeList": ok_answer("changed_cube_list.json"),
        **zip_routes(),
    }
    session = FakeSession({**base_routes(), **routes})
    real = StatCan

    def fake() -> StatCan:
        return real(session=cast("requests.Session", session))

    monkeypatch.setattr(cli_module, "StatCan", fake)
    monkeypatch.chdir(tmp_path)
    cli_module._keep_text()
    return session


def _run(*args: str) -> Any:
    """This function drives the CLI through Fire."""
    return fire.Fire(cli_module._Cli, command=list(args))


def test_cli_commands(cli: FakeSession, tmp_path: Path) -> None:
    """This function checks that every command returns text or writes a file."""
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


def test_cli_changed_series(cli: FakeSession) -> None:
    """This function checks that the changed-series command prints an empty list on 404."""
    assert "vector" in _run("changed-series")


def test_cli_changed_series_on_a_release_day(cli: FakeSession) -> None:
    """This function checks that the changed-series command prints the series of the list."""
    series = {
        "responseStatusCode": 0,
        "vectorId": 41690973,
        "productId": 18100004,
        "coordinate": "2.2.0.0.0.0.0.0.0.0",
        "releaseTime": "2026-11-16T08:30",
    }
    cli.routes["getChangedSeriesList"] = FakeResponse(
        200, {"status": "SUCCESS", "object": [series]}
    )
    assert "v41690973" in _run("changed-series")


@pytest.mark.parametrize(
    "typed", [["2.10"], ["--coordinates", "2.10"], ["--coordinates=2.10"]]
)
def test_cli_coordinate_keeps_its_final_zero(
    monkeypatch: pytest.MonkeyPatch, cli: FakeSession, typed: list[str]
) -> None:
    """This function checks that 2.10 typed on the command line asks for member 10, not member 1."""
    monkeypatch.setattr("sys.argv", ["statcan", "coordinate", "18100004", *typed])
    cli_module.cli()
    asked = [body for _, url, body in cli.calls if url.endswith("LatestNPeriods")]
    assert asked[0][0]["coordinate"] == "2.10.0.0.0.0.0.0.0.0"


def test_cli_dates_are_read_like_in_python(
    monkeypatch: pytest.MonkeyPatch,
    cli: FakeSession,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """This function checks that 20260801 typed as an end covers that day, and an unclear date exits 1."""
    argv = ["statcan", "data", "v41690973", "20260601", "20260801"]
    monkeypatch.setattr("sys.argv", argv)
    cli_module.cli()
    assert cli.calls[0][2]["startRefPeriod"] == "2026-06-01"
    assert cli.calls[0][2]["endReferencePeriod"] == "2026-08-01"
    argv = ["statcan", "released", "v41690973", "2026-09-14T12:00Z", "20260930"]
    monkeypatch.setattr("sys.argv", argv)
    cli_module.cli()
    (body,) = [b for _, url, b in cli.calls if url.endswith("VectorDataByRange")]
    assert body["startDataPointReleaseDate"] == "2026-09-14T08:00"
    assert body["endDataPointReleaseDate"] == "2026-09-30T23:59"
    capsys.readouterr()
    argv = ["statcan", "data", "v41690973", "2026-01", "01/09/2026"]
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit) as info:
        cli_module.cli()
    assert info.value.code == 1
    assert "write a day as 2026-09-01" in capsys.readouterr().err


def test_main_exit_code(
    monkeypatch: pytest.MonkeyPatch,
    cli: FakeSession,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """This function checks that an expected error prints a message and exits 1."""
    monkeypatch.setattr("sys.argv", ["statcan", "latest", "notavector"])
    with pytest.raises(SystemExit) as info:
        cli_module.cli()
    assert info.value.code == 1
    assert "Error: Not a vector" in capsys.readouterr().err


def test_main_success(
    monkeypatch: pytest.MonkeyPatch,
    cli: FakeSession,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """This function checks that a bare --tidy flag before a positional argument still works."""
    monkeypatch.setattr("sys.argv", ["statcan", "latest", "--tidy", "v2062811"])
    cli_module.cli()
    assert "Persons in thousands" in capsys.readouterr().out
