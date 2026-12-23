# Agent guide

Instructions for AI coding agents working in this repository. Human contributors
may find it useful too.

## What this is

`pystatcan-client` is a small, typed Python wrapper around the Statistics Canada
Web Data Service (WDS). It searches tables, reads table metadata and series
information, fetches data points by vector or coordinate (latest N periods,
reference-period range, release-time range) into long pandas DataFrames,
lists changed series and tables, returns the code sets, downloads full-table
CSV zips, and has a python-fire CLI (`statcan`). No API key.

Layout:

- `src/pystatcan/`: the package.
  - `__init__.py`: re-exports the public API and holds `__version__`.
  - `__main__.py`: only enables `python -m pystatcan` (runs `cli.cli`).
  - `cli.py`: the Fire CLI (`_Cli`, `_show`, `_keep_text`) and the
    console-script entry point `cli()`; `main` is the same function, kept
    for `from pystatcan import main`.
  - `client.py`: `StatCan`, the only module that makes HTTP requests
    (`BASE_URL`, `WDS_LIMIT`, `VECTORS_PER_REQUEST`), and the package logger.
    `StatCan` is built on wrapkit's `BaseClient`, which owns the session
    (`close`, `with`), the User-Agent, the timeout, the retries and the
    throttle.
  - `exceptions.py`: `StatCanError`, `ReleaseWindowError`,
    `TableUnavailableError`.
  - `selection.py`: vectors, product ids (`table_number`), coordinates,
    period counts and batching.
  - `periods.py`: reference-period dates, release-time bounds and `_today`.
  - `answers.py`: checking and unwrapping WDS answers (`_check_http`,
    `_json`, `_objects`, `_envelope`) and their error messages.
  - `frames.py`: the data-point frame, the code lookups, scaling and the
    tidy shape.
- `tests/`: pytest suite on trimmed real WDS answers (`tests/fixtures/`, see
  its `NOTICE.md`; the Open Licence allows redistribution), one
  `test_<module>.py` per module, plus `test_live.py`. No network.
- `outputs/`: default destination for CLI extracts (contents gitignored).
- `docs/`: Sphinx site (MyST pages, autodoc API reference), built by
  `.github/workflows/docs.yml`; the site deploys to GitHub Pages
  (https://hmorao95.github.io/pystatcan-client/) from `main`.

Shared plumbing comes from [`wrapkit`](https://github.com/hmorao95/wrapkit),
a PyPI dependency (`wrapkit>=0.11,<0.12`): the client base class
(`wrapkit.client.BaseClient`, with `RateLimit`, the throttle and the
retries), the package logger, CLI logging and `run()`,
`tidy_frame` / `as_polars`, the incremental helpers, `write_frame` and the
Fire helpers. Fix shared bugs there, release it to PyPI, then bump the requirement here.
Every request (POSTs, GETs and zip downloads) waits on one `Throttle` built
with `limit=WDS_LIMIT, key="www150.statcan.gc.ca"`; keep the limit at the
user guide's 25 requests a second and the README's "Request limits" in step
with it.

## WDS quirks (keep handling them)

- Most methods answer a list of `{"status", "object"}` items, one per item
  asked, not always in the order asked; `getCodeSets`, `getChangedCubeList`
  and `getFullTableDownloadCSV` answer one envelope. A failed item has
  `status: FAILED` and an object that is a message or a dict with a
  `responseStatusCode`.
- `getCubeMetadata` gives `productId` as a string; other methods as a number.
- `getDataFromVectorByReferencePeriodRange` is a GET and needs both
  `startRefPeriod` and `endReferencePeriod` (else HTTP 406 "Wrong date
  format"); the other data methods are POSTs.
- HTTP 409 means the release window (00:00 to 08:30 ET) or, for the changed
  lists of today, "The product is not released yet" (all day on days without
  a release): `ReleaseWindowError`, never retried. HTTP 404 "Not data found"
  on a changed list means an empty list.
- WDS status 6 (being published) and 7 (unavailable) raise
  `TableUnavailableError`.
- Some units already name the scalar factor (`Persons in thousands`, scalar
  factor `thousands`). Values are returned as published; `scale=True`
  multiplies them out and drops that suffix.
- Series of tables without vectors (the 2021 census, 98-10-0001) all have
  `vectorId` 0, and `getSeriesInfoFromVector` refuses vector 0. Never key a
  series by `vectorId` alone: use `frames._series_key`.
- `getAllCubesListLite` gives UTC instants (a date is 04:00Z or 05:00Z); the
  other methods give Eastern times without an offset.
- Coordinates have ten positions; the WDS refuses shorter ones (HTTP 406),
  so the client pads them.

## Setup

```bash
uv sync
```

`.python-version` pins Python 3.12, the supported floor, locally. CI runs the
quality checks on 3.12 via `UV_PYTHON` and the tests on 3.12 and 3.13.

## Quality gate (must pass before every commit)

```bash
uv run ruff check .
uv run ruff format --check .
uv run codespell src tests docs README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests         # docstring coverage >= 95%
uv run mypy                                             # strict
uv run ty check
uv run pytest                                           # coverage >= 95%; also pyproject == CITATION == README
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

`uv run pytest -m live` runs one smoke test against the real WDS.

Do not weaken the gate to make it pass. Fix the code, or add a narrowly
scoped ignore with a comment explaining why.

`uvx pre-commit run --all-files` runs the hooks in `.pre-commit-config.yaml`
(install them once with `uvx pre-commit install`). Besides ruff, codespell,
mypy and ty they check `pyproject.toml` (validate-pyproject), that `uv.lock`
matches it (uv-lock), and the workflows (zizmor, actionlint,
check-github-workflows). mypy and ty run through `uv run`, at the locked
versions; every other hook is pinned to a commit SHA. Update them with
`uvx pre-commit autoupdate --freeze`, then set ruff and codespell back to the
versions in `uv.lock` if it moved them past those.

## Conventions

- **Docstrings**: Google style with typed `Args:` / `Returns:` / `Raises:`.
- **Typing**: `mypy --strict`; `from __future__ import annotations`.
- **Exceptions**: assign the message to `msg`, then raise. API errors are
  `StatCanError` (a `RuntimeError`) and its subclasses.
- **HTTP**: every request goes through `StatCan._get` or `StatCan._post`
  (and `download_table`), which hand it to `BaseClient._send`: one
  throttle and one retry policy for GETs, POSTs and zip downloads. The
  `BaseClient` hooks keep the WDS's behaviour: `_check` raises
  `ReleaseWindowError` for HTTP 409 and `StatCanError` for other errors
  (`answers._check_http`; a download's error names only the status),
  `_decode_json` refuses an answer that is not JSON (`answers._json`),
  `_announce` logs no request line (wrapkit's DEBUG answer line names each
  request) and `_repr_fields` adds `batch_size`. `force_user_agent` stays
  off: a session the client creates carries the client's User-Agent, a
  caller's session keeps its own. Tests stub the session; `FakeSession`
  answers wrapkit's `session.request("POST", ...)` as a POST.
- **No response cache**: nothing is stored on disk unless the user asks
  (`to_*`, `update_csv`, `download_table(path=...)`, `--out`). The only memos
  are in memory, per client: code sets, table list, table metadata and series
  information. Do not add a disk cache.

## Tests

- Never hit the network: use `FakeSession` / `make_client` in
  `tests/fakes.py`; routes are keyed by WDS method name (or full URL
  for the zip). An unknown method answers 404 "Not data found".
- `tests/conftest.py` loads `wrapkit.testing` (`pytest_plugins`); its autouse
  `sleeps` fixture turns on `wrapkit_sleeps` (sleeps recorded, not slept,
  on a clock that moves only by them) and `wrapkit_fresh_throttles`. Never
  patch `wrapkit.http` internals.
- CLI tests drive fire directly: `fire.Fire(cli._Cli, command=[...])`.

## Writing for human readers

- Code comments, docstrings, docs, changelog entries, commit messages and PR
  descriptions are read later by someone who was not in the session that
  wrote them. Write for that person.
- Describe the final code and what you verified, not what you tried. Start
  with the behaviour a user sees, or the problem being fixed, then the
  implementation. Name functions, files and parameters as they are spelled
  in the code.
- Leave out rejected approaches, intermediate edits, the tools and local
  commands you used, branch or draft status and the history of the session,
  unless the reader needs them to understand the change.
- A PR description says what changed and why. It does not list the checks CI
  runs; it does mention what a reviewer cannot see from CI, such as a run
  against the live WDS or a decision about Statistics Canada's terms.
- Keep existing comments that are still useful; change them only when the
  change makes them wrong.
- Before you finish, reread each text you changed as a reader who has none of
  the session's context.

## Code review

- Review thoroughly: report bugs, regressions, missing or weak tests, unclear
  code, needless complexity and anything that departs from this guide.
- Number the findings and order them from most to least severe. Give the file
  and line for each, and say whether it blocks the merge.
- Review the change itself: leave pre-existing problems in code it does not
  touch out of the review, and do not hold human authors to rules meant only
  for agents (committing as the repo owner, for example).

## Citation and data terms

Keep `CITATION.cff` and the README citation in step with each release (the
author e-mail is the GitHub no-reply address), and keep the README "Data and
terms" section true: the MIT License covers the code only, the Statistics Canada
Open Licence and its credit line are stated, and nothing that Statistics
Canada's terms forbid redistributing is committed or shipped in the package.

## Git and releases

- Work on a branch, open a PR, squash-merge once CI is green.
- Commit as the repo owner. Do not skip hooks.
- Releasing (SemVer): move `[Unreleased]` items under a dated section, bump
  the version in `pyproject.toml`, `__version__` in
  `src/pystatcan/__init__.py`, `CITATION.cff`, the README citation and
  `uv.lock`, then `git tag -a vX.Y.Z` and `gh release create vX.Y.Z`.
- A published GitHub release publishes to PyPI as `pystatcan-client`:
  `.github/workflows/publish.yml` (uv build + `uv publish` via PyPI Trusted
  Publishing, no token) runs on `release: published`, from the release tag, and
  first checks that the tag, `pyproject`, `CITATION` and `__version__` versions
  agree. It needs the `pypi` environment and the PyPI trusted publisher.
- Workflow actions are pinned to commit SHAs (the version in a comment);
  Dependabot keeps the pins current, offering only releases at least seven
  days old.
