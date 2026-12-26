# pystatcan-client
*This project is independent and not affiliated with or endorsed by Statistics Canada.*
*It was built to make research data extraction from Statistics Canada less burdensome and more reproducible: every request is rate-limited and logged.*

[![CI](https://github.com/hmorao95/pystatcan-client/actions/workflows/ci.yml/badge.svg)](https://github.com/hmorao95/pystatcan-client/actions/workflows/ci.yml)
[![Docs](https://github.com/hmorao95/pystatcan-client/actions/workflows/docs.yml/badge.svg)](https://github.com/hmorao95/pystatcan-client/actions/workflows/docs.yml)
[![PyPI](https://img.shields.io/pypi/v/pystatcan-client.svg)](https://pypi.org/project/pystatcan-client/)
[![GitHub release](https://img.shields.io/github/v/release/hmorao95/pystatcan-client)](https://github.com/hmorao95/pystatcan-client/releases)
[![Downloads](https://static.pepy.tech/badge/pystatcan-client/month)](https://pepy.tech/projects/pystatcan-client)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2.svg)](https://mypy-lang.org/)
[![zizmor](https://img.shields.io/badge/%F0%9F%8C%88-zizmor-white?labelColor=white)](https://zizmor.sh/)
[![Keep a Changelog](https://img.shields.io/badge/changelog-Keep%20a%20Changelog-orange.svg)](https://keepachangelog.com)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://opensource.org/license/mit)

A small, typed Python wrapper for the
[Web Data Service](https://www.statcan.gc.ca/en/developers/wds) (WDS) of
Statistics Canada, which serves its data tables (the former CANSIM tables).

The WDS needs no key, but it mixes GET and POST methods, wraps answers in two
different envelopes, refuses some methods during the daily release window and
reports each value with codes for its scalar factor, symbol, status and
security level. This wrapper handles that for you:

- Searches the table list and reads a table's metadata, dimensions and
  members.
- Reads series information by vector (`v41690973`) or by table and coordinate
  (`18100004`, `2.2`).
- Fetches data points into a long `pandas` DataFrame, one row per vector and
  reference period: the latest N periods, a range of reference periods, or
  every point released within a time range. Each row carries the table,
  coordinate, series title, frequency, unit, scalar factor, symbol, status and
  suppression flag.
- Lists the series and tables changed in a release, and returns the WDS code
  sets.
- Downloads a table's full CSV zip, to memory or to a file you name.
- Splits long vector lists into batches, holds requests to the WDS limit,
  retries failed calls, and turns the release window (HTTP 409) and
  unavailable tables into clear errors.
- Writes CSV, Excel, Parquet or JSON, and keeps a CSV extract current with
  `update_csv`.

## Quickstart

Requires Python 3.12 or later. No API key.

```bash
pip install pystatcan-client      # or: uv add pystatcan-client
```

The import name is `pystatcan` and the console script `statcan`. polars output
(`as_polars=True`) is an optional extra:

```bash
pip install "pystatcan-client[polars]"      # or: uv add "pystatcan-client[polars]"
```

To work on the code instead, you need [git](https://git-scm.com/downloads) and
[uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/hmorao95/pystatcan-client.git
cd pystatcan-client
uv sync
```

In a uv project, run it with `uv run` (with pip, drop that prefix):

```bash
# Find a table
uv run statcan tables --search "consumer price index monthly"

# Latest 12 months of the all-items CPI, Canada
uv run statcan latest v41690973 --periods 12

# CPI and employment since 2020, to outputs/
uv run statcan data "v41690973,v2062811" 2020-01 --out cpi_lfs.csv
```

A bare output filename is written into an `outputs/` folder in the current
directory. Pass a path with a directory to write elsewhere.

## Usage from Python

```python
from pystatcan import StatCan

sc = StatCan()

# Tables, their dimensions and members
sc.tables(search="consumer price index monthly")
sc.dimensions("18-10-0004-01")  # or 18100004
sc.metadata(18100004)  # the raw metadata, footnotes included

# Series information, by vector or by coordinate
sc.series_info(["v41690973", "v2062811"])
sc.series_info_by_coordinate(18100004, "2.2")  # padded to 2.2.0.0.0.0.0.0.0.0

# Data points
sc.latest("v41690973", periods=12)
sc.latest_by_coordinate(18100004, ["2.2", "2.3"], periods=12)
sc.get_data(["v41690973", "v2062811"], start="2020-01", end="2024-12")
sc.released("v41690973", start="2026-11-01")  # by release time (Eastern)

# What changed, code sets
sc.changed_tables("2026-11-16")
sc.changed_series()  # today's release
sc.code_set("status")
```

Vectors may be given as `"v41690973"`, `41690973`, a comma-separated string
or a list. Tables may be given as the product id (`18100004`) or the table
number printed on the website (`18-10-0004-01`). Give coordinates as text:
the number `2.10` is `2.1`, which names another series, so numbers with
decimals are refused.

A period bound covers its whole period: `start="2020"` starts on 2020-01-01,
`end="2024-06"` ends on 2024-06-30 and `end="2024-06-15"` includes that day. A
bound is a year (`2024`), a quarter (`2024-Q2`), a month (`2024-06`), a day
(`2024-06-15`) or a date or pandas period object. Other clear spellings of a day
(`20240615`, `2024/6/15`, `15 June 2024`) mean the same; one that can be read in
two ways (`01/09/2025`, `26-08-01`) raises a `ValueError`. The bounds of `released` may
also have a time (`2026-11-16T08:30`): Eastern time, unless it has a zone
(`2026-11-16T13:30Z`, `datetime.now(UTC)`), which is then converted.

`tables()` gives each table's first and last reference period (`start`,
`end`) as dates and its `release_time` in Eastern time.

The data methods return one row per vector and reference period:

| column | meaning |
|---|---|
| `date` | start of the reference period (the first year only of a period such as 2023/2024, see below) |
| `vector`, `table`, `coordinate` | the series (`v41690973`; missing for a table without vectors), its table's product id (`18100004`) and coordinate |
| `title` | member names joined by `;` (`Canada;All-items`) |
| `frequency` | `Monthly`, `Quarterly`, ... |
| `value` | the value as published (see "Scalar factors") |
| `unit` | unit of measure (`2002=100`, `Persons in thousands`, `Dollars`) |
| `scalar_factor`, `scalar_factor_code` | `units` (0), `thousands` (3), `millions` (6), ... |
| `decimals` | decimals shown by Statistics Canada |
| `symbol` | `p` preliminary, `r` revised, else missing |
| `status` | `..` not available, `...` not applicable, `A` to `F` data quality (`E` use with caution, `F` too unreliable); missing when normal |
| `suppressed` | suppressed under the Statistics Act (the value is missing) |
| `release_time` | when the point was released (Eastern time) |

`symbol`, `status`, `frequency`, `unit` and `scalar_factor` are labelled from
the WDS code sets, fetched once per client. `title` and `unit` come from the
series information (one extra request per batch of new series; pass
`labels=False` to skip it). `tidy=True` gives the shape shared by the sibling
wrappers: `date`, `vector`, `table`, `coordinate`, `title`, `value`, `unit`.

Fiscal years, school years and multi-year periods run into another year.
`date` holds their first year only (2023-01-01 for 2023/2024) and `frequency`
does not say so (`Annual`), so take care when you join them with calendar
years. No column holds the last year: the client logs a warning that names such
series, each with its latest period. The command line shows it; in Python you
see it once logging is set up (see "Logging").

Some tables, such as those of the 2021 census (`98-10-0001-01`), have no
vectors. Ask for their series with `latest_by_coordinate` and
`series_info_by_coordinate`; `vector` is then missing and `coordinate` tells
the series apart.

### Scalar factors

Values are returned **as published**, with the scalar factor in its own
columns: a value of `21124.0` with `scalar_factor` "thousands" means
21,124,000. That keeps values comparable with Statistics Canada's own tables
and CSV files. Pass `scale=True` to multiply values out to units; the scalar
factor then reads `units` (code 0), and a unit that names the factor
(`Persons in thousands`) loses it (`Persons`). In the tidy shape without
`scale`, a unit that does not already name its factor gets it in brackets
(`Dollars (millions)`).

### Full tables

`download_table` asks the WDS for the table's zip URL
(`getFullTableDownloadCSV`) and downloads the zip, to memory or to a path you
name. A file is replaced only once the whole zip has arrived, so a download
that fails leaves an earlier copy as it was. Nothing is cached:

```python
import io
import zipfile

import pandas as pd

data = sc.download_table("18-10-0004-01")  # bytes
with zipfile.ZipFile(io.BytesIO(data)) as zf:
    cpi = pd.read_csv(zf.open("18100004.csv"))

sc.download_table(18100004, "data/cpi.zip", language="fr")  # to a file
```

### Errors

- `ReleaseWindowError` (HTTP 409): Statistics Canada releases data every
  business day at 08:30 Eastern time. From 00:00 to 08:30 ET some methods
  answer 409, and the lists of today's changes are refused until the release
  is out (all day on days without one). The client does not retry: try again
  after 08:30 ET.
- `TableUnavailableError`: WDS status 6, "Cube is currently being
  published" (try again in a few minutes), or status 7, "Cube is currently
  unavailable". Its `code` is 6 or 7.
- `StatCanError`: any other error answer, naming the vectors or tables that
  failed. All three are `RuntimeError`s.

### Batches

The user guide says only that "there will be limits to the number of data
points per request". The client sends at most 100 vectors or coordinates per
request (`pystatcan.VECTORS_PER_REQUEST`; lower it with `batch_size=`) and
joins the answers.

### Incremental updates

```python
sc.update_csv("cpi.csv", "v41690973", start="2015-01")
new = sc.new_observations("cpi.csv", "v41690973", start="2015-01")
```

Rows are keyed by `vector` and `date`; a stored row whose value, symbol,
status or scalar factor changed is replaced. The update is wrapkit's
`update_frame`, so the file is sorted by the key and has the same bytes on
every run. Use the same options on every run: a file with other columns
(the tidy shape against the default one) raises
`wrapkit.incremental.SchemaChangeError` instead of mixing rows.

## Request limits

The [WDS user guide](https://www.statcan.gc.ca/en/developers/wds/user-guide)
(revision 1.6, read 5 December 2026) states: "Server limits of 50 requests per
second with a individual IP address limit of 25 requests per second." The
client enforces the per-address limit as `pystatcan.WDS_LIMIT`: **one request
every 0.04 s** (25 a second).

Every request, retries and zip downloads included, waits on one throttle
shared by every client and thread in the process. To go slower:

```python
StatCan(requests_per_second=5)
```

`None` (the default) or `0` means 25 a second; a faster rate raises
`wrapkit.http.RateLimitError`. There is no daily quota, so `QuotaExhausted` is
never raised. Separate processes do not share the throttle.

The `robots.txt` of `www150.statcan.gc.ca` sets `Crawl-delay: 2` for every
user agent and does not disallow `/t1/wds/`. That delay is addressed to
crawlers of the website, not to the API, whose limit is the one above.

429 and 5xx answers and dropped connections are retried with backoff; a
numeric `Retry-After` is waited out in full up to 120 s. HTTP 409 is never
retried (see "Errors").

## Command line

```bash
uv run statcan tables --search "labour force"
uv run statcan dimensions 14-10-0287-01
uv run statcan series-info "v2062811,v41690973"
uv run statcan latest v2062811 --periods 6 --scale
uv run statcan coordinate 18100004 "2.2,2.3" --periods 3
uv run statcan data v41690973 2020 2024 --out cpi.parquet
uv run statcan released v41690973 2026-11-01 --tidy
uv run statcan changed-tables 2026-11-16
uv run statcan changed-series
uv run statcan code-set status
uv run statcan download-table 18-10-0004-01          # outputs/18100004-en.zip
uv run statcan update-csv cpi.csv v41690973 2015-01
```

Several vectors or coordinates in one argument are separated by commas.
`--out` picks the format from the suffix (`.csv`, `.xlsx`, `.parquet`,
`.json`). An expected error (bad argument, WDS error, release window, HTTP
failure) prints `Error: ...` and exits with code 1.

## Logging

As a library the package only emits records on the `pystatcan` logger, so
nothing is shown until your program sets logging up. `logging.basicConfig()`
shows the warnings; `logging.getLogger("pystatcan").setLevel(logging.ERROR)`
hides them again. The CLI shows warnings on stderr (`--log-level ERROR` hides
them); raise the detail or keep a full log:

```bash
uv run statcan --log-level INFO latest v41690973
uv run statcan --log-file run.log data v41690973 2020
```

## Documentation

A Sphinx documentation site lives under `docs/`: installation, a usage guide,
the API reference generated from the docstrings and the changelog. CI builds
it on every push and pull request
([Docs workflow](https://github.com/hmorao95/pystatcan-client/actions/workflows/docs.yml),
warnings are errors) and publishes it to
<https://hmorao95.github.io/pystatcan-client/> from `main`. To build it locally:

```bash
uv sync --group docs
uv run sphinx-build -W --keep-going -b html docs docs/_build/html
```

then open `docs/_build/html/index.html`.

## Layout

<!-- docs-layout-start -->

The package follows the [layout shared by every wrapkit-based
wrapper](https://github.com/hmorao95/wrapkit#wrapper-layout): `client.py` is
the only module that makes HTTP requests and `cli.py` holds the command line
and its entry point `pystatcan.cli:cli`.

```text
src/pystatcan/
  __init__.py         Public package interface for `pystatcan`.
  __main__.py         Run the command-line interface as `python -m pystatcan`.
  answers.py          The WDS answers, checked and unwrapped.
  cli.py              Command-line interface of `statcan`.
  client.py           Client for the Statistics Canada Web Data Service (WDS).
  exceptions.py       Exceptions raised by `pystatcan`.
  frames.py           The data-point frames: the long frame and its columns,
                      the code lookups, the scaling and the tidy shape. No
                      HTTP.
  periods.py          Reference-period labels turned into dates, the
                      release-time bounds and the current day in Ottawa. No
                      HTTP.
  selection.py        Checks and normalisation of the arguments: vectors,
                      product ids and table numbers, coordinates and period
                      counts. No HTTP.
tests/
  conftest.py         Shared pytest fixtures.
  fakes.py            Fakes of the WDS and of requests, shared by the tests.
  test_answers.py     Tests for `pystatcan.answers`.
  test_cli.py         Tests for `pystatcan.cli`; the network is faked.
  test_client.py      Tests for `pystatcan.client`, on trimmed real WDS
                      answers.
  test_exceptions.py  Tests for `pystatcan.exceptions`.
  test_frames.py      Tests for `pystatcan.frames`.
  test_init.py        Tests for the package interface: exports and versions.
  test_live.py        Live smoke test against the WDS (opt in with `-m live`).
  test_main.py        Tests for `python -m pystatcan`.
  test_periods.py     Tests for `pystatcan.periods`.
  test_selection.py   Tests for `pystatcan.selection`.
  fixtures/           Recorded or synthetic answers; NOTICE.md gives their
                      source.
docs/                 Sphinx site.
```

<!-- docs-layout-end -->

## Development

```bash
uv sync
uv run pytest               # tests on recorded WDS answers + coverage
uv run pytest -m live       # one smoke test against the real WDS
```

Full quality gate (mirrors CI):

```bash
uv run ruff check . && uv run ruff format --check .
uv run codespell src tests docs README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests   # docstring coverage >= 95%
uv run mypy
uv run ty check
uv run pytest
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

pystatcan-client requires Python 3.12 or newer. In a clone, `uv sync` uses
Python 3.12, set in `.python-version` (uv downloads it if needed). CI runs the
checks on 3.12 and the tests on 3.12 and 3.13.

## Citation

If you use this wrapper, please cite it (see `CITATION.cff` in the source distribution):

> Morão, H. (2026). *pystatcan-client* (v0.3.0) [Software].
> https://github.com/hmorao95/pystatcan-client

Please also credit the data as Statistics Canada asks; see "Data and terms".

## Data and terms

The MIT License covers this code only, not the data.

Data: Statistics Canada, through its
[Web Data Service](https://www.statcan.gc.ca/en/developers/wds), under the
[Statistics Canada Open Licence](https://www.statcan.gc.ca/en/terms-conditions/open-licence)
(modified 10 July 2025, read 5 December 2026). The licence grants a
worldwide, royalty-free, non-exclusive licence to use, reproduce, publish,
freely distribute or sell the data, including in adapted products, on these
conditions:

- reproduce the data accurately and do not misrepresent it or its source;
- do not imply that Statistics Canada endorses your product;
- never link the data with other information to identify an individual,
  business or organization;
- do not use Statistics Canada's name, crest or logos without authorization
  from the Treasury Board of Canada Secretariat.

Credit the data as follows:

> Source: Statistics Canada, <name of product>, <reference date>. Reproduced
> and distributed on an "as is" basis with the permission of Statistics
> Canada.

and, for data you adapted:

> Adapted from Statistics Canada, <name of product>, <reference date>. This
> does not constitute an endorsement by Statistics Canada of this product.

The test fixtures are real WDS answers, trimmed (see
`tests/fixtures/NOTICE.md`).

This is an independent project, not affiliated with or endorsed by
Statistics Canada.
