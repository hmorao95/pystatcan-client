# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com),
and this project adheres to [Semantic Versioning](https://semver.org).

## [Unreleased]

### Changed

- Require wrapkit 0.7 (`wrapkit>=0.7,<0.8`).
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
- Published to PyPI as `pystatcan-client`; wrapkit now comes from PyPI.
- **Breaking:** Python 3.12 is now the minimum supported version (3.10 reached
  end of life in October 2026); 3.10 and 3.11 users keep the last release that
  supports them (0.1.0). CI runs on 3.12.
- Lock refreshed; soupsieve 4.x (security fixes).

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

[Unreleased]: https://github.com/hmorao95/pystatcan-client/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/hmorao95/pystatcan-client/releases/tag/v0.1.0
