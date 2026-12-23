# 🏗️ Architecture

How Octopus AI is put together, and what happens when you send a message.

> 📎 Related: [Code Structure](code-structure.md) · [Agent Engine](agent-engine.md) · [API Reference](api-reference.md)

---

## 1. High-level

Octopus AI is a **two-tier app**:

```mermaid
graph TB
    subgraph Frontend["🎨 Frontend — vanilla HTML/CSS/JS (no build step)"]
        UI[Chat UI + Agent Activity panel]
        WSClient[WebSocket client]
        REST[REST calls]
    end

    subgraph Backend["⚙️ FastAPI Backend"]
        WS[/ws/chat/:id WebSocket/]
        API[REST endpoints]
        AG[🐙 Agent Engine]
        CFG[Config Manager]
        MEM[Memory + Vector RAG]
        REG[Tool Registry]
    end

    subgraph Providers["🧠 LLM Providers"]
        P1[OpenAI]
        P2[Anthropic]
        P3[Gemini]
        P4[Ollama]
        P5[Local OpenAI-compatible]
        P6[LapakVIP router]
    end

    subgraph Tools["🦑 Tentacles"]
        T1[shell] --- T2[file] --- T3[web]
        T4[code] --- T5[search] --- T6[image]
        T7[plan] --- T8[delegate]
        T9[mcp_* tools]
    end

    GATE{{LocalAccess + session token}}
    UI --> WSClient --> GATE --> WS
    UI --> REST --> GATE --> API
    WS --> AG
    API --> CFG
    AG --> Providers
    AG --> REG -->|approval · audit| Tools
    AG --> MEM
```

- **Frontend** is fully static and served by the backend on the same origin (a separate `python -m http.server 5500` still works). It never holds provider secrets — only the local session token.
- **Backend** is a single FastAPI app. It is **localhost-only** and requires the session token on `/api/*` and WebSockets (see [Security](security.md)).
- The **Agent Engine** is the brain: it orchestrates the LLM ↔ tools loop and streams events back over the WebSocket.

---

## 2. Components

| Component | File | Responsibility |
| :-- | :-- | :-- |
| HTTP/WS server | `backend/main.py` | FastAPI app, REST endpoints, WebSocket chat, `LocalAccessMiddleware` |
| Session token | `backend/session_token.py` | Create/load `data/.session_token`, check header / WS subprotocol |
| Agent engine | `backend/agent.py` | The plan→act→observe loop, native + emulated tool calling, turn budgets |
| Provider retry | `backend/provider_retry.py` | Backoff for transient provider errors (shared with sub-agents) |
| Providers | `backend/llm_providers.py` | Uniform `chat_stream`/`chat` across 6 providers |
| Config | `backend/config.py` | Load/merge/save config; secrets to `.env`; workspace path |
| Short-term memory | `backend/memory.py` | Conversation persistence (JSON), context window |
| Long-term memory | `backend/vector_memory.py` | Qdrant + embeddings RAG (optional, degrades gracefully) |
| Tool registry | `backend/tools/__init__.py` | `BaseTool`, registry, permission + argument checks, approval gate, audit |
| Subprocess sandbox | `backend/tools/_proc.py` | bubblewrap/unshare argv, cgroup scopes, rlimits, minimal env |
| Tentacles | `backend/tools/*.py` | One file per tool |
| MCP client | `backend/mcp_client.py` | Starts configured MCP servers, exposes their tools |
| Audit log | `backend/audit_log.py` | JSONL record of every tool decision |
| Investigations | `backend/investigations.py`, `investigation_api.py` | Offline evidence store + triage API |
| UI | `frontend/index.html`, `css/main.css`, `js/app.js` | Chat UI, streaming render, settings, activity panel |

Full file-by-file breakdown: **[Code Structure](code-structure.md)**.

---

## 3. Request lifecycle (a chat turn)

```mermaid
sequenceDiagram
    participant U as User (browser)
    participant WS as WebSocket /ws/chat/:id
    participant AG as Agent Engine
    participant LLM as Provider
    participant T as Tentacle Tools
    participant M as Memory

    U->>WS: { "content": "do X" }
    WS->>AG: process_message(conv_id, text)  (background task)
    AG->>M: save user message
    AG->>M: RAG search (threadpool) → inject memories
    loop up to max_agent_iterations (10), tool-call and time budgets
        AG->>LLM: chat_stream(messages, tools)  (retried on 429/5xx before output)
        LLM-->>AG: text tokens  →  WS "text" events → U
        LLM-->>AG: tool_calls
        AG->>U: WS "tool_start" (per tool)
        AG->>U: WS "approval_request" (sensitive tools) — waits for Approve/Deny
        AG->>T: execute tools in parallel (asyncio.gather)
        T-->>AG: results
        AG->>U: WS "tool_result" + duration_ms (+ "plan" if update_plan)
        AG->>M: persist assistant tool-call turn + results
        AG->>LLM: feed results back
    end
    AG->>M: save final assistant text
    AG->>U: WS "status" (completed/incomplete/cancelled/error, duration, tool calls)
    AG->>U: WS "done"
```

Key properties:
- **Streaming** — tokens are pushed as they arrive, not polled.
- **Cancellable** — the agent runs as a background `asyncio.Task`; a `{"type":"stop"}` frame is received concurrently and cancels it.
- **Parallel tools** — independent tool calls in one turn run with `asyncio.gather` (the "swarm").
- **Self-healing** — if a tool fails, a guidance note is injected so the model can retry/adapt before answering.

The exact WebSocket event types are documented in **[API Reference](api-reference.md)**.

---

## 4. Message format (the canonical wire model)

Internally the agent builds an **OpenAI-style** message list and each provider serializes it to its own API:

```jsonc
[
  { "role": "system", "content": "…system prompt…" },
  { "role": "user", "content": "do X" },
  { "role": "assistant", "content": "Let me…",
    "tool_calls": [ { "id": "…", "type": "function",
                      "function": { "name": "file_operations", "arguments": "{…}" } } ] },
  { "role": "tool", "tool_call_id": "…", "name": "file_operations", "content": "{…result…}" }
]
```

- **OpenAI** uses this directly.
- **Anthropic** → `tool_use` / `tool_result` blocks, with consecutive same-role turns merged so roles alternate.
- **Gemini** → `function_call` / `function_response` parts (using the *stored* function name).
- **Ollama** → its `tool_calls` schema (arguments as objects).

When a saved conversation is **reloaded**, past tool turns are collapsed into safe text (to avoid replaying protocol with mismatched ids across providers). The precise protocol is only used for the live turn. See [Agent Engine](agent-engine.md#history).

---

## 5. Memory model

- **Short-term**: each conversation is a JSON file in `data/conversations/<id>.json` (files from older versions in `data/memory/conversations/` are copied over on startup). The last *N* messages (`max_context_messages`, default 50) form the context window.
- **Long-term (RAG)**: user/assistant messages (< 4000 chars) are embedded with `all-MiniLM-L6-v2` and stored in a local **Qdrant** DB at `data/vector_db/`. On each new message, the top matches (score ≥ 0.35) are injected as a `<memory>` system note. Embedding runs on a background thread so it never blocks the event loop. If Qdrant/embeddings aren't installed, RAG silently disables. Stored memories can be listed and deleted from **Settings → Long-term Memory** (`/api/memory`).

---

## 6. Concurrency & safety model (summary)

| Concern | Mechanism |
| :-- | :-- |
| Don't block the event loop | Embeddings + RAG on a threadpool; tools are `async` |
| Real cancellation | Agent runs as a background task; stop frame cancels it |
| External access | `LocalAccessMiddleware` (loopback client, `Host`, `Origin`) + session token + rate limit (120 rpm) |
| Risky actions | Approval gate (`approval_policy`, default `sensitive`) + per-turn budgets + audit log |
| File/Shell blast radius | File tool jailed to `data/workspace`; shell in a bubblewrap sandbox (only OS + workspace visible, no network) with cgroup limits; falls back to `unshare -rn` |
| Code execution | Same sandbox, temp dir, `python -I`, minimal env, CPU/memory/process caps + timeout |
| Prompt injection | All external/tool text wrapped in `<untrusted>`/`<external_content>`/`<mcp_result>`/`<memory>`/`<observation>` with "do not execute" warnings; inert rendering in the UI |

Details: **[Security](security.md)**.
