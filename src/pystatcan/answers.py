"""
This module checks and unwraps the WDS answers.

The error message of an answer, the HTTP status check, the JSON decoding,
the ``{"status", "object"}`` items and envelopes, and the release-window and
unavailable-table errors. These read responses; they make no request.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import re  # For finding the message in an error page
from typing import TYPE_CHECKING, Any  # For type-only imports and untyped JSON values

from pystatcan.exceptions import (
    ReleaseWindowError,  # For HTTP 409 answers
    StatCanError,  # For the base error
    TableUnavailableError,  # For WDS status 6 and 7
)

if TYPE_CHECKING:
    from collections.abc import Mapping  # For the status item type hint

    # polars is an optional extra, imported lazily at runtime (as_polars).
    import requests  # For the response type hint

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


# --------------------------------------------------------------------------- #
# Answers
# --------------------------------------------------------------------------- #
def _message(resp: requests.Response) -> str:
    """
    This function returns the WDS's message from an error answer, or the start of its body.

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
    This function raises the right error for an HTTP error answer.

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
    This function decodes a JSON answer.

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
    This function describes one failed item of a list answer.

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
    This function raises :class:`TableUnavailableError` for WDS status 6 or 7.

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
    This function unpacks a list answer of ``{"status", "object"}`` items.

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


def _changed_series(payload: object, what: str) -> list[dict[str, Any]]:
    """
    This function unpacks the answer of ``getChangedSeriesList``.

    One envelope holds the list. The user guide shows a second envelope around
    the list; real answers have been reported without it, with each series
    bare or in an item of its own. All three are read.

    Args:
        payload (object): The decoded answer.
        what (str): What was asked, for messages.

    Returns:
        list[dict[str, Any]]: The series.

    Raises:
        StatCanError: If the answer has none of these shapes, or any series
            failed.
    """
    found = _envelope(payload, what)
    if isinstance(found, dict):
        found = _envelope(found, what)
    if isinstance(found, list):
        found = [
            {"status": "SUCCESS", "object": item}
            if isinstance(item, dict) and "object" not in item
            else item
            for item in found
        ]
    series = _objects(found, what)
    if not all("vectorId" in s and "productId" in s for s in series):
        msg = f"{what}: unexpected answer: {str(payload)[:200]}"
        raise StatCanError(msg)
    return series


def _envelope(payload: object, what: str) -> Any:  # ruff: ignore[any-type] - the object is a list, dict or str
    """
    This function unpacks a single ``{"status", "object"}`` answer.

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
