# 🛠️ Development Guide

Set up a dev environment, run tests, follow the conventions, and extend Octopus (new tools & providers).

> 📎 Related: [Code Structure](code-structure.md) · [Tools Reference](tools-reference.md) · [Providers & Models](providers-and-models.md)

---

## Dev setup

```bash
git clone https://github.com/Masriyan/Octopus-Ai.git
cd Octopus-Ai
python3 -m venv venv && source venv/bin/activate
pip install -r backend/requirements.txt
playwright install chromium            # for Web Browse (or use an installed Chrome)
sudo dnf install bubblewrap            # or apt — filesystem sandbox for shell/code (Linux)

cp .env.example .env                   # add keys (optional)
```

Run the backend with hot-reload; it serves the frontend too:

```bash
cd backend && python3 -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
# open http://127.0.0.1:8000/#token=$(cat ../data/.session_token)
```

- Backend API docs: `http://127.0.0.1:8000/docs` (requests need the `X-Octopus-Token` header).
- A separate static server on `:5500` still works for frontend-only work — see [Local Startup](local-startup.md).
- The frontend is a **module** script — serve it over HTTP (don't open `index.html` via `file://`, ES modules are blocked there).

---

## Testing

```bash
cd backend
../venv/bin/python -m pytest -q                  # 262 passed, 3 skipped (Dec 2026)
node --test tests/frontend_regressions.cjs       # frontend logic in a DOM stub
../venv/bin/python tests/frontend_browser.py     # real Chrome (google-chrome-stable or CHROME_BIN)
```

The suite covers the file tool, memory, tool authorization, offline investigations, the web tool, and the audit regressions (`test_stage1_hardening.py`, `test_stage2.py`: access control + session token, approval, sandbox, retry, budgets, audit log, memory inspector, browser sessions, MCP). `conftest.py` points `OCTOPUS_WORKSPACE_DIR` at each test's `tmp_path`, sets a test session token and a temporary audit log, and **fails the session if any test modifies the real `data/` directory**.

The default run is offline and deterministic. Web tests are marked `network` and skipped unless you opt in, because they hit real third-party sites and need an installed Playwright browser:

```bash
playwright install
OCTOPUS_RUN_NETWORK_TESTS=1 ../venv/bin/python -m pytest tests/test_web_tool.py -q
```

> Don't `import agent` / `import main` at module level in new tests: the global agent is built on the real `data/` directory. Use the fixtures in `test_stage1_hardening.py` (`agent_harness`, `app_module`, `client_for`).

### Testing the app without a real model
Monkeypatch the provider factory with a fake that yields the streaming event dicts:

```python
class Fake:
    supports_native_tools = True
    async def chat_stream(self, messages, tools=None, model=None, temperature=0.7):
        yield {"type": "text", "content": "hi"}
        yield {"type": "done"}
    async def chat(self, *a, **k): return {"type": "text", "content": "", "tool_calls": []}
```

The `agent_harness` fixture wires such a fake into an isolated agent. For the whole app (including the WebSocket) use FastAPI's `TestClient` with absolute loopback URLs and the token:

```python
from fastapi.testclient import TestClient
H = {"X-Octopus-Token": os.environ["OCTOPUS_SESSION_TOKEN"]}
with TestClient(app, base_url="http://127.0.0.1:8000", headers=H) as c:
    cid = c.post("/api/conversations").json()["id"]
    with c.websocket_connect(f"ws://127.0.0.1:8000/ws/chat/{cid}",
                             subprotocols=["octopus.v1", "octopus.token." + os.environ["OCTOPUS_SESSION_TOKEN"]]) as ws:
        ws.send_json({"content": "hi"})
        # drain events until {"type":"done"}
```

(A relative WebSocket URL sends `Host: testserver`, which the access middleware rejects.)

> ⚡ Tip: importing the backend pulls in `sentence-transformers`/`torch` (heavy). For fast unit tests that don't need RAG, stub them before import:
> ```python
> import sys
> for m in ("sentence_transformers","qdrant_client","qdrant_client.models","torch"):
>     sys.modules[m] = None
> ```
> This makes `VectorMemory.enabled = False` (RAG no-ops) and the app boots instantly.

---

## Conventions

### Python (backend)
- PEP 8, type hints on signatures, docstrings on classes/public functions.
- `async`/`await` for all I/O. Tools must be `async` and **return** errors as `{"status":"error", …}` (never raise to the agent).
- Keep functions focused; prefer small helpers.
- Treat any external/tool content as **untrusted** — wrap it and never let it act as instructions.
- Subprocesses: use `tools/_proc.py` (`sandbox_argv`, `with_group_limits`, `safe_env`) — never inherit the server environment.
- Give every new tool an honest `risk()`; anything that runs code or changes the system is `sensitive` or `destructive`.

### JavaScript (frontend)
- Vanilla JS, no frameworks, no build step.
- `const`/`let` only; small descriptive functions; comment non-obvious logic.
- Render model/tool output through `renderMarkdown` (which sanitizes via DOMPurify) or `textContent` — never `innerHTML` raw model text.
- Call the API through `apiFetch()` so the session token is attached.

### Git
- One logical change per commit; clear messages; focused PRs.
- `data/` runtime files (config, token, conversations, logs, vector DB), `.env`, `venv/` and caches are git-ignored — never commit secrets or runtime data.

---

## Adding a tool

1. `backend/tools/your_tool.py` — subclass `BaseTool`, implement `async execute`. (Pattern in [Tools Reference](tools-reference.md#adding-a-new-tentacle).)
2. Import + add it in `register_all_tools()` and add its category to `TOOL_CATEGORIES` (`backend/tools/__init__.py`).
3. Default toggle: add `tools_enabled.<category>: true` in `config.py`.
4. UI: add a checkbox `id="tool-<category>"` in `frontend/index.html` (Tentacle Permissions), and an icon in `TOOL_ICONS` (`app.js`).
5. Test it through `registry.execute(...)` so permission, validation, approval and audit are exercised.

> Often an **MCP server** is the easier route: add it to `mcp_servers` in `data/config.json` and its tools appear without code changes.

## Adding a provider

1. `backend/llm_providers.py` — subclass `BaseLLMProvider`; implement `chat_stream` + `chat`; set `supports_native_tools`. Convert the canonical OpenAI-style messages to your API (reuse the Anthropic/Gemini converters as references).
2. Add a branch in `get_provider(name, config)`.
3. (Optional) `list_models()` + a case in `GET /api/models/{provider}`.
4. UI: add the provider to the header `<select>` and the settings provider cards, and handle it in `getModelsFor` (`frontend/js/app.js`).
5. Config: add any new keys (e.g. a `base_url`) to `DEFAULT_CONFIG` and `.env.example`.

## Adding a REST/WS endpoint
Add it to `backend/main.py`. Routes under `/api/` automatically get the localhost checks, the session token requirement and rate limiting (only `/api/health` is public). Keep responses JSON-serializable, and in the UI call it with `apiFetch`.

---

## Project scripts

| Script | Purpose |
| :-- | :-- |
| `start.sh` | venv (re-linked if an OS upgrade removed its Python) + deps + backend on 8000 serving the UI; waits for readiness and prints the tokenized link |
| `backend/wait_ready.py` | readiness probe used by `start.sh` |
| `backend/tests/frontend_browser.py` | real-Chrome UI regression script |
| `backend/test_playwright.py` | manual Playwright smoke check (needs network) |

---

## Where things live (quick map)

| To change… | Edit |
| :-- | :-- |
| The agent loop / planning / emulation / budgets | `backend/agent.py` |
| Retry policy for providers | `backend/provider_retry.py` |
| Approval gate, permissions, audit hook | `backend/tools/__init__.py` |
| Sandbox / subprocess limits | `backend/tools/_proc.py` |
| MCP integration | `backend/mcp_client.py` |
| A model integration | `backend/llm_providers.py` |
| A tool's behavior | `backend/tools/<tool>.py` |
| Config defaults/keys | `backend/config.py`, `.env.example` |
| The UI markup | `frontend/index.html` |
| The UI logic | `frontend/js/app.js` |
| The look | `frontend/css/main.css` |

See **[Code Structure](code-structure.md)** for the full map.
