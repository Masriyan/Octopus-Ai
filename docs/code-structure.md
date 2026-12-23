# 🗂️ Code Structure

A file-by-file map of the codebase so you can find what you need fast.

> 📎 Related: [Architecture](architecture.md) · [Agent Engine](agent-engine.md) · [Tools Reference](tools-reference.md)

---

## Top-level layout

```
Octopus-Ai/
├── backend/                 # FastAPI server + agent + tools
│   ├── main.py
│   ├── agent.py
│   ├── provider_retry.py
│   ├── llm_providers.py
│   ├── config.py
│   ├── session_token.py
│   ├── audit_log.py
│   ├── mcp_client.py
│   ├── memory.py
│   ├── vector_memory.py
│   ├── investigations.py
│   ├── investigation_api.py
│   ├── wait_ready.py
│   ├── test_playwright.py   # manual Playwright smoke script (not part of pytest)
│   ├── pytest.ini
│   ├── requirements.txt
│   ├── tools/
│   │   ├── __init__.py
│   │   ├── _proc.py
│   │   ├── shell_tool.py
│   │   ├── file_tool.py
│   │   ├── web_tool.py
│   │   ├── code_tool.py
│   │   ├── search_tool.py
│   │   ├── image_tool.py
│   │   ├── plan_tool.py
│   │   └── delegate_tool.py
│   └── tests/               # pytest suite + frontend regression scripts
├── frontend/
│   ├── index.html           # markup: sidebar, chat, activity panel, settings
│   ├── css/main.css         # deep-ocean theme + components
│   ├── js/app.js            # all client logic (WS, render, settings, panel)
│   └── vendor/              # marked, DOMPurify, highlight.js (pinned, SRI)
├── data/                    # runtime, git-ignored (config, token, conversations, logs, vector_db, workspace)
├── docs/                    # ← you are here
├── .env.example             # environment template
├── .gitignore
└── start.sh                 # one-command launcher
```

---

## Backend

### `main.py` — server & transport
The FastAPI app and all HTTP/WS surface.
- **Middleware** (outermost → innermost): `RateLimitMiddleware` (token bucket, 120 req/min/IP) → `LocalAccessMiddleware` (pure ASGI, HTTP + WS: loopback client, `Host` allowlist, `Origin` check, session token on `/api/*` and WebSockets) → `LoopbackCORSMiddleware` (only the legacy `:5500` origins).
- **Lifespan** registers all tools, starts configured MCP servers in the background, and on shutdown closes MCP servers and browser sessions.
- **WebSocket** `/ws/chat/{conv_id}` — accepts the `octopus.v1` subprotocol, runs `agent.process_message` as a **background task**, forwards `approval_request`s and concurrently listens for `{"type":"stop"}` / `approval_response`.
- **REST** — conversations CRUD + export, config, API keys, system prompt, tools list, model discovery, memory inspector, audit log, MCP status, offline investigations, file upload, health. (See [API Reference](api-reference.md).)
- Serves the UI from `frontend/` (or `frontend/dist` if present) on the same origin.

### `agent.py` — the brain
`OctopusAgent` and the global `agent` instance.
- `SYSTEM_PROMPT` — the agent's personality + operating instructions (plan → act → observe → verify).
- `process_message(conv_id, text, cancel_event)` — async generator that yields event dicts (`text`, `tool_start`, `tool_result`, `plan`, `retry`, `error`, `status`, `done`).
- Turn budgets: `max_agent_iterations`, `max_tool_calls_per_turn`, `max_turn_seconds`; the final `status` event carries `reason`, `duration_ms`, `tool_calls`.
- Provider calls go through `stream_with_retry` (`provider_retry.py`).
- `_build_messages` — rebuilds the canonical message list from history (collapsing past tool turns into safe text).
- `_retrieve_memories` — RAG lookup off the event loop.
- **Native loop** — streams the model, runs tool calls in parallel (`asyncio.gather`), feeds results back, injects self-healing notes on failure.
- `_run_emulated` + `_parse_action` + `_build_emulation_prompt` — prompt-based tool calling for models without native function-calling.
- `_run_tool` / `_unknown_tool` — safe tool execution helpers (all calls go through `ToolRegistry.execute`).

### `provider_retry.py` — transient-error retry
`is_retryable` (408/409/425/429/5xx/529, connection/timeouts), `retry_delay` (exponential backoff + jitter, `Retry-After` ≤ 30 s), `stream_with_retry` (retries only before the first chunk; yields `retry` markers; cancellable). Used by the agent and `delegate_task`.

### `session_token.py` — local API auth
`load_session_token` (env `OCTOPUS_SESSION_TOKEN` or `data/.session_token`, created 0600, replaced if insecure), `presented_token` (header / Bearer / WS subprotocol), `token_matches` (constant-time).

### `audit_log.py` — tool audit trail
`record(...)` appends one JSON line per tool call to `data/logs/audit.jsonl` (0600, rotated at 5 MB); `redact()` masks API keys, bearer tokens and `password=`-style values; `tail(limit)` feeds `GET /api/audit`.

### `mcp_client.py` — MCP tools
`MCPServer` (stdio JSON-RPC; `server/discover` 2026-07-28 with fallback to `initialize` 2025-11-25; paginated `tools/list`; `tools/call`), `MCPTool` (a `BaseTool` per remote tool, category `mcp`, default risk `sensitive`), `MCPManager` (start from `config.mcp_servers`, one automatic restart, status for `GET /api/mcp`).

### `investigations.py`, `investigation_api.py` — offline investigations
SQLite evidence store, deterministic triage and reports under `/api/investigations`. See [Investigations](investigations.md).

### `wait_ready.py`
Readiness probe `start.sh` uses to wait for `/api/health`.

Deep dive: **[Agent Engine](agent-engine.md)**.

### `llm_providers.py` — the model adapters
A uniform interface (`BaseLLMProvider`) with `chat_stream` (streaming) and `chat` (one-shot), plus `supports_native_tools`.
- `OpenAIProvider` — also accepts a `base_url` (so local servers can reuse it).
- `AnthropicProvider` — converts canonical messages → `tool_use`/`tool_result`, merges same-role turns, accumulates system text.
- `GeminiProvider` — converts to `function_call`/`function_response` parts; authenticates with an API key.
- `OllamaProvider` — native tool calling against `/api/chat`; converts messages to Ollama's schema; `list_models()`.
- `LocalOpenAIProvider(OpenAIProvider)` — any OpenAI-compatible server via `base_url`; `list_models()` via `/v1/models`.
- `LapakVIPProvider(OpenAIProvider)` — LapakVIP Router; namespaced `lv/…` model ids; `list_models()` via `/v1/models`.
- `get_provider(name, config)` — factory used by the agent.

Details: **[Providers & Models](providers-and-models.md)**.

### `config.py` — configuration & paths
- `DEFAULT_CONFIG` — the full default config shape.
- `load_config()` — merges saved `config.json` with defaults; **always pulls API keys from environment** (never from disk config); an unreadable file fails closed (tools disabled).
- `save_config()` — atomic write of `config.json` **without** secrets; API keys go to `.env` via `python-dotenv`.
- `validate_updates()` — rejects unknown keys, `api_keys`, file-only keys (`mcp_servers`, `sandbox_readonly_paths`), wrong types and enum values.
- `get_workspace_dir()` — the sandbox root for File/Shell, overridable via `OCTOPUS_WORKSPACE_DIR` (defaults to `data/workspace`).
- Helpers: `get_config`, `update_config`, `get_data_dir`.

Full key list: **[Configuration](configuration.md)**.

### `memory.py` — short-term memory
`MemoryManager`:
- Conversation CRUD as JSON files under `data/conversations/`; ids must match `[A-Za-z0-9_-]{1,64}`.
- `_migrate_legacy()` — copies conversations from the old `data/memory/conversations/` on startup (never overwrites).
- `add_message(...)` — stores role/content (+ optional `tool_calls`, `tool_call_id`, `name`); auto-titles the first user message; **fires embeddings on a background threadpool** (non-blocking).
- `get_context_messages`, `rename_conversation`, `export_conversation` (JSON/Markdown), `delete_conversation`.
- Holds the shared `VectorMemory` instance (reused by `main.py` to avoid a second Qdrant client).

### `vector_memory.py` — long-term RAG
`VectorMemory`:
- Lazily loads Qdrant (local/embedded) + `sentence-transformers` (`all-MiniLM-L6-v2`).
- Client + model are **cached per storage path** (embedded Qdrant allows one client per folder).
- `add_conversation_message`, `search_conversations`, `delete_conversation`, `list_memories`, `delete_memory` (memory inspector), `store_preference`, `get_relevant_preferences`.
- A process-wide lock serializes `encode()` (the HF fast tokenizer isn't thread-safe).
- Any init failure → `enabled = False` (RAG becomes a no-op; the app still runs).

### `tools/__init__.py` — the tool framework
- `BaseTool` — abstract base: `name`, `category`, `description`, `parameters`, `risk(arguments)`, `validate_arguments()`, `async execute(**kwargs)`, `to_function_schema()`, and `enable_key` (= `category` or first token of `name`).
- `ToolRegistry` — register/get/list tools, build enabled schemas (filtered by `tools_enabled`), and `execute()`: the single gate that checks permission, tool mode and arguments, asks for approval by risk (`approval_policy`), and writes the audit entry.
- `current_approver` / `current_conversation` — context variables set per WebSocket run.
- `register_all_tools()` — instantiates and registers the 8 built-in tentacles (MCP tools are registered by `mcp_client`).

### `tools/_proc.py` — subprocess isolation
`sandbox_argv` (bubblewrap: read-only OS, writable workspace, private `/tmp`, new PID/net/IPC/UTS namespaces; fallback `unshare -r -n`), `with_group_limits` (`systemd-run --user --scope` with `TasksMax`/`MemoryMax`), rlimit helpers, `safe_env` (minimal environment), process-group kill, `isolation_status()` (reported by `/api/health`).

### `tools/*.py` — the tentacles
| File | Tool name | Category |
| :-- | :-- | :-- |
| `shell_tool.py` | `shell_execute` | `shell` |
| `file_tool.py` | `file_operations` | `file` |
| `web_tool.py` | `web_browse` | `web` |
| `code_tool.py` | `code_execute` | `code` |
| `search_tool.py` | `search_web` | `search` |
| `image_tool.py` | `image_generate` | `image` |
| `plan_tool.py` | `update_plan` | `plan` |
| `delegate_tool.py` | `delegate_task` | `delegate` |
| `../mcp_client.py` | `mcp_<server>_<tool>` | `mcp` |

Each is documented (params, returns, sandboxing) in **[Tools Reference](tools-reference.md)**.

### `tests/`
- `conftest.py` — adds backend to `sys.path`; sets a test session token and a temporary audit log; an autouse fixture points `OCTOPUS_WORKSPACE_DIR` at each test's `tmp_path`; a session guard fails the run if the real `data/` changes.
- `test_file_tool.py`, `test_memory.py`, `test_web_tool.py`, `test_tool_authorization.py`, `test_investigations.py`, `test_startup_regressions.py` — unit/integration tests.
- `test_stage1_hardening.py`, `test_stage2.py` — regression tests for the Dec 2026 audit fixes (access control, approval, sandbox, retry, budgets, audit, memory, browser sessions, MCP).
- `fake_mcp_server.py` — a tiny MCP server (modern / legacy protocol) used by the MCP tests.
- `frontend_regressions.cjs` (Node) and `frontend_browser.py` (real Chrome) — frontend checks.

Run with `cd backend && ../venv/bin/python -m pytest -q`.

---

## Frontend (`frontend/`)

Zero-build vanilla. Loaded via `<script type="module">`, so serve over HTTP (not `file://`) — normally by the backend itself.

### `index.html`
Markup only. Key regions: sidebar (`#sidebar`), main (`#welcome-screen`, `#chat-screen`), header model switcher (`#header-provider`, `#header-model`, `#refresh-models`), Agent Activity panel (`#activity-panel`, `#activity-plan`, `#activity-timeline`), plus `#activity-summary` (last turn) and `#activity-audit` (audit log), settings modal (provider cards, Tool Mode, API keys, Local Runtimes, system prompt, tentacle toggles incl. MCP, MCP server status `#mcp-status`, memory inspector `#memory-list`, temperature). Scripts `highlight.js`, `marked`, `DOMPurify` are served from `vendor/` with SRI hashes.

### `css/main.css`
The "deep-ocean" design system: CSS variables (`--ocean-*`, `--tentacle-*`, `--text-*`), layout, glassmorphism, animations, light theme (`[data-theme="light"]`), and the v3 additions (model switcher, activity panel, plan list, tentacle timeline).

### `js/app.js`
All client logic in one module:
- **State & init** — `state`, `els` (cached DOM refs), `DOMContentLoaded` bootstrap.
- **Session token** — `readSessionToken` (from `#token=`, stored in `localStorage`), `apiFetch` (adds `X-Octopus-Token`, shows `showTokenPrompt` on 401).
- **Config** — `loadConfig`, `applyConfig`, `saveConfigValue`, model discovery (`getModelsFor`, `populateModelSelects`, `setProvider`, `setModel`).
- **Conversations** — list/create/open/delete/rename/export.
- **WebSocket** — `connectWebSocket` (token as subprotocol), `sendMessage`, `stopStreaming`, `handleStreamEvent` (handles `text`/`tool_start`/`tool_result`/`approval_request`/`plan`/`retry`/`status`/`error`/`done`).
- **Rendering** — `renderMarkdown` (marked + DOMPurify), `enhanceCodeBlocks` (copy button + highlight), throttled streaming via `scheduleRender`.
- **Activity panel** — `renderPlan`, `addTimelineItem`, `updateTimelineItem` (with durations), `renderTurnSummary`, `loadAudit`, `TOOL_ICONS`.
- **Settings** — handlers for provider/model/tool-mode/toggles/keys/local endpoints, `loadMcpStatus`, `loadMemories` / `renderMemoryItem`.

> Adding a tool or provider? Jump to the [Development Guide](development.md).
