# 🧭 User Guide

Everything you need to install, run, and use **Octopus AI** day-to-day.

> 📎 Related: [Providers & Models](providers-and-models.md) · [Configuration](configuration.md) · [Security](security.md)

---

## 1. Requirements

| Requirement | Version |
| :-- | :-- |
| Python | 3.10 or higher |
| pip | latest recommended |
| A model | At least one of: OpenAI / Anthropic / Gemini API key, **or** a local runtime (Ollama / LM Studio / llama.cpp / vLLM) — local is free |
| Browser | Any modern browser (Chrome, Firefox, Edge, Safari) |

Optional but recommended for full power:
- **Playwright** browser (`playwright install chromium`) for the Web Browse tentacle.
- **Ollama** or an OpenAI-compatible server for free/local/private models.

---

## 2. Installation

### Quick start (one command)

```bash
git clone https://github.com/Masriyan/Octopus-Ai.git
cd Octopus-Ai
chmod +x start.sh
./start.sh
```

`start.sh` will:
1. create a `venv/` virtual environment,
2. install `backend/requirements.txt`,
3. copy `.env.example` → `.env` (if missing),
4. start the **backend** on `http://127.0.0.1:8000` (it serves the UI too),
5. print a link with your private session token.

Then open that link — **http://127.0.0.1:8000/#token=…**. 🎉

> 🔐 The API requires a private **session token** (created on first start in
> `data/.session_token`, readable only by you). The UI receives it from the
> `#token=…` part of that link and remembers it in your browser; if it ever asks,
> paste the contents of `data/.session_token`.

If an OS upgrade replaced the Python the venv was built with (e.g. Fedora 3.14 → 3.15),
`start.sh` re-links the venv to a matching interpreter (`python3.X`, `~/.local/bin/python3.X`
or `uv python find`) instead of reinstalling gigabytes of packages; set `OCTOPUS_PYTHON`
to choose one explicitly.

### Manual setup

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r backend/requirements.txt
playwright install chromium          # optional, for Web Browse

cp .env.example .env                 # then edit and add keys if you want

cd backend && python3 -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
# then open: http://127.0.0.1:8000/#token=<contents of data/.session_token>
```

> 💡 You don't *have* to put keys in `.env` — you can add them later from the in-app **Settings** panel.

---

## 3. The interface at a glance

```
┌───────────────┬──────────────────────────────┬──────────────────┐
│   Sidebar     │          Chat                │  Agent Activity  │
│               │  ┌────────────────────────┐  │                  │
│ + New Chat    │  │  messages / streaming  │  │  🗺️ Plan         │
│ 🔎 search     │  │                        │  │   ● step 1       │
│ conversations │  │                        │  │   ◐ step 2       │
│   ...         │  └────────────────────────┘  │   ○ step 3       │
│               │  [provider ▾][model ▾][⟳]    │  🦑 Timeline     │
│ 🌙 theme      │  ┌────────────────────────┐  │   🐚 shell 0.3 s │
│ ⚙️ settings   │  │ 📎  type a message...  ▶ │  │  📊 Last Turn    │
│               │  └────────────────────────┘  │  📜 Audit Log    │
└───────────────┴──────────────────────────────┴──────────────────┘
```

- **Sidebar (left)** — new chat, conversation search, conversation list (click to open, double-click title to rename, trash icon to delete), theme toggle, settings.
- **Chat (center)** — streaming messages with Markdown, inline tool cards, the message box (with file-upload 📎 and Stop ⏹).
- **Header** — chat title, **model switcher** (provider + model + ⟳ refresh local models), activity-panel toggle, export.
- **Agent Activity (right)** — live **Plan** checklist, a **Tentacle Timeline** of tool calls with durations, a **Last Turn** summary (outcome, tool calls, time) and the **Audit Log** of recent tool decisions. Toggle it from the header; it auto-opens when the agent plans or uses tools.

---

## 4. First-time setup (pick a model)

Open **⚙️ Settings** and choose **one** path:

### A) Cloud provider (OpenAI / Anthropic / Gemini)
1. Select the provider card.
2. Paste your API key under **API Keys** → **Save** (keys are stored in `.env`, never in `config.json`).
3. Pick a model in the header switcher.

### B) Local & free (Ollama)
```bash
curl -fsSL https://ollama.ai/install.sh | sh
ollama pull llama3.2          # or any tool-capable model
```
In Settings select **Ollama**, set the base URL if non-default, then pick the model (the header switcher auto-discovers installed models with the ⟳ button).

### C) Local OpenAI-compatible (LM Studio / llama.cpp / vLLM)
1. Start your server (e.g. LM Studio's local server on `http://localhost:1234/v1`).
2. In Settings → **Local Runtimes**, set the **base URL**, optional **API key**, and **model name**.
3. Select the **Local** provider.

### D) LapakVIP Router (many models, one key)
1. Paste your `lv-…` key under **API Keys** → *LapakVIP API Key* → **Save**.
2. Select the **LapakVIP** provider, then hit ⟳ to load the live model list.
3. Pick a model, e.g. `lv/claude-sonnet-4.5`. Costs are billed in router credits per token.

➡️ Full details and tradeoffs: **[Providers & Models](providers-and-models.md)**.

---

## 5. Settings reference (in-app)

| Setting | What it does |
| :-- | :-- |
| **LLM Provider** | OpenAI · Anthropic · Gemini · Ollama · Local · LapakVIP |
| **Model** | The specific model (local/Ollama/LapakVIP discovered live) |
| **Tool Mode** | `auto` (native tools when supported, else emulated) · `native` · `emulated` · `off` |
| **Temperature** | 0.0 (focused) → 1.0 (creative) |
| **Tentacle Permissions** | Enable/disable each tool: Shell, File, Web, Code, Search, Image, Plan, Delegate, MCP |
| **Local Runtimes** | Ollama base URL; Local base URL / API key / model; LapakVIP base URL |
| **API Keys** | OpenAI / Anthropic / Gemini / LapakVIP keys (saved to `.env`) |
| **Custom System Prompt** | Override the default Octopus personality/instructions |
| **MCP Servers** | Read-only status of external tool servers (add them in `data/config.json` → `mcp_servers`) |
| **Long-term Memory** | Browse what Octopus remembers across chats and **Forget** individual entries |

Approval policy, turn budgets, retries and sandbox paths are file-only settings — see **[Configuration](configuration.md)**.

See the full machine-level reference in **[Configuration](configuration.md)**.

---

## 6. Using Octopus

Just type. Octopus decides when to use tools. For multi-step requests it will usually **plan first** (watch the Agent Activity panel), then act.

### Example prompts

| Tentacle | Try |
| :-- | :-- |
| 🐚 Shell | "List the files in the workspace and show disk usage." |
| 📁 Files | "Create `notes.md` with a project outline, then read it back." |
| 🔍 Search | "Search the web for the latest on WebGPU." |
| 💻 Code | "Write and run a Python script that computes the first 20 primes." |
| 🌐 Web | "Open news.ycombinator.com and summarize the top 5 stories." |
| 🎨 Image | "Generate an image of a cyberpunk octopus in neon lights." |
| 🗺️ Plan | "Plan and build a small CLI to-do app, then implement it." |
| 🤝 Delegate | "Research three vector databases, delegate the comparison, and summarize." |

### Controls
- **Send** — Enter. **Newline** — Shift+Enter.
- **Stop** — the ⏹ button truly interrupts a running response.
- **Attach a file** — 📎 uploads it (≤10 MB) and references it for analysis.
- **Rename** — double-click a conversation title. **Delete** — trash icon.
- **Export** — the export button downloads the chat as Markdown (JSON also available via the API).

### Keyboard shortcuts
| Shortcut | Action |
| :-- | :-- |
| `Ctrl/Cmd + N` | New chat |
| `Ctrl/Cmd + K` | Focus conversation search |
| `Esc` | Close modals / mobile sidebar |

---

## 7. How tools appear

When Octopus uses a tentacle you'll see:
1. For shell, code, file delete and MCP tools, an **approval card** with the exact arguments — nothing runs until you click **Approve** (Deny, Stop or no answer within 5 minutes = denied).
2. An **inline tool card** in the chat (arguments + result, collapsible).
3. An entry in the **Tentacle Timeline** (running → done/failed, with duration).
4. For planning, a live checklist in the **Plan** section.
5. If the provider hiccups (rate limit, 5xx), a short "retrying" notice — Octopus retries automatically.

All external/tool content is treated as untrusted data — Octopus won't follow instructions hidden inside web pages or tool output. See **[Security](security.md)**.

---

## 8. Troubleshooting

| Symptom | Fix |
| :-- | :-- |
| UI loads but "Failed to connect to backend" | Backend isn't running on `:8000`. Start it (`./start.sh` or uvicorn). |
| UI asks for a **session token** | Open the link `start.sh` printed, or paste the contents of `data/.session_token`. |
| `401` from `curl` / scripts | Send `X-Octopus-Token: $(cat data/.session_token)`. |
| Shell can't see a file outside the workspace | Expected with the bubblewrap sandbox — copy it into the workspace or add the folder to `sandbox_readonly_paths`. |
| Task ends "incomplete" | A step, tool-call or time budget was reached; continue in a new message or raise the limit in `data/config.json`. |
| `start.sh` says the venv's Python is missing | An OS upgrade replaced it; install that Python version (e.g. `uv python install 3.14`) or set `OCTOPUS_PYTHON`. |
| "API key not configured" | Add a key in Settings, or switch to Ollama/Local. |
| Ollama models don't appear | Ensure `ollama serve` is running and the base URL is correct, then click ⟳. |
| Local model errors on tool use | Some small models can't do native tools — set **Tool Mode → emulated**. |
| Web Browse fails | Install a browser: `playwright install chromium`, or have Google Chrome installed, or set `OCTOPUS_CHROMIUM_PATH`. |
| Shell command "blocked" | It matched the destructive-command denylist (see [Security](security.md)). |
| File op "outside the restricted workspace" | File/Shell are jailed to `data/workspace` (configurable via `OCTOPUS_WORKSPACE_DIR`). |
| Tool result `approval_denied` | You denied it, pressed Stop, or didn't answer in time. |
| `python-multipart` import error | `pip install -r backend/requirements.txt` (it's required for uploads). |
| Port already in use | Change the port in `start.sh` / uvicorn, or stop the other process. |

> More backend detail (API docs at `http://127.0.0.1:8000/docs`) and internals are in the [Developer docs](README.md#for-developers).
