# Develop Dev Workbench

## Run checks

The package requires Python 3.13 or newer. The development and CI environment uses Python 3.13 to test the minimum supported version.

In this repository, `pixi run roadmap` shows the local roadmap. Add `--json` for structured output.

Run `pixi run --locked lint`, `pixi run --locked typecheck`, and `pixi run --locked test`. GitHub Actions runs the same checks on pull requests and pushes to `main`.

## Build the documentation

```sh
pixi run --locked -e docs docs
```

Open `docs/_build/html/index.html` to preview the site. Write pages in Markdown
under `docs/` and add them to the table of contents in `docs/index.md`.
GitHub Actions builds the docs and treats Sphinx warnings as errors.

## Releases

Use calendar versions in `YYYY.MM.N` format, with a two-digit month and a
release counter starting at `0` each month. Update `project.version` in
`pyproject.toml`, refresh `pixi.lock`, and wait for CI to pass on the release
commit. Push a matching tag such as `2026.11.0`. The release workflow checks
the tag against the package metadata, builds a wheel and source distribution,
and publishes both to PyPI.

Before pushing the first tag, configure a
[pending Trusted Publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)
for the PyPI project `fasthep-dev-workbench`. Set the GitHub owner to `FAST-HEP`, the
repository to `dev-workbench`, the workflow filename to `release.yml`, and the
environment to `pypi`.
