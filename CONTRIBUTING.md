# Contributing

## Scope

The README's [Scope](README.md#scope) says what renderdiff does and does not do. An issue or pull
request outside it is closed with a pointer there.

## Before you start

- For anything larger than a small fix, open an issue first, so the approach is agreed before
  you write it.
- Never attach a document, screenshot or report that you may not publish.

## Setup and checks

You need [uv](https://docs.astral.sh/uv/), and for the tests poppler's command-line tools
(`apt install poppler-utils` on Debian and Ubuntu, `brew install poppler` on macOS).

```bash
uv sync                      # create .venv with the locked development tools
uv run pytest                # tests
uv run ruff check            # lint
uv run ruff format --check   # formatting
uv run mypy                  # types, strict on src/
```

## Test fixtures

The PDFs and screenshots in `tests/fixtures/` are rendered from the HTML in
`tests/fixtures/src/` by `python scripts/render_fixtures.py` (Linux x86-64), with the Chrome for
Testing build and the fonts that the script pins; `tests/fixtures/provenance.json` records them.
The tests check how the fixtures relate to each other, so after a re-render the whole suite must
still pass unchanged.

## Docs and the recipe

The README is the documentation, together with [docs/determinism.md](docs/determinism.md) and the
recipe in [examples/chrome-upgrade/](examples/chrome-upgrade/). CI runs the recipe on every pull
request, with the two Chrome builds its job pins, and checks what it finds: a change to the recipe
or to what the README says about it changes both.

## File formats

`results.json`, `accepted.json` and `summary.json` are contracts that other tools and scripts
build on. A change to one of them changes its JSON Schema in `schemas/` in the same pull request,
and the README section "Formats" with it. A change that removes or renames a key, or changes its
meaning, needs a new format version. Any change to what a normaliser removes bumps its number in
`src/renderdiff/output.py`.

## The pull request body

The guard workflow reads two kinds of line in the body:

- `New-Dependency: <name> <reason>` for each new direct dependency in `pyproject.toml`.
- `No-Test: <reason>` for a change under `src/` that adds or changes no test.

A change to the version in `pyproject.toml` adds its heading to `CHANGELOG.md` in the same pull
request.
