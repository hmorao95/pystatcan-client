# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com),
and this project adheres to [Semantic Versioning](https://semver.org).

## [Unreleased]

## [0.4.0] - 2026-12-26

The faults below are in every release so far (0.1.0 to 0.3.0).

### Changed

- A date that can be read in two ways, such as `01/09/2025` or `26-08-01`,
  raises a `ValueError` that names the accepted forms, in `get_data`,
  `released`, `changed_tables`, the writers, `update_csv` and on the command
  line. `01/09/2025` was read as 9 January and `26-08-01` as 26 August 2001. A
  quarter written with a T (`2024-T2`) was read as February and is refused too:
  write `2024-Q2`. An extract asked for with such a date may cover other days
  than you meant: ask again with `YYYY-MM-DD`. A number with decimals is refused
  as a date as well (`2024.10` was read as January).
- A coordinate given as a number with decimals raises a `ValueError`, alone, in
  a list or in a pandas column. The number `2.10` is `2.1`, so member 1 came
  back instead of member 10. This also stops calls such as
  `latest_by_coordinate(18100004, 2.2)`, which worked: write `"2.2"`, and read
  a file of coordinates with `dtype=str`. The command line always kept the text
  typed. Check extracts asked for with numbers: where `coordinate` reads
  `2.1.0.0.0.0.0.0.0.0` and you meant `2.10`, fetch them again.
- Series with fiscal years, school years or multi-year periods (2023/2024) are
  named in a logged warning, because `date` holds the first year of the period
  only and nothing said so. The columns are unchanged. Stored rows are right as
  far as they go and need no new fetch: `update_csv` carries on with the file,
  with one row per period. To find out whether a file holds such series, run
  `statcan latest` on its vectors, which prints the warning. In Python call
  `logging.basicConfig()` first: until logging is set up, nothing is shown.

### Fixed

- An end written as `20260801`, `2026/08/01`, `2026-8-1` or `1 August 2026`
  includes that day, as `2026-08-01` always did. It stopped one day early:
  `get_data` lost the last period when the end was its first day (for monthly
  data, the first of a month) and `released` the releases of the last day. An
  end written as `2Q2024` lost the whole quarter. In `released`, an end given as
  a datetime or timestamp object at midnight now covers its day too, and a time
  without a colon (`20260914T0830`) is no longer dropped.
  An extract is affected if it was asked for with such an end: its last period
  is missing. A file kept by `update_csv` gets the missing rows on the next run
  with the same `start` and the same or a later end. Fetch again the files made
  by `to_csv`, `to_excel`, `to_parquet` or `to_json` and the extracts from
  `released`.
- A pandas `Period` that is a week, or a fiscal year or quarter, covers its own
  days. As an end a week stopped on its first day, and a fiscal year
  (`pd.Period("2026", freq="Y-MAR")`) was read as the calendar year 2026. Fetch
  again what you asked for with such objects.
- `released` converts a time with a zone (`2026-09-14T12:00Z`,
  `datetime.now(UTC)`) to Eastern time. Its clock time was sent as Eastern
  time, so a start in UTC missed the releases of the first four or five hours,
  and an end in UTC let in those of the four or five hours after it. Times
  without a zone are Eastern time, as before. Fetch again what you asked for
  with such times.
- `changed_series` and `statcan changed-series` read the list of a day with a
  release. They failed with "unexpected answer" whenever there was something to
  list. No answer of such a day was at hand: the client reads the shape in the
  user guide and the two that other public clients report of real answers.
- `download_table` to a file writes beside it and replaces it once the whole
  zip has arrived. A connection that dropped half way left half a zip over an
  earlier good file, and was not tried again. It is now retried, within
  `max_retries`, and an answer that is not a zip file raises `StatCanError`. A
  zip that cannot be opened is such a leftover: download it again. The folder
  must now allow new files and have room for the new zip beside the old one.

## [0.3.0] - 2026-12-24

### Changed

- `update_csv` runs on wrapkit's shared update, `update_frame`, instead of
  chaining `read_existing`, `select_new` and `upsert` and writing with
  `DataFrame.to_csv`. What it adds, keeps and returns is unchanged (the
  `vector` and `date` key, the compared value, symbol, status, scalar
  factor and unit columns, nothing written when nothing was fetched), but:
  - the CSV is written through `wrapkit.io.write_frame`, so the same extract
    has the same bytes on every run and operating system (`\n` line
    endings), and the first run's file is sorted by the key like every later
    one (it used to keep the fetch order);
  - a stored file with other columns (the tidy shape against the default
    one) raises `wrapkit.incremental.SchemaChangeError` instead of being
    merged into a mixed file.
- `vector` is missing, instead of `v0`, for a series that has no vector
  (every series of the 2021 census tables, such as 98-10-0001). Tell such
  series apart by `table` and `coordinate`.

### Fixed

- `latest_by_coordinate` works on tables without vectors. With the default
  `labels=True` it raised "vector is invalid", or, after
  `series_info_by_coordinate` on the same client, gave every row the title
  and unit of the last series asked about. Each row now has its own series'
  title and unit, and rows are sorted by coordinate and date. Titles and units
  saved from such a table with an earlier version may be wrong: fetch them
  again. Values and coordinates were right, and files kept by `update_csv` are
  not affected (it asks by vector).
- `tables()` gives `start` and `end` as dates and `release_time` in Eastern
  time, as the data methods do. They were UTC: a table ending in November 2026
  had `end` 2026-11-01 04:00, so comparing it with `2026-11-01` found nothing,
  and an 08:30 release read 12:30 or 13:30. A table list saved with an earlier
  version still has the UTC times: fetch it again.

## [0.2.0] - 2026-12-19

### Changed

- The first release on PyPI (`pip install pystatcan-client`). A published
  GitHub release now publishes to PyPI (`publish.yml`, Trusted Publishing,
  no manual trigger); the docs deploy to GitHub Pages
  (<https://hmorao95.github.io/pystatcan-client/>) from `main`; CI runs the
  tests on Python 3.12 and 3.13.
- Require wrapkit 0.11 (`wrapkit>=0.11,<0.12`). `StatCan` subclasses
  `BaseClient`, so every answer is now recorded with its time and hashes and
  the client can record and replay snapshots. Files it writes through
  `wrapkit.io.write_frame` are now the same bytes on every run and operating
  system (CSV with `\n` line endings).
- Require wrapkit 0.9 (`wrapkit>=0.9,<0.10`).
- Require wrapkit 0.8 (`wrapkit>=0.8,<0.9`).
- `StatCan` is built on wrapkit's `BaseClient` (`wrapkit.client`), which now
  provides the session handling, the User-Agent, the timeout, the retries
  and the throttle; this needs wrapkit 0.7 (`wrapkit>=0.7,<0.8`). The
  constructor, methods, return values, errors and their messages, the
  limit, `repr` and the CLI are unchanged; nothing is cached, as before.
  Small differences:
  - the client can be used in a `with` block or closed with `close()`,
    which closes a session it created (a caller's is left open), and it has
    `user_agent` and `retries` attributes; `session` is now a read-only
    property;
  - the User-Agent carries the installed version
    (`pystatcan-client/<version>`) instead of `0.1`;
  - a caller's session that still has requests' own User-Agent
    (`python-requests/...`) now sends the client's; a session with a
    User-Agent of its own keeps it, as before;
  - a transport error (`requests.ConnectionError`, ...) is re-raised as the
    same type without the original exception chained to it;
  - POSTs now share the GETs' retry loop: an SSL error other than a failed
    certificate check is retried like a dropped connection (it was raised
    at once), the DEBUG line for a POST answer gives the time taken
    (`HTTP 200 for <what> in 0.12s`), and a `Retry-After` longer than the
    policy allows is logged as a warning before the error is raised.
- Require wrapkit 0.6 (`wrapkit>=0.6,<0.7`), whose `write_frame`
  refuses Excel output to a `.xls` name instead of writing an `.xlsx`
  workbook under it.
- Code moved to the standard wrapper layout: `core.py` is split into
  `client.py` (`StatCan`, the only module that makes HTTP requests),
  `cli.py` (the Fire CLI), `exceptions.py`, `selection.py`, `periods.py`,
  `answers.py` and `frames.py`; the console script now targets
  `pystatcan.cli:cli`, and the package defines `__version__`. Public
  imports from `pystatcan` are unchanged (`pystatcan.main` is the same
  function as `pystatcan.cli.cli`).
- Development: the pre-commit hooks are pinned to commit SHAs and now also
  validate `pyproject.toml`, check that `uv.lock` is current and lint the
  workflows (zizmor, actionlint, check-github-workflows). The repository
  gained a pull request template and an `.editorconfig`.
- Renamed to `pystatcan-client` (was `statcan-api`): the PyPI distribution and the repository (and the console command, where it carried the old name). The import package is unchanged.
- wrapkit now comes from PyPI.
- **Breaking:** Python 3.12 is now the minimum supported version (3.10 reached
  end of life in October 2026); 3.10 and 3.11 users keep the last release that
  supports them (0.1.0). CI's quality checks run on 3.12.
- Lock refreshed; soupsieve 4.x (security fixes).
- Every import carries a comment on what the module uses it for, and every
  docstring summary starts with "This module", "This class", "This method" or
  "This function".

### Security

- Requires wrapkit 0.5 (was 0.4.0 or later), which carries wrapkit 0.4.1's
  security fixes. Excel output stored text starting with `=` from the source
  as a live formula, which ran when the file was opened; it is now stored as
  text. A secret logged by a child logger reached the console and
  `--log-file` unmasked. An unexpected CLI error printed its traceback, with
  any secret in a URL, in clear; it is now masked and exits 1.
- The workflows pin every action to a commit SHA, check out without keeping
  the token (`persist-credentials: false`), and give write permissions only
  to the job that needs them. Dependabot waits seven days before proposing a
  new release.

## [0.1.0] - 2026-12-05

### Added

- `StatCan`, a client for the Statistics Canada Web Data Service (no key).
- Tables: `tables()` (search of `getAllCubesListLite`), `metadata()`
  (`getCubeMetadata`) and `dimensions()`.
- Series information by vector (`series_info()`) or by table and coordinate
  (`series_info_by_coordinate()`); short coordinates are padded to ten
  positions.
- Data points as a long DataFrame, one row per vector and reference period,
  with table, coordinate, title, frequency, unit, scalar factor, symbol,
  status, suppression and release time: `latest()`, `latest_by_coordinate()`,
  `get_data()` (reference-period range) and `released()` (release-time
  range). Values as published; `scale=True` multiplies out the scalar factor.
  `tidy=True` gives the shared tidy shape; `as_polars=True` returns polars.
- `changed_series()`, `changed_tables()`, `code_sets()` / `code_set()`,
  `table_csv_url()` and `download_table()` (zip to memory or to a path).
- `to_csv()`, `to_excel()`, `to_parquet()`, `to_json()`, `update_csv()` and
  `new_observations()`.
- `ReleaseWindowError` for HTTP 409 (00:00 to 08:30 Eastern), and
  `TableUnavailableError` for WDS status 6 and 7; neither is retried.
- Requests held to the WDS limit of 25 a second per address
  (`WDS_LIMIT`), one throttle shared by every client in the process; vector
  lists split into batches of 100 (`VECTORS_PER_REQUEST`).
- The `statcan` command-line interface.

[Unreleased]: https://github.com/hmorao95/pystatcan-client/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/hmorao95/pystatcan-client/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/hmorao95/pystatcan-client/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/hmorao95/pystatcan-client/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/hmorao95/pystatcan-client/releases/tag/v0.1.0
