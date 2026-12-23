# ⚙️ Configuration Reference

Every configuration key, where it lives, and how it's loaded.

> 📎 Related: [Providers & Models](providers-and-models.md) · [Security](security.md) · [User Guide](user-guide.md#5-settings-reference-in-app)

---

## Where configuration lives

| Location | Holds | Committed? |
| :-- | :-- | :-- |
| `.env` | **Secrets**: API keys, local key, runtime URLs (optional) | ❌ git-ignored |
| `data/config.json` | Non-secret preferences (provider, model, toggles, …) | ❌ git-ignored |
| Environment variables | Overrides for `.env`/defaults | n/a |
| In-app **Settings** | Friendly editor that writes to the above via the API | n/a |

**Golden rule:** API keys are **never** written to `config.json`. `save_config()` strips them — keys go to `.env`. `load_config()` always reads keys fresh from the environment.

---

## `.env` keys

From `.env.example`:

```bash
# Cloud providers
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
GEMINI_API_KEY=

# LapakVIP Router (OpenAI-compatible aggregator, keys look like "lv-...")
LAPAKVIP_API_KEY=
LAPAKVIP_BASE_URL=https://router.lapakvip.com/api/v1

# Local runtimes
OLLAMA_BASE_URL=http://localhost:11434
LOCAL_OPENAI_BASE_URL=http://localhost:1234/v1
LOCAL_OPENAI_API_KEY=not-needed
# LOCAL_OPENAI_MODEL=

# (optional) extra CORS origins if serving the UI elsewhere
# EXTRA_CORS_ORIGINS=
```

| Env var | Used for |
| :-- | :-- |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` | Cloud provider auth |
| `LAPAKVIP_API_KEY` | LapakVIP Router auth (`lv-…`) |
| `LAPAKVIP_BASE_URL` | Router endpoint (default `https://router.lapakvip.com/api/v1`) |
| `OLLAMA_BASE_URL` | Ollama endpoint (default `http://localhost:11434`) |
| `LOCAL_OPENAI_BASE_URL` | OpenAI-compatible local server (default `http://localhost:1234/v1`) |
| `LOCAL_OPENAI_API_KEY` | Key for that server (most need none → `not-needed`) |
| `LOCAL_OPENAI_MODEL` | Default model name for the Local provider |
| `OCTOPUS_WORKSPACE_DIR` | **Sandbox root** for File/Shell tools (default `data/workspace`) |
| `OCTOPUS_SESSION_TOKEN` | Fixed API session token instead of `data/.session_token` (32–128 chars `[A-Za-z0-9_-]`) |
| `OCTOPUS_CHROMIUM_PATH` | Browser binary for Web Browse if the Playwright-bundled Chromium is missing |
| `OCTOPUS_AUDIT_LOG` | Path of the audit log (default `data/logs/audit.jsonl`) |
| `OCTOPUS_PYTHON` | Interpreter `start.sh` uses to create or repair `venv/` |
| `OCTOPUS_ALLOWED_HOSTS` | Extra comma-separated `Host` names accepted besides `127.0.0.1`/`localhost`/`[::1]` (DNS-rebinding guard) |

---

## `config.json` keys

The full default shape (`DEFAULT_CONFIG` in `config.py`):

```jsonc
{
  "llm_provider": "openai",          // openai | anthropic | gemini | ollama | local | lapakvip
  "model": "gpt-4o-mini",            // model id for the active provider
  "api_keys": {                       // returned MASKED by the API; persisted to .env
    "openai": "", "anthropic": "", "gemini": "", "lapakvip": ""
  },
  "ollama_base_url": "http://localhost:11434",
  "local_openai_base_url": "http://localhost:1234/v1",
  "local_openai_api_key": "",
  "local_openai_model": "",
  "lapakvip_base_url": "https://router.lapakvip.com/api/v1",
  "tool_mode": "auto",               // auto | native | emulated | off
  "tools_enabled": {                  // per-category toggles
    "shell": true, "file": true, "web": true, "code": true,
    "search": true, "image": true, "plan": true, "delegate": true
  },
  "approval_policy": "sensitive",    // sensitive | destructive | off — see security.md
  "approval_timeout_seconds": 300,   // unanswered approval = denied (10..3600)
  "max_agent_iterations": 10,        // agent steps per turn (1..50, server-clamped)
  "delegate_max_steps": 5,           // sub-agent steps (1..20)
  "delegate_timeout_seconds": 300,   // sub-agent wall clock (10..1800)
  "provider_max_retries": 2,         // transient provider errors: 429/5xx/network (0..5)
  "max_tool_calls_per_turn": 40,     // per user message (1..200)
  "max_turn_seconds": 900,           // per user message, checked between steps (30..7200)
  "audit_log": true,                 // data/logs/audit.jsonl
  "sandbox_readonly_paths": [],      // config.json only: extra paths the shell sandbox may READ
  "mcp_servers": {},                 // config.json only: external MCP tool servers (see below)
  "max_context_messages": 50,        // context window size
  "temperature": 0.7,                // 0.0 (focused) .. 1.0 (creative)
  "theme": "dark-ocean",
  "system_prompt": ""                // empty = use the built-in SYSTEM_PROMPT
}
```

### Key notes

| Key | Notes |
| :-- | :-- |
| `llm_provider` | Which provider the agent uses. Switch live; no restart. |
| `model` | For `ollama`/`local`, models are discovered live (header ⟳). |
| `tool_mode` | `auto` = native tools when supported, else prompt emulation. See [Providers](providers-and-models.md#tool-modes). |
| `tools_enabled` | Keys are tool **categories** (= `BaseTool.enable_key`). A missing key defaults to enabled. |
| `approval_policy` | Which risk classes wait for your Approve: `sensitive` (shell, code, file delete — default), `destructive` (file delete only), `off` (never; not recommended). |
| `max_agent_iterations` | When reached, the turn ends with an explicit **incomplete** notice and `status` event instead of silently stopping. |
| `delegate_*` | Budgets for `delegate_task`; a sub-agent that hits them reports `status: "incomplete"` with a `reason`. |
| `provider_max_retries` | Retries happen only before any text was streamed, with exponential backoff (honours a `Retry-After` ≤ 30 s); the UI shows a toast per retry. The OpenAI/Anthropic SDKs' own retries are disabled so errors are not retried 3×3 times. |
| `max_tool_calls_per_turn` / `max_turn_seconds` | Turn budgets: when exhausted the turn ends with an explicit *incomplete* notice and `status.reason` = `tool_budget` / `time_budget`. Calls beyond the budget get a `tool_budget_exhausted` result. |
| `audit_log` | One JSON line per tool call in `data/logs/audit.jsonl` (see [Security](security.md#audit-log)). |
| `sandbox_readonly_paths` | Absolute paths the shell sandbox may read in addition to the OS (e.g. a dataset folder). Editable only in `config.json`. |

### `mcp_servers` (config.json only)

```jsonc
"mcp_servers": {
  "notes": {
    "command": "npx",                                   // executable (required)
    "args": ["-y", "@modelcontextprotocol/server-filesystem", "/home/me/notes"],
    "env": {"SOME_TOKEN": "…"},                         // extra environment for this server only
    "risk": "sensitive",                                // read | reversible | sensitive | destructive
    "timeout": 60,                                      // seconds per call
    "enabled": true
  }
}
```

Servers start in the background at launch (stdio transport; MCP 2026-07-28 with automatic fallback to the 2025-11-25 `initialize` handshake for older servers). Their tools appear as `mcp_<server>_<tool>`, are controlled by the **MCP Server Tools** toggle, and need approval by default. Status: Settings → MCP Servers, or `GET /api/mcp`. A crashed server is restarted once on the next call.

`POST /api/config` validates input: unknown keys, `api_keys`, `mcp_servers`, `sandbox_readonly_paths`, wrong types and invalid enum values are rejected with **400**. A corrupt `config.json` **fails closed** — all tools are disabled and `GET /api/config` returns `config_error` — until the file is fixed or re-saved; writes are atomic.
| `max_context_messages` | How many recent messages are replayed to the model. |
| `system_prompt` | Overrides the default personality entirely when non-empty. |

---

## How config is loaded & merged

```text
DEFAULT_CONFIG
   ⊕ data/config.json (if present)      → shallow merge
   ⊕ tools_enabled (deep-merged)        → missing toggles default to True
   ⊕ api_keys from environment (always) → never trust on-disk keys
= effective config
```

- `update_config(updates)` deep-merges dict values and saves.
- Editing `config.json` by hand is fine for non-secret keys; restart not required for most values (read per request), but secrets must be in `.env`/env.

---

## Tuning cheatsheet

| Want to… | Change |
| :-- | :-- |
| Use a different default model | `model` (or pick it in the header switcher) |
| Make small/local models use tools | `tool_mode: "emulated"` |
| Disable a risky tool | set its `tools_enabled.<category>` to `false` |
| Give the agent a different persona/policy | `system_prompt` |
| Remember more/less history | `max_context_messages` |
| Point File/Shell at a project folder | `OCTOPUS_WORKSPACE_DIR=/path/to/project` |
| More deterministic answers | lower `temperature` |
