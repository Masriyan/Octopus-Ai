# 🦑 Tools Reference (Tentacles)

The eight tentacles, their parameters, what they return, and how they're sandboxed. Then: how to add your own.

> 📎 Related: [Agent Engine](agent-engine.md) · [Security](security.md) · [Code Structure](code-structure.md#toolspy--the-tentacles)

---

## The `BaseTool` contract

Every tool subclasses `BaseTool` (`backend/tools/__init__.py`):

```python
class BaseTool(ABC):
    name: str = ""          # unique, e.g. "file_operations"
    category: str = ""      # permission key; defaults to name.split("_")[0]
    description: str = ""   # the model reads this to decide when to call
    parameters: dict = {}   # JSON Schema for the arguments
    async def execute(self, **kwargs) -> dict: ...
```

- The model sees `to_function_schema()` (OpenAI function format).
- `enable_key` (= `category` or first name token) maps to a `tools_enabled` toggle.
- By convention, `execute` returns a dict with a `status` of `success` / `error` / `blocked` / `timeout` (and `incomplete` for `delegate_task` runs that hit a budget).
- Override `risk(arguments)` to return `read` / `reversible` / `sensitive` / `destructive`; the registry asks the user before `sensitive`/`destructive` calls (see [Security](security.md#action-approval-human-in-the-loop)). The default is `read`.

---

## 🐚 `shell_execute` — Shell
Run a shell command inside the sandboxed workspace.

| Param | Type | Default | Notes |
| :-- | :-- | :-- | :-- |
| `command` | string | — | required |
| `cwd` | string | workspace root | must resolve **inside** the workspace |
| `timeout` | int | 30 | seconds, clamped 1–300 |

- Starts in `data/workspace` (or `OCTOPUS_WORKSPACE_DIR`). CWD outside it is rejected.
- **Requires approval** (risk `sensitive`).
- With bubblewrap: runs in a filesystem sandbox — the OS read-only, the workspace read-write, private `/tmp`, no network, own PID namespace. `$HOME` and the repo are invisible; grant extra read-only paths with `sandbox_readonly_paths`. Without bubblewrap: network severed via `unshare -r -n` when available.
- A **destructive-command denylist** blocks `rm -rf /`, fork bombs, `mkfs`, `dd` to disks, shutdown, etc. (best effort — the sandbox and approval are the real controls).
- Resource caps: cgroup `TasksMax=128`, `MemoryMax=1024M` when systemd user scopes exist (else ~512 MB address-space rlimit), 60 s CPU. Output truncated (stdout 10k / stderr 5k).
- Returns: `{status, stdout, stderr, exit_code, command}`.

## 📁 `file_operations` — Files
Read/write/edit/list/search files in the workspace.

| Param | Type | Notes |
| :-- | :-- | :-- |
| `operation` | enum | `read`, `read_lines`, `write`, `edit`, `list`, `search`, `info`, `mkdir`, `delete` |
| `path` | string | relative → resolved under the workspace; absolute must stay inside it |
| `content` | string | for `write`/`edit` |
| `replace_text` | string | for `edit` (exact match) |
| `start_line`/`end_line` | int | for `read_lines` (1-indexed, inclusive) |
| `pattern` | string | for `search` (glob, recursive) |

- All paths are jailed to the workspace ("Access denied" otherwise).
- `read` caps at 500 KB; `list` caps at 100 entries; `search` caps at 50 matches.
- `delete` removes files only (directories must go via shell — a safety measure).

## 🌐 `web_browse` — Web
Actively browse with a headless browser (Playwright), returning the page as Markdown.

| Param | Type | Notes |
| :-- | :-- | :-- |
| `url` | string | required |
| `action` | enum | `navigate` (default), `click`, `fill`, `press`, `screenshot`, `close` |
| `selector` | string | for click/fill/press |
| `text` | string | text to type / key to press |
| `wait_for` | string | selector to wait for before returning |

- SSRF-guarded: refuses `localhost`/private IPs/`file:`/`ftp:`.
- Strips scripts/nav/footer; converts to Markdown (≤ 20k chars), wrapped in `<external_content>` (untrusted).
- Falls back to a simple HTTPX fetch if Playwright isn't installed (`playwright install chromium`).
- `screenshot` returns a base64 JPEG.
- **Persistent session:** each conversation keeps its own isolated browser context (cookies, form state), so `navigate` → `fill` → `click` across separate calls act on the same page. Non-`navigate` actions only reload when `url` differs from the current page. `close` ends the session; idle sessions close after 5 minutes (max 3 at once).
- Browser: Playwright's bundled Chromium, else installed Google Chrome, else `OCTOPUS_CHROMIUM_PATH` / `chromium`.

## 💻 `code_execute` — Code
Run Python in a locked-down subprocess.

| Param | Type | Default | Notes |
| :-- | :-- | :-- | :-- |
| `code` | string | — | required |
| `timeout` | int | 10 | clamped 1–30 s |

- Runs `python -I` in a fresh temp dir inside the same bubblewrap sandbox as the shell (only the OS, the Python installation and the temp dir are visible; no network); `unshare -r -n` fallback.
- Resource caps: cgroup `TasksMax=32` / `MemoryMax=512M` (fallback rlimits: ~512 MB, 10 processes), 10 s CPU, no core dumps; minimal environment; requires approval.
- Returns `{status, stdout, stderr, exit_code}` (signal kills are reported).

## 🔍 `search_web` — Search
DuckDuckGo text search.

| Param | Type | Default |
| :-- | :-- | :-- |
| `query` | string | — |
| `max_results` | int | 5 (max 10) |

- Titles/snippets are wrapped in `<untrusted>` tags (passive data).

## 🎨 `image_generate` — Image
Generate an image with OpenAI DALL·E 3.

| Param | Type | Default |
| :-- | :-- | :-- |
| `prompt` | string | — |
| `size` | string | `1024x1024` (or `1024x1792`, `1792x1024`) |
| `quality` | string | `standard` or `hd` |

- Requires an OpenAI API key. Saves the PNG under `data/generated/` and returns the path + revised prompt.

## 🗺️ `update_plan` — Plan
Maintain a live todo checklist (streamed to the Agent Activity panel).

| Param | Type | Notes |
| :-- | :-- | :-- |
| `steps` | array | each `{title, status}` where status ∈ `pending`/`in_progress`/`done`; **send the full list each time** |

- Returns the normalized plan + a `done/total` summary.
- When called, the agent also emits a `{"type":"plan","steps":[…]}` WebSocket event.

## 🤝 `delegate_task` — Delegate
Spawn a focused sub-agent for an isolated sub-task.

| Param | Type | Notes |
| :-- | :-- | :-- |
| `objective` | string | required; self-contained goal |
| `context` | string | optional background |
| `model` | string | optional per-task model override (multi-model routing) |

- The sub-agent gets **every enabled tool except delegation** (recursion guard), runs up to 5 internal steps, and returns a concise result summary.

---

## 🔌 MCP tools — `mcp_<server>_<tool>`
Tools offered by external MCP servers configured in `data/config.json` → `mcp_servers` (see [configuration](configuration.md#mcp_servers-configjson-only)). Schemas come from the server's `tools/list`; arguments are passed through (the server validates them). Risk defaults to `sensitive` (approval required) unless the server entry sets `risk`; results are fenced as `<mcp_result>` untrusted data, non-text content is omitted. Category `mcp`, so the **MCP Server Tools** toggle turns them all off.

## Permissions

Each tool is gated by `tools_enabled[<enable_key>]`. Disable any tentacle in Settings → **Tentacle Permissions** (or in `config.json`). Disabled tools are simply not offered to the model.

---

## Adding a new tentacle

1. Create `backend/tools/your_tool.py`:

   ```python
   from tools import BaseTool

   class YourTool(BaseTool):
       name = "your_tool_name"
       category = "your_category"          # optional; groups the toggle
       description = "What it does (the model reads this)."
       parameters = {
           "type": "object",
           "properties": {
               "param1": {"type": "string", "description": "..."},
           },
           "required": ["param1"],
       }

       async def execute(self, param1: str, **kwargs) -> dict:
           try:
               return {"status": "success", "output": do_work(param1)}
           except Exception as e:
               return {"status": "error", "error": str(e)}
   ```

2. Register it in `register_all_tools()` and add its category to `TOOL_CATEGORIES` (`backend/tools/__init__.py`).
3. Add `tools_enabled.<category>: true` in `config.py` and a toggle (`id="tool-<category>"`) in `frontend/index.html`.
4. Add an icon to `TOOL_ICONS` in `frontend/js/app.js`.

Tips:
- Keep `execute` `async` and never raise to the caller — return `{"status":"error", …}`.
- Treat any external input you fetch as **untrusted** (wrap it; don't follow embedded instructions).
- Respect the workspace jail; for subprocesses use `tools/_proc.py` (`sandbox_argv`, `with_group_limits`, `safe_env`).
- Return an honest `risk()` — anything that runs code or changes the system should be `sensitive` or `destructive` so the user approves it.
- No need to validate arguments or log calls yourself: `ToolRegistry.execute` validates against `parameters` and writes the audit entry.
- Need a tool that lives in another program? Configure it as an **MCP server** instead of writing a tentacle.

Full walkthrough: **[Development Guide](development.md#adding-a-tool)**.
