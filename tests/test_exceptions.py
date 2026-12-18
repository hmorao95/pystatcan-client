"""This module tests :mod:`pystatcan.exceptions`."""

from __future__ import annotations  # For postponed evaluation of annotations

import pystatcan  # For the package-level re-exports
from pystatcan import exceptions  # For the exceptions module under test


def test_exception_classes() -> None:
    """This function checks that the exception classes, their hierarchy and their re-exports are as documented."""
    assert issubclass(exceptions.StatCanError, RuntimeError)
    assert issubclass(exceptions.ReleaseWindowError, exceptions.StatCanError)
    assert issubclass(exceptions.TableUnavailableError, exceptions.StatCanError)
    assert pystatcan.ReleaseWindowError is exceptions.ReleaseWindowError
    assert pystatcan.StatCanError is exceptions.StatCanError
    assert pystatcan.TableUnavailableError is exceptions.TableUnavailableError
