# Dev Workbench

Dev Workbench helps maintainers and AI coding agents take a software issue
from its first report to a change a colleague can review. In particle physics,
a small change to a shared library can affect several analysis packages.
Editing the library may take minutes. Agreeing which behaviour to preserve
and checking that downstream packages still work can take much longer.

A Dev Workbench workspace uses Pixi to pin the development environment for one
or more repositories. The maintainer and the agent can inspect the same
checkouts, package metadata and named Pixi tasks. Workbench commands give the
maintainer a readable summary and the agent structured JSON from the same
result, with the same exit code. For example, `dev status` and
`dev status --json` report which branches are checked out and where there are
local edits.

## From issue to review

We aim to bring good practices for AI-assisted coding from the wider software
community into high-energy physics (HEP). In the workflow below, a maintainer
and an agent agree on the intended behaviour before editing and record checks
that colleagues working on downstream packages can repeat.

1. **Write a task seed.** Use `dev task new` to capture the reported problem,
   an example that reproduces it, and the behaviour the maintainer expects.
2. **Grill the seed.** The agent asks questions that could change the patch.
   Which callers rely on the current behaviour? What should happen at the
   boundary? Record the maintainer’s answers and any open questions in the task.
3. **Agree on an implementation plan.** Identify the affected packages and
   name the checks that would demonstrate the change works. The maintainer
   reviews the plan before the agent starts editing.
4. **Implement and verify.** The agent makes the edits, runs the agreed checks
   and hands the patch and results to a colleague for review.

The local roadmap records task dependencies and shows which work is ready.
Use `dev log add` at a decision or handoff to record why a choice was made,
which revisions were involved, and which commands were run. A colleague can
then use `dev log show` to pick up the task or rerun a check.

## Where this is going

The next milestone is a reviewable validation plan that records the package
revisions, pinned environment and named checks for a cross-repository change.
The longer-term goal is for a colleague to run that plan in an isolated
workspace and compare each check’s readable summary and JSON result with
the original run.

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
