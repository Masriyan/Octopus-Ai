# Security Investigation Foundation

> **Status (Dec 2026):** this page records the tool-dispatch milestone. The
> "Next Milestone" items below have since been implemented — session-token
> authentication for HTTP and WebSocket, a risk-based approval gate, and a
> bubblewrap filesystem sandbox for shell/code. Current behaviour is described in
> [Security](security.md); this page is kept for the investigation boundaries.

## Implemented

- Native, emulated, and delegated tool dispatch use `ToolRegistry.execute()`.
- Execution checks current category permissions, tool mode, and arguments before calling a tool.
- Unknown tools/categories, missing permissions, and malformed arguments fail closed.
- Argument validation covers the schema subset used by built-in tools, not all JSON Schema.
- [Offline investigations](investigations.md) provide local evidence storage, deterministic triage, and reports.

## Boundaries

Category authorization is not a capability-based sandbox. Human approval and risk
classification were added later (see [Security](security.md#action-approval-human-in-the-loop)); per-target
scopes and cancellation of running tools after permission revocation are still not
implemented. Direct Python calls to tool implementations bypass registry dispatch.

The investigation workflow is REST API only in this milestone. It is not wired
into the chat agent or a new frontend. It never executes imported commands, invokes
an LLM, or performs enrichment. The API access restrictions apply to it, including
the session token (`X-Octopus-Token`).

Delegated sub-agents now select their tool mode the same way the main agent does,
including prompt emulation for providers without native function calling. Every
sub-agent tool call passes through the same gate, and `delegate_task` results
report `tool_mode`, `tools_executed`, and `tools_blocked`. Read those fields
before treating a sub-agent summary as evidence that tools actually ran; the
summary text itself is model output, not verified execution.

## Verification

```sh
cd backend && PYTHONDONTWRITEBYTECODE=1 ../venv/bin/python -m pytest -p no:cacheprovider -q
```

The suite is offline by default (Dec 2026: 262 passed, 3 skipped). The skipped web tests are
marked `network` because they call real third-party sites and need an installed
Playwright browser. Run them explicitly when both are available:

```sh
cd backend && OCTOPUS_RUN_NETWORK_TESTS=1 PYTHONDONTWRITEBYTECODE=1 ../venv/bin/python -m pytest -p no:cacheprovider tests/test_web_tool.py -q
```

## Next Milestone

Done: authenticated HTTP/WebSocket access, action-bound approval, isolated runners
(bubblewrap + cgroups). Still open: per-target scopes (e.g. allowed hosts/paths per
task) and stopping an already-running tool when its permission is revoked.
