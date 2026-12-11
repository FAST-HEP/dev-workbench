# Dev Workbench

Dev Workbench helps maintainers and AI coding agents take an issue from its
first report to a change a colleague can review. It adapts AI-assisted coding
practices from the wider software community for high-energy physics, where a
change to one library can affect several analysis packages.

Start with a task seed, question its assumptions together, and agree on a plan
before editing. In a shared Pixi workspace, a maintainer can read the summary
from `dev status` while an agent uses `dev status --json` to inspect the same
checkouts. Use the roadmap to track dependencies and the work log to record
decisions, revisions and checks for the next contributor.

```{toctree}
:maxdepth: 2

getting-started
workspace
planning
quality
development
```
