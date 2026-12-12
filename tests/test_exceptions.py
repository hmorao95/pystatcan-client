"""Tests for :mod:`pystatcan.exceptions`."""

from __future__ import annotations

import pystatcan
from pystatcan import exceptions


def test_exception_classes() -> None:
    """The exception classes, their hierarchy and their re-exports."""
    assert issubclass(exceptions.StatCanError, RuntimeError)
    assert issubclass(exceptions.ReleaseWindowError, exceptions.StatCanError)
    assert issubclass(exceptions.TableUnavailableError, exceptions.StatCanError)
    assert pystatcan.ReleaseWindowError is exceptions.ReleaseWindowError
    assert pystatcan.StatCanError is exceptions.StatCanError
    assert pystatcan.TableUnavailableError is exceptions.TableUnavailableError
