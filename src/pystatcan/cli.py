"""
This module provides the command-line interface of ``statcan``.

The :class:`_Cli` facade over :class:`~pystatcan.StatCan`, which python-fire
turns into a command-line interface, and :func:`cli`, the console-script
entry point.

Command line:
    statcan tables --search "consumer price index"
    statcan latest v41690973 --periods 12
    statcan data "v41690973,v2062811" 2020-01 --out cpi_lfs.csv
"""

from __future__ import annotations  # For postponed evaluation of annotations

import sys  # For the CLI's command-line arguments
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import requests  # For network errors reported as one line
from wrapkit.cli import (
    as_text,  # For CSV text
    resolve_out,  # For output paths
    run,  # For running Fire
    set_parse_fns,  # For Fire's parsers
)
from wrapkit.io import write_frame  # For writing frames to files
from wrapkit.log import configure_logging  # For attaching the CLI log handlers

from pystatcan.client import StatCan, _log  # For the client and package logger
from pystatcan.exceptions import StatCanError  # For package errors reported as one line
from pystatcan.selection import (
    _product_id,  # For reading a table argument as a product id
)

if TYPE_CHECKING:
    # polars is an optional extra, imported lazily at runtime (as_polars).
    import pandas as pd  # For the DataFrame type hint

# Marks the handlers the CLI installs, so a second call replaces them.
_CLI_HANDLER_FLAG = "_pystatcan_cli_handler"


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _configure_logging(level: str = "WARNING", log_file: str | None = None) -> None:
    """
    This function attaches the CLI's console (and optional file) handlers to the package logger.

    Args:
        level (str): Console threshold: ``DEBUG``, ``INFO``, ``WARNING`` or
            ``ERROR``.
        log_file (str | None): A log file to append to, or ``None``.
    """
    configure_logging(_log, level, log_file, flag=_CLI_HANDLER_FLAG)


def _show(frame: pd.DataFrame, out: str | None) -> str:
    """
    This function renders a frame, or writes it to ``out`` (format by extension).

    Args:
        frame (pd.DataFrame): The result.
        out (str | None): Destination; a bare name goes into ``outputs/``.

    Returns:
        str: The table as text, or a status line.
    """
    if out is None:
        return frame.to_string(index=False)
    path = write_frame(frame, resolve_out(out))
    return f"Wrote {len(frame):,} rows -> {path}"


class _Cli:
    """
    This class is a command-line facade over :class:`StatCan`.

    `python-fire <https://github.com/google/python-fire>`_ turns each method
    into a subcommand. Methods return text, because Fire would otherwise print
    a DataFrame's attributes. ``--log-level`` and ``--log-file`` are global
    flags.
    """

    def __init__(self, log_level: str = "WARNING", log_file: str | None = None) -> None:
        """
        This method sets up CLI logging and a client.

        Args:
            log_level (str): Console log threshold (``DEBUG``, ``INFO``,
                ``WARNING`` or ``ERROR``).
            log_file (str | None): Append a full DEBUG log to this file; a bare
                name is written into ``outputs/``.
        """
        _configure_logging(log_level, resolve_out(log_file) if log_file else None)
        self._client = StatCan()

    def tables(self, search: str | None = None, out: str | None = None) -> str:
        """
        This method lists tables, optionally those whose title holds every search word.

        Args:
            search (str | None): Words of the title, or a table number.
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The table list or a status line.
        """
        frame = self._client.tables(as_text(search))
        if out is None:
            frame = frame[
                ["table", "table_number", "title", "frequency", "end", "archived"]
            ]
        return _show(frame, out)

    def dimensions(self, table: str, out: str | None = None) -> str:
        """
        This method lists a table's dimensions and members.

        Args:
            table (str): The table: ``18100004`` or ``18-10-0004-01``.
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The members or a status line.
        """
        return _show(self._client.dimensions(table), out)

    def series_info(self, vectors: str, out: str | None = None) -> str:
        """
        This method shows information on series named by vector.

        Args:
            vectors (str): Vectors separated by commas, such as
                ``v41690973,v2062811``.
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The series information or a status line.
        """
        return _show(self._client.series_info(vectors), out)

    def latest(
        self,
        vectors: str,
        periods: int = 1,
        out: str | None = None,
        *,
        scale: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        This method fetches the latest data points of vectors.

        Args:
            vectors (str): Vectors separated by commas.
            periods (int): Latest reference periods per vector.
            out (str | None): Write to this file (``.csv``, ``.xlsx``,
                ``.parquet``, ``.json``) instead of printing.
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Use the shared tidy shape.

        Returns:
            str: The data or a status line.
        """
        frame = self._client.latest(vectors, periods, scale=scale, tidy=tidy)
        return _show(frame, out)

    def coordinate(
        self,
        table: str,
        coordinates: str,
        periods: int = 1,
        out: str | None = None,
        *,
        scale: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        This method fetches the latest data points of series named by table and coordinate.

        Args:
            table (str): The table.
            coordinates (str): Coordinates separated by commas, such as
                ``2.2,2.3`` (padded with zeros to ten positions).
            periods (int): Latest reference periods per series.
            out (str | None): Write to this file instead of printing.
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Use the shared tidy shape.

        Returns:
            str: The data or a status line.
        """
        frame = self._client.latest_by_coordinate(
            table, coordinates, periods, scale=scale, tidy=tidy
        )
        return _show(frame, out)

    def data(
        self,
        vectors: str,
        start: str,
        end: str | None = None,
        out: str | None = None,
        *,
        scale: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        This method fetches the data points of vectors over a range of reference periods.

        Args:
            vectors (str): Vectors separated by commas.
            start (str): First reference period (``2020``, ``2020-01``, ...).
            end (str | None): Last reference period; omit for today.
            out (str | None): Write to this file instead of printing.
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Use the shared tidy shape.

        Returns:
            str: The data or a status line.
        """
        frame = self._client.get_data(vectors, start, end, scale=scale, tidy=tidy)
        return _show(frame, out)

    def released(
        self,
        vectors: str,
        start: str,
        end: str | None = None,
        out: str | None = None,
        *,
        scale: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        This method fetches the data points of vectors released within a time range.

        Args:
            vectors (str): Vectors separated by commas.
            start (str): Start of the release range (``2026-11-01`` or
                ``2026-11-16T08:30``, Eastern time unless it names a zone).
            end (str | None): End of the range; omit for today.
            out (str | None): Write to this file instead of printing.
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Use the shared tidy shape.

        Returns:
            str: The data or a status line.
        """
        frame = self._client.released(vectors, start, end, scale=scale, tidy=tidy)
        return _show(frame, out)

    def changed_series(self, out: str | None = None) -> str:
        """
        This method lists the series updated in today's release.

        Args:
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The list or a status line.
        """
        return _show(self._client.changed_series(), out)

    def changed_tables(self, date: str | None = None, out: str | None = None) -> str:
        """
        This method lists the tables updated on a day.

        Args:
            date (str | None): The day; omit for today.
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The list or a status line.
        """
        return _show(self._client.changed_tables(date), out)

    def code_set(self, name: str, out: str | None = None) -> str:
        """
        This method shows one code set (``uom``, ``status``, ``symbol``, ``scalar``, ...).

        Args:
            name (str): The code set.
            out (str | None): Write to this file instead of printing.

        Returns:
            str: The code set or a status line.
        """
        return _show(self._client.code_set(name), out)

    def download_table(
        self, table: str, path: str | None = None, language: str = "en"
    ) -> str:
        """
        This method downloads a table's full CSV zip.

        Args:
            table (str): The table.
            path (str | None): Destination; omit for ``<pid>-<language>.zip``
                in ``outputs/``.
            language (str): ``en`` or ``fr``.

        Returns:
            str: A status line.
        """
        name = path or f"{_product_id(table):08d}-{language}.zip"
        written = self._client.download_table(table, resolve_out(name), language)
        return f"Wrote {written}"

    def update_csv(
        self,
        path: str,
        vectors: str,
        start: str,
        end: str | None = None,
        *,
        scale: bool = False,
        tidy: bool = False,
    ) -> str:
        """
        This method creates or updates a CSV extract with new and revised rows.

        Args:
            path (str): The CSV; a bare name is written into ``outputs/``.
            vectors (str): Vectors separated by commas.
            start (str): First reference period.
            end (str | None): Last reference period; omit for today.
            scale (bool): Multiply values by their scalar factor.
            tidy (bool): Use the shared tidy shape.

        Returns:
            str: A status line with the number of rows added or revised.
        """
        out = resolve_out(path)
        changed = self._client.update_csv(
            out, vectors, start, end, scale=scale, tidy=tidy
        )
        return f"Wrote {len(changed):,} new/revised rows -> {out}"


#: CLI parameters kept as typed: Fire would read ``2.2`` as a number,
#: ``2020`` as an int and ``v1,v2`` as a tuple.
_TEXT_PARAMS = (
    "vectors",
    "table",
    "coordinates",
    "start",
    "end",
    "date",
    "search",
    "name",
)

#: Every boolean CLI flag, pinned to ``True`` when given bare.
_BOOL_FLAGS = ("scale", "tidy")


def _keep_text() -> None:
    """This function makes Fire pass the parameters in :data:`_TEXT_PARAMS` as raw text."""
    set_parse_fns(_Cli, dict.fromkeys(_TEXT_PARAMS, str))


def cli() -> None:
    """
    This function runs the ``statcan`` command-line interface.

    An expected error (bad argument, WDS error, release window, HTTP failure)
    prints ``Error: ...`` and exits with code 1.
    """
    _keep_text()
    run(
        _Cli,
        name="statcan",
        logger=_log,
        expected=(ValueError, StatCanError, requests.RequestException),
        argv=sys.argv[1:],
        bool_flags=_BOOL_FLAGS,
    )


#: The entry point's former name, still exported as ``pystatcan.main``.
main = cli
