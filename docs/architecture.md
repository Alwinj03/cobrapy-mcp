# Architecture

cobra-mcp exposes COBRApy modeling operations through the Model Context Protocol (MCP). The package is organized by responsibility:

- **MCP surface** — tools/, resources/, and prompts/ register callable tools, artifact resources, and workflow prompts.
- **Application services and stores** — services/app_state.py coordinates requests; store/ manages immutable model revisions, analysis runs, and optional disk persistence.
- **Model operations** — adapter/ applies edits and runs COBRApy analyses with consistent solver-status handling.
- **Execution** — executor/ routes work between the in-process path and isolated worker processes. Workers communicate with the parent over newline-delimited JSON. Worker processes are spawned lazily by default; optional startup prewarming creates idle processes within the configured pool capacity.
- **Input, output, and security** — io/ loads and exports models; security/ enforces workspace, network, and XML boundaries; transport/ applies response-size limits and configures MCP transports.
- **Reproducibility** — provenance/ generates replay scripts and checks their results against recorded invariants.

A request enters through the MCP tool registration layer, is validated and coordinated by the application service, then reaches the model adapter through the executor. New edits create child revisions, while analysis runs produce separate run artifacts. Resources expose those artifacts without embedding large model or flux tables in tool replies.

## Development layout

- tests/ contains correctness, security, schema, concurrency, and transport tests.
- evals/ contains scripted agent-task evaluations.
- .github/workflows/ runs cross-platform CI and publishes package releases through PyPI trusted publishing.
