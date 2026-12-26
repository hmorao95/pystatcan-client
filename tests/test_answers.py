"""This module tests :mod:`pystatcan.answers`."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import cast  # For passing a fake as a response

import pytest  # For raises
import requests  # For the response type the fake stands in for

from fakes import (
    FakeResponse,  # For canned responses
    load_fixture,  # For loading fixtures
)
from pystatcan import (
    StatCanError,  # For the base error
    answers,  # For the answer helpers under test
)


def test_mixed_answer_raises() -> None:
    """This function checks that one failed item among good ones fails the call."""
    payload = load_fixture("cube_metadata_mixed.json")
    with pytest.raises(StatCanError, match="1 item"):
        answers._objects(payload, "x")


def test_failure_descriptions() -> None:
    """This function checks that failures without a vector name the table, or just the status."""
    assert answers._failure(
        {"responseStatusCode": 2, "productId": 1, "coordinate": "1.1"}
    ) == ("table 1 1.1: invalid table and series combination")
    assert answers._failure({"responseStatusCode": 99}) == "status 99"
    assert answers._failure({}) == "failed"


def test_bad_answers() -> None:
    """This function checks that non-list and non-SUCCESS answers raise."""
    with pytest.raises(StatCanError, match="unexpected"):
        answers._objects({"message": "x"}, "x")
    with pytest.raises(StatCanError, match="nope"):
        answers._envelope({"status": "FAILED", "object": "nope"}, "x")
    with pytest.raises(StatCanError):
        answers._envelope("text", "x")


def test_changed_series_shapes() -> None:
    """This function checks that the three known shapes of the changed-series list give the same series."""
    series = {"responseStatusCode": 0, "vectorId": 7, "productId": 18100004}
    item = {"status": "SUCCESS", "object": series}
    # Reported of real answers: the series bare, or each in an item of its own.
    assert answers._changed_series({**item, "object": [series]}, "x") == [series]
    assert answers._changed_series({**item, "object": [item]}, "x") == [series]
    # The sample of the user guide: a second envelope around the list.
    guide = {**item, "object": {**item, "object": [series]}}
    assert answers._changed_series(guide, "x") == [series]
    assert answers._changed_series({**item, "object": []}, "x") == []


def test_changed_series_refuses_other_answers() -> None:
    """This function checks that a failed series and an unknown shape raise rather than read as nothing changed."""
    envelope = {"status": "SUCCESS"}
    failed = {"responseStatusCode": 4, "vectorId": 7, "productId": 18100004}
    with pytest.raises(StatCanError, match="v7: vector is invalid"):
        answers._changed_series({**envelope, "object": [failed]}, "x")
    with pytest.raises(StatCanError, match="gone"):
        answers._changed_series(
            {**envelope, "object": [{"status": "FAILED", "object": "gone"}]}, "x"
        )
    for odd in (None, [{"vectorId": 7}], [{"series": 7}]):
        with pytest.raises(StatCanError, match="unexpected"):
            answers._changed_series({**envelope, "object": odd}, "x")
    with pytest.raises(StatCanError):
        answers._changed_series([{**envelope, "object": failed}], "x")


def test_message_of_odd_json() -> None:
    """This function checks that a JSON error without a message field is shown as is."""
    assert (
        answers._message(cast("requests.Response", FakeResponse(500, [1, 2])))
        == "[1, 2]"
    )
