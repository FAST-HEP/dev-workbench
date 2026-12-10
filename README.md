# Dev Workbench

Bootstrap and manage multi-repository development workspaces with Pixi.
Dev Workbench keeps the repositories you choose in `.dev/config.toml`, discovers
projects on GitHub and GitLab, and reports the state of local checkouts.

## Get started

Generate a workspace with Copier and a release tag.

```sh
copier copy --vcs-ref <release-tag> https://github.com/FAST-HEP/dev-workbench.git <workspace-dir>
```

See the [setup guide](docs/getting-started.md) to adopt an existing workspace,
configure discovery, or choose forge credentials. The CLI is available as
`dev-workbench` or `dev`.

## Workspace status

Run `pixi run dev status` from your workspace. See
[Manage repositories](docs/workspace.md) for status output, repository indexing,
and inventory import.

## Documentation

- [Plan and track work](docs/planning.md)
- [Quality ratchet](docs/quality.md)
- [Develop Dev Workbench](docs/development.md)

Build the Sphinx site with `pixi run --locked -e docs docs` and open
`docs/_build/html/index.html`.
