"""
This module provides fakes of the WDS and of requests, shared by the tests.

A fake session serves the trimmed real WDS answers in ``tests/fixtures`` by
WDS method.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import io  # For building zip files in memory
import json  # For reading fixtures and decoding request bodies
import zipfile  # For the zip file a download returns
from collections.abc import Iterator  # For the chunks of a body
from pathlib import Path  # For the fixtures folder path
from typing import (
    Any,  # For untyped JSON values
    cast,  # For typing the fake session
    override,  # For marking what the broken answer changes
)

import requests  # For the session type the fake stands in for

from pystatcan import (
    StatCan,  # For the client built on a fake session
    client,  # For the WDS base URL
)

FIXTURES = Path(__file__).parent / "fixtures"

CPI = 41690973
LFS = 2062811


def load_fixture(name: str) -> Any:
    """This function reads a fixture as JSON."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeResponse:
    """This class is a minimal stand-in for :class:`requests.Response`."""

    def __init__(
        self,
        status: int,
        body: object = None,
        *,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """This method keeps the status and body (JSON or raw bytes)."""
        self.status_code = status
        self._body = body
        if content is None:
            content = b"" if body is None else json.dumps(body).encode()
        self.content = content
        self.text = content.decode("utf-8", errors="replace")
        self.headers = headers or {}
        self.closed = False

    def close(self) -> None:
        """This method notes that the answer was closed."""
        self.closed = True

    def json(self) -> Any:
        """This method decodes the body."""
        return json.loads(self.content)

    def iter_content(self, chunk_size: int = 1) -> Iterator[bytes]:
        """This method yields the body in chunks."""
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i : i + chunk_size]


class BrokenResponse(FakeResponse):
    """This class is an answer whose connection drops half way through the body."""

    @override
    def iter_content(self, chunk_size: int = 1) -> Iterator[bytes]:
        """This method yields the first half of the body, then raises as requests does."""
        yield self.content[: len(self.content) // 2]
        msg = "Connection broken: IncompleteRead"
        raise requests.exceptions.ChunkedEncodingError(msg)


class FakeSession:
    """This class answers by WDS method name and records every call."""

    def __init__(self, routes: dict[str, Any]) -> None:
        """This method keeps the method -> answer routes."""
        self.routes = routes
        self.calls: list[tuple[str, str, Any]] = []
        self.headers: dict[str, str] = {}

    def _answer(self, url: str, payload: Any) -> FakeResponse:
        """This method picks the answer for a URL."""
        name = url.removeprefix(client.BASE_URL)
        key = next(
            (
                k
                for k in self.routes
                if name == k or name.startswith(k + "/") or url == k
            ),
            None,
        )
        if key is None:
            return FakeResponse(404, {"message": "Not data found"})
        route = self.routes[key]
        if isinstance(route, list):
            return cast("FakeResponse", route.pop(0) if len(route) > 1 else route[0])
        if callable(route):
            return cast("FakeResponse", route(payload))
        return cast("FakeResponse", route)

    def get(self, url: str, params: Any = None, **_kwargs: Any) -> FakeResponse:
        """This method answers a GET."""
        self.calls.append(("GET", url, params))
        return self._answer(url, params)

    def post(self, url: str, json: Any = None, **_kwargs: Any) -> FakeResponse:
        """This method answers a POST."""
        self.calls.append(("POST", url, json))
        return self._answer(url, json)

    def request(
        self, method: str, url: str, json: Any = None, **kwargs: Any
    ) -> FakeResponse:
        """This method answers a request other than a GET (wrapkit sends a POST this way)."""
        assert method == "POST"
        return self.post(url, json=json, **kwargs)


def ok_answer(name: str) -> FakeResponse:
    """This function returns a 200 answer holding a fixture."""
    return FakeResponse(200, load_fixture(name))


def base_routes() -> dict[str, Any]:
    """This function returns the routes every data call needs: code sets and series information."""
    return {
        "getCodeSets": ok_answer("code_sets.json"),
        "getSeriesInfoFromVector": ok_answer("series_info_vectors.json"),
    }


def make_client(routes: dict[str, Any], **kwargs: Any) -> tuple[StatCan, FakeSession]:
    """This function returns a client on a fake session."""
    session = FakeSession({**base_routes(), **routes})
    options: dict[str, Any] = {"max_retries": 0}
    options.update(kwargs)
    client = StatCan(session=cast("requests.Session", session), **options)
    return client, session


def called_methods(session: FakeSession) -> list[str]:
    """This function returns the WDS methods called, in order."""
    return [
        url.removeprefix(client.BASE_URL).split("/")[0] for _, url, _ in session.calls
    ]


# --------------------------------------------------------------------------- #
# Full tables
# --------------------------------------------------------------------------- #
def zip_bytes() -> bytes:
    """This function returns a small zip shaped like a full-table download."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("18100004.csv", "REF_DATE,VALUE\n2026-10,170.4\n")
        zf.writestr("18100004_MetaData.csv", "Cube Title\nCPI\n")
    return buffer.getvalue()


ZIP_URL = "https://www150.statcan.gc.ca/n1/tbl/csv/18100004-eng.zip"


def zip_routes(*answers: FakeResponse) -> dict[str, Any]:
    """This function returns the URL answer and the zip itself, or the given answers in turn."""
    return {
        "getFullTableDownloadCSV": ok_answer("full_table_csv.json"),
        ZIP_URL: list(answers) or FakeResponse(200, content=zip_bytes()),
    }


# --------------------------------------------------------------------------- #
# Export and incremental updates
# --------------------------------------------------------------------------- #
def range_client() -> tuple[StatCan, FakeSession]:
    """This function returns a client whose range answer is the CPI fixture."""
    return make_client(
        {"getDataFromVectorByReferencePeriodRange": ok_answer("ref_period_range.json")}
    )
