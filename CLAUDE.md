# CLAUDE.md

This project's agent instructions live in [AGENTS.md](AGENTS.md). Read and follow
them.

@AGENTS.md

Key reminders for this repo:

- No response cache: never store WDS answers on disk (see AGENTS.md).
- Run the full quality gate before committing (see AGENTS.md): ruff,
  ruff-format, codespell, deptry, interrogate, mypy, ty, pytest, docs build.
- Branch, open a PR, squash-merge when CI is green.
- Commit as the repository owner.
- Releases bump the version in `pyproject.toml`, `CITATION.cff`, the README
  citation and `uv.lock` together. Publishing to PyPI is manual and not set up.
