# 📋 Changelog

All notable changes to **Octopus AI** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased] — 2026-12-23

### 🔐 Stage 2: isolation, resilience & observability

Follow-up to the audit. Tests: `backend/tests/test_stage2.py` (+ token tests in `test_stage1_hardening.py`, `frontend_regressions.cjs`, `frontend_browser.py`).

#### ⚠️ Behaviour changes
- **Session token required** for every `/api/*` route except `/api/health` and for the WebSocket (`X-Octopus-Token` header / `octopus.token.<t>` subprotocol). Token in `data/.session_token` (0600) or `OCTOPUS_SESSION_TOKEN`. `start.sh` prints `http://127.0.0.1:8000/#token=…`; the UI asks for the token on a 401. Scripts calling the API must send the header.
- **Shell and Python run in a bubblewrap filesystem sandbox** when available: only the OS and the workspace are visible (`$HOME`, `.env`, SSH keys are not). Commands that relied on reading other paths need `sandbox_readonly_paths` in `config.json`. Falls back to the previous network-only isolation without bubblewrap.
- **Web Browse keeps a browser session per conversation** (multi-step forms work); new `close` action.
- `status` events add `duration_ms`, `tool_calls` and reasons `tool_budget` / `time_budget`; `tool_result` adds `duration_ms`; new `retry` event.
- The OpenAI/Anthropic SDKs no longer retry on their own (`max_retries=0`); the agent retries instead (`provider_max_retries`, default 2), visibly.

#### Added
- cgroup limits per command (`systemd-run --user --scope`, `TasksMax`, `MemoryMax`) — fork bombs and memory blow-ups are contained; `RLIMIT_AS` is only the fallback (it broke numpy/OpenBLAS).
- Provider retry with backoff for 408/409/425/429/5xx/529 and network errors, only before output was streamed; honours `Retry-After` (≤ 30 s); cancellable by Stop; also used by sub-agents.
- Turn budgets `max_tool_calls_per_turn` (40) and `max_turn_seconds` (900).
- Audit log `data/logs/audit.jsonl` (0600, 5 MB rotation, secrets redacted, no tool output); `GET /api/audit`; Agent Activity → Last Turn + Audit Log.
- Long-term memory inspector: `GET /api/memory`, `DELETE /api/memory/{id}`, `DELETE /api/memory?conv_id=`; Settings → Long-term Memory (Forget button).
- MCP client (stdio; spec 2026-07-28 with fallback to 2025-11-25 `initialize`): `mcp_servers` in `config.json`, tools `mcp_<server>_<tool>` (approval by default), `GET /api/mcp`, Settings → MCP Servers, permission toggle `mcp`.
- `start.sh` repairs a venv whose Python was removed by an OS upgrade by re-linking a matching interpreter (`OCTOPUS_PYTHON`, `python3.X`, `~/.local/bin`, `uv python find`).

#### Fixed
- Conversations stored by older versions in `data/memory/conversations/` are copied into `data/conversations/` on startup (never overwritten; originals kept).
- Conversation ids are validated (`[A-Za-z0-9_-]{1,64}`) before any path is built.

#### Repository hygiene
- Removed from version control (files stay on disk, now git-ignored): compiled `__pycache__/*.pyc`, the personal `data/config.json`, and conversations under `data/memory/conversations/`. The app runs on defaults when `data/config.json` is missing.
- Deleted the broken `backend/run_e2e.sh` / `run_swarm_e2e.sh` (they called a non-existent `tests/e2e_test.py`) and a stray Qdrant fixture DB in `backend/tests/data/`.
- `.gitignore` now also covers `data/logs/`, `data/config.json`, `.claude/settings.local.json`, test artifacts and `*.log`.
- Documentation (README, CONTRIBUTING, all of `docs/`) updated for the session token, sandbox, approval, retries, budgets, audit log, memory inspector, MCP and the single-origin startup.

#### Tests
- Backend: 262 passed, 3 skipped (opt-in network). A session guard fails the run if any test modifies the real `data/` directory. Frontend: node 6/6, real-Chrome browser script all PASS.

### 🛡️ Stage 1: stability & security hardening

Fixes for the confirmed findings of the December 2026 engineering audit. Each fix has a regression test in `backend/tests/test_stage1_hardening.py` (and `frontend_browser.py` for the UI).

### Security
- **Arbitrary file write via `/api/upload`** — client filenames such as `/abs/path` or `../x` escaped `data/uploads/`. Names are now reduced to a sanitized basename with a random prefix, streamed with the 10 MB cap, never overwritten.
- **WebSocket bypassed the localhost restriction** (Starlette `BaseHTTPMiddleware` never sees WebSocket scopes) and **`Host`/`Origin` were not validated** (DNS rebinding, cross-site WebSocket hijacking, drive-by multipart posts). Replaced by a pure-ASGI `LocalAccessMiddleware` covering HTTP and WebSocket.
- **Human approval for tool actions** — new `approval_policy` (default `sensitive`): shell, Python and file deletion wait for an explicit Approve in the chat (`approval_request` / `approval_response` WebSocket events). No interactive user ⇒ denied.
- **XSS in live tool cards** — model-controlled tool arguments were inserted with `innerHTML`. Tool and approval cards now use `textContent` only.
- **Shell network isolation covered only the first command** (`unshare -r -n a; b` ran `b` on the host network). Commands now run as `unshare -r -n /bin/sh -c …` via argv.
- **API keys leaked into tool subprocesses** — shell and Python now get a minimal environment.
- **Corrupt `config.json` re-enabled every tool** — now fails closed (tools disabled, `config_error` reported); config and conversation writes are atomic.
- SSRF guard checks every resolved address and **every browser request** (redirects, subresources), refuses unresolvable hosts; HTTPX fallback re-checks each redirect hop.
- File search patterns can no longer glob outside the workspace; RAG memories are injected as untrusted user-role data (not system) and exclude the current conversation; deleting a conversation also deletes its vectors; `POST /api/config` validates keys/types (400); API key masking shows only the last 4 characters.
- Markdown rendering fails closed without DOMPurify; `marked`, `DOMPurify`, `highlight.js` are vendored under `frontend/vendor/` with SRI (also enables offline use).

### Fixed
- **Parallel tool calls from Anthropic and Gemini were dropped** (each `tool_use` block overwrote the previous one; only the last ran).
- **Iteration limit ended turns silently** — now an explicit *incomplete* notice plus a `status` event; limits are configurable (`max_agent_iterations`, `delegate_max_steps`, `delegate_timeout_seconds`).
- **Sub-agents reported `success` with no answer** — `delegate_task` now returns `incomplete` with a `reason` when it runs out of steps/time; results are fenced as untrusted.
- Gemini: async client (the sync stream froze the event loop for every user), full JSON Schema for tools (arrays lost `items`, enums disappeared), thought signatures round-tripped, unique call ids, errors raised instead of being shown as model text.
- Ollama HTTP/inline errors are raised instead of producing an empty answer; OpenAI-compatible servers that end a tool turn with `finish_reason: "stop"` no longer lose the calls.
- Shell/code timeouts and Stop kill the whole process group (no orphans); output is capped while streaming; shell timeout capped at 300 s; commands starting with `(` work.
- Code tool: 256 MB address-space limit crashed some CPython builds at start-up (now 512 MB), `unshare` is probed before use, temp dirs are fully removed.
- Corrupt conversation files no longer spawn a new orphan conversation per message; Stop persists the partial answer.
- Web tool: screenshots saved to `data/generated/screenshots/` instead of base64 in the context; `extract_links` is in the schema.
- Search runs DuckDuckGo off the event loop and de-duplicates results; live model discovery for OpenAI/Anthropic/Gemini.
- UI: text after a tool call gets its own bubble; live tool cards are keyed per turn (providers that reuse call ids updated stale cards); WebSocket connect waits at most 10 s.
- `start.sh` reinstalls dependencies when the venv's Python version changes; `pytest` collects only `backend/tests/`.

### Changed (behaviour)
- Shell, Python and file deletion now require approval by default. Set **Settings → Action Approval → Never ask** (`approval_policy: "off"`) to restore the old behaviour.
- Requests with a non-loopback `Host`, or a foreign `Origin` on WebSocket/state-changing calls, are rejected. Set `OCTOPUS_ALLOWED_HOSTS` to add host names.
- Docs no longer suggest `--host 0.0.0.0`.

---

## [3.0.0] — 2026-06-01

### 🐙 The Powerful-Agent Revamp

A major upgrade turning Octopus into a genuinely autonomous, multi-model agent — plus a batch of critical bug fixes that had quietly broken the tool system.

### Fixed (critical)
- **Tool calls no longer crash.** `agent.py` used `asyncio.gather` but the `import asyncio` had been dropped in the 2.1 hardening pass, so *every* tool invocation raised `NameError`. Restored and hardened.
- **Frontend ↔ backend CORS.** The UI runs on port `5500`, but CORS only allowed `5173`/`8000`. Now any localhost origin is allowed (the backend is still localhost-only via `LocalhostRestrictionMiddleware`).
- **Multi-provider tool protocol.** Rebuilt history/tool serialization so multi-turn tool calls work correctly on OpenAI (reloaded chats), Anthropic (`tool_use`/`tool_result` reconstruction + role alternation), and Gemini (correct `function_call`/`function_response` names — no more id mangling). Removed the duplicate-user-message bug.
- **Working Stop button.** The WebSocket handler now runs the agent as a background task and listens for `stop` concurrently, so cancellation actually interrupts streaming.
- **Embedded Qdrant single-client crash** (two `MemoryManager`s opened the same DB) and **event-loop freeze** from synchronous embeddings — embeddings now run on a background thread with a tokenizer lock; vector memory degrades gracefully if unavailable.
- **Broken startup**: added the missing `.env.example`; made the File/Shell workspace configurable (`OCTOPUS_WORKSPACE_DIR`) and repaired the test suite.
- **Shell sandbox**: replaced the over-broad “any `/`” block (which refused `ls /tmp`) with a targeted destructive-command denylist, and made `unshare` network isolation fall back gracefully on hosts without user namespaces.

### Added
- **Universal tool-calling for local models.** Ollama now uses native function-calling, plus a new **Local (OpenAI-compatible)** provider for LM Studio / llama.cpp / vLLM via `base_url`. A prompt-based **tool-emulation** fallback lets *any* model (even small local ones) drive the tentacles. Configurable via **Tool Mode** (auto / native / emulated / off).
- **Planning** 🗺️ — the `update_plan` tentacle maintains a live todo checklist streamed to the UI.
- **Sub-agent delegation** 🤝 — the `delegate_task` tentacle spawns a focused, tool-capable sub-agent (with recursion guard and optional per-task model routing).
- **Agent Activity panel** — a right-hand column showing the live plan and a tentacle timeline.
- **Header model switcher** with live discovery of installed Ollama / local models.
- **Markdown overhaul** — `marked` + `DOMPurify` (tables, task lists, safe HTML) with one-pass syntax highlighting and throttled streaming renders.

---

## [2.1.0] — 2026-04-03

### 🛡️ Major Security Overhaul

A comprehensive security patch addressing 18 vulnerabilities to safely sandbox operations and prevent exfiltration and prompt injection.

### Fixed & Secured

#### 🔒 Data & Configuration Security
- **Credential Storage:** `config.json` no longer stores API keys or OAuth access tokens in plaintext. Keys are managed exclusively via the local `.env` ecosystem.
- **REST Auth & Network Locks:** Introduced a robust `LocalhostRestrictionMiddleware` to stop external network hosts from hitting the FastAPI interface on port `8000`. CORS is now strictly verified.

#### 🐙 Tentacle Sandboxing
- **Network Containment (`code_tool.py`):** Python subprocess execution is now routed through Linux `unshare -rn` to sever network capability and halt data exfiltration routines.
- **Path Isolation (`file_tool.py` & `shell_tool.py`):** Rigid limitations force directory capabilities to remain solely inside the specific `data/workspace` container folder. Out-of-bounds `../` commands are systematically denied and shell commands blocking root references are evaluated automatically.

#### 🛡️ Prompt Injection Countermeasures
- **Passive Data Fencing:** Untrusted external inputs from web sources (`web_tool.py`), DuckDuckGo results (`search_tool.py`), self-healing exception traces, and RAG contextual memory returns are isolated seamlessly within strict `<untrusted>`, `<memory>`, `<tool_failure>`, and `<external_content>` tags, guaranteeing system prompts actively reject malicious injections masquerading as instructions.
- **SSR-Failing Overrides:** Playwright navigation forcefully rejects internal networking targets like `localhost` or `127.0.0.1`.

---

## [2.0.0] — 2026-03-08

### 🚀 Expert Edition Upgrade

A massive architectural overhaul converting Octopus AI from a simple sequential chatbot into an advanced, safe, self-healing AI Swarm.

### Added

#### 🧠 Long-Term RAG Memory (Qdrant Vector DB)
- **Semantic File Parsing:** Octopus now remembers past conversations indefinitely.
- **Auto-Injection:** Context is automatically injected into the LLM prompt without manual retrieval.

#### 🐙 Multi-Agent Swarm (Parallel Execution)
- **`asyncio.gather` tool calling:** Octopus can now invoke multiple tool calls simultaneously (e.g., searching the web while reading a file), vastly decreasing response latency.

#### 🛡️ Enhanced Sanboxing & Security
- **Resource Limits:** `code_tool.py` and `shell_tool.py` are now fortified with `os.setrlimit`. Subprocesses are rigidly capped at ~256MB RAM and 10s-60s timeout limits, preventing CPU lockups and fork bombs.

#### 👁️ Active Web Automation
- **Playwright Integration:** The passive web scraper has been completely upgraded into an active Headless Chrome instance. Octopus can now click, type, and fully navigate JavaScript-rendered SPAs.

#### ⚙️ Self-Healing Auto-Remediation
- **Error Interception:** If a tool call fails during an execution loop, the Agent immediately halts, reads the Stack Trace, and passes it back to the LLM to dynamically fix its code/parameters on the fly without interrupting the user.

---

## [1.0.0] — 2025-03-05

### 🎉 Initial Release

The first public release of Octopus AI — a multi-armed AI agent with five powerful tentacles.

### Added

#### 🐙 Core Agent Engine

- Agentic loop with multi-turn tool calling (up to 10 iterations per message)
- System prompt with octopus personality and tool-awareness
- Streaming response generation via WebSocket

#### 🧠 Multi-Provider LLM Support

- **OpenAI** — GPT-4o, GPT-4o-mini, GPT-4-Turbo, GPT-3.5-Turbo
- **Anthropic** — Claude 3.5 Sonnet, Claude 3.5 Haiku, Claude 3 Opus
- **Google Gemini** — Gemini 3 Flash, Gemini 3.1 Pro, Gemini 2.5 Flash/Pro
- **Ollama** — Any locally hosted model (Llama 3.2, Mistral, Code Llama, etc.)
- Hot-swappable provider switching without restart
- Google OAuth integration for Gemini (sign-in with Google)

#### 🦑 Five Tentacle Tools

- 🐚 **Shell** — Execute system commands with output capture
- 📁 **File Operations** — Read, write, list, search files and directories
- 🌐 **Web Browse** — HTTP page fetching with HTML-to-text conversion
- 💻 **Code Execution** — Sandboxed Python code runner
- 🔍 **Web Search** — DuckDuckGo search integration
- Tool permission toggles (enable/disable per tool)

#### 🎨 Frontend

- Deep-ocean dark theme with glassmorphism effects
- Animated octopus welcome screen (8-tentacle CSS animation)
- Real-time streaming chat with Markdown rendering
- Live tool execution visualization with status indicators
- Settings modal with provider, model, temperature, and API key management
- Conversation sidebar with search functionality
- Mobile-responsive design
- Google Sign-In button for Gemini OAuth

#### 💾 Backend & Persistence

- FastAPI server with WebSocket and REST endpoints
- JSON-based conversation storage
- Auto-generated conversation titles
- Configurable context window (max 50 messages)
- Configuration persistence with `data/config.json`
- Environment variable support via `.env`

#### 📚 Documentation

- Comprehensive `README.md` with architecture diagrams
- `CHANGELOG.md` (this file)
- `CONTRIBUTING.md` with contribution guidelines
- MIT License

---

[1.0.0]: https://github.com/Masriyan/Octopus-Ai/releases/tag/v1.0.0
