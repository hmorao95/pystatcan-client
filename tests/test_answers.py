"""Tests for :mod:`pystatcan.answers`."""

from __future__ import annotations

from typing import cast

import pytest
import requests

from fakes import FakeResponse, load_fixture
from pystatcan import (
    StatCanError,
    answers,
)


def test_mixed_answer_raises() -> None:
    """One failed item among good ones fails the call."""
    payload = load_fixture("cube_metadata_mixed.json")
    with pytest.raises(StatCanError, match="1 item"):
        answers._objects(payload, "x")


def test_failure_descriptions() -> None:
    """Failures without a vector name the table, or just the status."""
    assert answers._failure(
        {"responseStatusCode": 2, "productId": 1, "coordinate": "1.1"}
    ) == ("table 1 1.1: invalid table and series combination")
    assert answers._failure({"responseStatusCode": 99}) == "status 99"
    assert answers._failure({}) == "failed"


def test_bad_answers() -> None:
    """Non-list and non-SUCCESS answers raise."""
    with pytest.raises(StatCanError, match="unexpected"):
        answers._objects({"message": "x"}, "x")
    with pytest.raises(StatCanError, match="nope"):
        answers._envelope({"status": "FAILED", "object": "nope"}, "x")
    with pytest.raises(StatCanError):
        answers._envelope("text", "x")


def test_message_of_odd_json() -> None:
    """A JSON error without a message field is shown as is."""
    assert (
        answers._message(cast("requests.Response", FakeResponse(500, [1, 2])))
        == "[1, 2]"
    )
