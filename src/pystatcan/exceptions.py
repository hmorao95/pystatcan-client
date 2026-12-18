"""
This module defines the exceptions raised by :mod:`pystatcan`.

:class:`StatCanError` is any error answer from the WDS;
:class:`ReleaseWindowError` and :class:`TableUnavailableError` are the two
kinds of it that callers may want to catch apart.
"""

from __future__ import annotations  # For postponed evaluation of annotations


class StatCanError(RuntimeError):
    """This class is an error answer from the Statistics Canada Web Data Service."""


class ReleaseWindowError(StatCanError):
    """
    This class is the HTTP 409 error: the method is locked while the daily release is prepared.

    Statistics Canada updates its data every business day at 08:30 Eastern
    time. From 00:00 to 08:30 ET some methods answer 409, and the methods about
    today's release (changed series and tables) answer 409 until that release
    is out, which on days without a release means all day. The client does not
    retry: try again after 08:30 ET.
    """


class TableUnavailableError(StatCanError):
    """
    This class signals that a table is being published (WDS status 6) or is not available (status 7).

    Attributes:
        code (int): The WDS response status code, 6 or 7.
    """

    def __init__(self, message: str, code: int) -> None:
        """
        This method keeps the message and the status code.

        Args:
            message (str): The error message.
            code (int): The WDS response status code.
        """
        super().__init__(message)
        self.code = code
