<p align="center">
  <img src="docs/images/banner.png" alt="Octopus AI Banner" width="100%"/>
</p>

<p align="center">
  <strong>🐙 Because Two Hands Just Aren't Enough</strong>
</p>

<p align="center">
  <a href="https://github.com/Masriyan/Octopus-Ai/releases"><img src="https://img.shields.io/badge/version-3.0.0-8b5cf6?style=for-the-badge&logo=data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAxMDAgMTAwIj48dGV4dCB5PSIuOWVtIiBmb250LXNpemU9IjkwIj7wn5mZPC90ZXh0Pjwvc3ZnPg==" alt="Version"/></a>
  <a href="https://github.com/Masriyan/Octopus-Ai/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-00d4aa?style=for-the-badge" alt="License"/></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/python-3.10+-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python"/></a>
  <a href="https://github.com/Masriyan/Octopus-Ai/stargazers"><img src="https://img.shields.io/github/stars/Masriyan/Octopus-Ai?style=for-the-badge&color=f59e0b" alt="Stars"/></a>
  <a href="https://github.com/Masriyan/Octopus-Ai/issues"><img src="https://img.shields.io/github/issues/Masriyan/Octopus-Ai?style=for-the-badge&color=ef4444" alt="Issues"/></a>
</p>

---

### 🐙 Meet Octopus AI: Because Two Hands Just Aren't Enough

Let's be honest: being a human is exhausting. You only have two arms, one brain, and a desperate, daily need for caffeine. How are you supposed to handle a never-ending to-do list with hardware like that?

**Enter Octopus AI.**

### The Philosophy (Why an Octopus?)

We looked at the animal kingdom for the ultimate productivity guru and found the undisputed multitasking ninja of the sea. Why? Because octopuses are freakishly smart and boast eight highly capable arms.

They can open child-proof jars from the inside, solve puzzles, and juggle multiple tasks without breaking a sweat (mostly because they live underwater, but you get the point). We took that big-brained, multi-limbed brilliance and turned it into an AI tool designed to do your heavy lifting.

### What Can the Tentacles Do for You?

🦾 **Eight-Armed Multitasking:** While your clumsy human hands are still typing a single sentence, Octopus AI is already crunching data, drafting emails, organizing your schedule, and virtually high-fiving itself.

🧠 **Escape-Artist Intelligence:** Got a problem that feels like you're stuck in a locked box? Octopus AI uses its massive, squishy digital brain to squeeze through complex problems and find elegant solutions.

🔄 **Total Flexibility:** It adapts to your workflow seamlessly. No rigid bones, no friction—just smooth, intelligent automation wrapping around your daily tasks.

🧹 **100% Mess-Free:** All the genius of a cephalopod, with absolutely zero ink squirted on your nice clean desk when it gets surprised.

> _Stop drowning in a sea of tabs and endless tasks. Let Octopus AI wrap its virtual tentacles around your workload, so you can go back to doing what humans do best: taking naps and drinking coffee._ ☕

---

## 🏗️ Architecture

<p align="center">
  <img src="docs/images/architecture.png" alt="Octopus AI Architecture" width="600"/>
</p>

```mermaid
graph TB
    subgraph Frontend["🎨 Frontend (HTML/CSS/JS)"]
        UI[Chat Interface]
        Settings[Settings Panel]
    end

    subgraph Backend["⚙️ FastAPI Backend"]
        Agent[🐙 Agent Engine<br/>plan · act · reflect]
        Config[Config Manager]
        Memory[Memory + Vector RAG]
    end

    subgraph LLM["🧠 LLM Providers"]
        OpenAI[OpenAI<br/>GPT-4o / GPT-4o-mini]
        Anthropic[Anthropic<br/>Claude Sonnet 4]
        Gemini[Google Gemini<br/>Gemini 3 Flash]
        Ollama[Ollama<br/>native tool-calling]
        Local[Local OpenAI-compat<br/>LM Studio / vLLM]
    end

    subgraph Tools["🦑 Tentacle Tools"]
        Shell[🐚 Shell]
        FileOps[📁 File Ops]
        WebBrowse[🌐 Web Browse]
        CodeRun[💻 Code Runner]
        Search[🔍 Web Search]
        Image[🎨 Image Gen]
        Plan[🗺️ Plan]
        Delegate[🤝 Delegate]
        MCP[🔌 MCP servers]
    end

    subgraph Guard["🛡️ Guardrails"]
        Token[Session token + localhost checks]
        Approval[Approval gate]
        Sandbox[bubblewrap sandbox + cgroup limits]
        Audit[Audit log]
    end

    UI -- "WebSocket (token)" --> Token
    Settings -- "REST API (token)" --> Token
    Token --> Agent
    Token --> Config
    Agent --> LLM
    Agent --> Approval --> Tools
    Tools --> Sandbox
    Tools --> Audit
    Agent --> Memory
```

---

## 🦑 Features

### 🔧 Eight Built-in Tentacles (+ MCP)

| Tentacle | Capability             | Description                                                         |
| :------: | :--------------------- | :----------------------------------------------------------------- |
|    🐚    | **Shell Commands**     | Execute system commands with real-time output streaming             |
|    📁    | **File Operations**    | Read, write, edit, list, and search files & directories             |
|    🌐    | **Web Browse**         | Navigate, click, type, and read JS-rendered pages (Playwright)      |
|    💻    | **Code Execution**     | Run Python in a sandboxed, resource-limited subprocess              |
|    🔍    | **Web Search**         | Search the internet via DuckDuckGo                                  |
|    🎨    | **Image Generation**   | Create images from text (DALL·E)                                    |
|    🗺️    | **Task Planning**      | Maintain a live step-by-step todo checklist (streamed to the UI)    |
|    🤝    | **Sub-agent Delegate** | Spawn focused, tool-capable sub-agents for isolated sub-tasks       |
|    🔌    | **MCP Servers**        | Use tools from external MCP servers you configure (approval required) |

### 🧠 Agentic Engine

- **Plan → act → observe → adapt** loop with parallel tool calls and an explicit final status (`completed` / `incomplete` / `cancelled` / `error`).
- **Universal tool-calling** — native function-calling on OpenAI/Anthropic/Gemini/Ollama/local, plus a prompt-based **emulation** fallback so even small local models can use tools. Pick the behavior with **Tool Mode** (auto / native / emulated / off).
- **Approval gate** — sensitive actions (shell, code, file delete, MCP tools) wait for your Approve/Deny in the chat.
- **Resilient** — transient provider errors (429/5xx/network) are retried with backoff and shown in the UI; per-turn budgets for steps, tool calls and time.
- **Agent Activity panel** showing the live plan, a tentacle timeline with durations, the last turn's summary and the audit log.

### 🧠 Multi-Provider LLM Support

Switch between AI providers on the fly — no restart needed:

| Provider          | Models                                             | Authentication            |
| :---------------- | :------------------------------------------------- | :------------------------ |
| **OpenAI**        | GPT-4o, GPT-4o-mini, GPT-4-Turbo                   | API Key                   |
| **Anthropic**     | Claude Sonnet 4, Claude 3.5 Haiku, Claude 3 Opus   | API Key                   |
| **Google Gemini** | Gemini 3 Flash, Gemini 2.5 Pro/Flash               | API Key                   |
| **Ollama**        | Llama 3.2, Mistral, Code Llama + any local model — **now with native tool-calling** | Local (free!) |
| **Local (OpenAI-compatible)** | LM Studio · llama.cpp · vLLM · text-generation-webui (set a `base_url`) | Local (free!) |
| **LapakVIP Router** | One key for many upstreams — `lv/claude-sonnet-4.5`, `lv/gpt-5.4`, `lv/gemini-3.6-flash`, `lv/deepseek-3.2`, `lv/glm-5`, `lv/grok-4.5`, … | API Key (`lv-…`) |

### 🎨 Premium Dark-Ocean GUI

- **Glassmorphism design** with deep-ocean dark theme + light mode
- **Animated octopus** welcome screen with CSS tentacle animation
- **Real-time streaming** chat with rich Markdown (tables, task lists, sanitized HTML) via `marked` + `DOMPurify`
- **Agent Activity panel** — live plan checklist, tentacle timeline, last-turn summary, audit log
- **In-header model switcher** with live discovery of Ollama / local / LapakVIP models
- **Settings panel** — provider, model, tool mode, temperature, local runtimes, tentacle permissions, MCP server status, long-term memory inspector
- **Responsive design** optimized for desktop & mobile

### 💾 Persistent Memory

- Conversations automatically saved to disk as JSON (`data/conversations/`)
- Auto-generated conversation titles, searchable by title (Ctrl+K)
- Configurable context window (default 50 messages)
- Long-term semantic memory (Qdrant + sentence-transformers) recalled across conversations — inspect and forget entries in **Settings → Long-term Memory**

### 🛡️ Security & Sandboxing

- **Localhost + session token:** the API only answers loopback clients with a loopback `Host`/`Origin`, and every `/api/*` call and WebSocket needs the private token in `data/.session_token`.
- **Approval gate:** sensitive tool calls wait for your explicit approval (`approval_policy`).
- **Filesystem sandbox:** on Linux with bubblewrap, shell and Python see only the OS (read-only) and the workspace — not `$HOME`, `.env` or SSH keys — with no network and cgroup limits on processes and memory. Without bubblewrap they fall back to network-only isolation.
- **Prompt-injection armor:** web, search, file and MCP content is fenced as untrusted data (`<external_content>`, `<untrusted>`, `<mcp_result>`) and rendered inertly in the UI.
- **Audit log:** every tool decision is recorded in `data/logs/audit.jsonl` (secrets redacted, no tool output).

These are guardrails, not a hard security boundary — see [docs/security.md](docs/security.md).

---

## 📚 Documentation

Full documentation lives in [**`docs/`**](docs/README.md):

| For Users | For Developers |
| :-- | :-- |
| [User Guide](docs/user-guide.md) — install, run, UI tour, usage | [Architecture](docs/architecture.md) — design & request lifecycle |
| [Providers & Models](docs/providers-and-models.md) — cloud + local | [Code Structure](docs/code-structure.md) — file-by-file map |
| [Configuration](docs/configuration.md) — every setting | [Agent Engine](docs/agent-engine.md) — the plan→act loop |
| [Security](docs/security.md) — sandbox & threat model | [Tools Reference](docs/tools-reference.md) — tentacles + how to add one |
| [Local Startup](docs/local-startup.md) — `start.sh`, token, troubleshooting | [API Reference](docs/api-reference.md) — REST + WebSocket |
| [Investigations](docs/investigations.md) — offline evidence triage API | [Development Guide](docs/development.md) — setup, testing, extending |

---

## 🚀 Installation

### Prerequisites

| Requirement | Version                                                                        |
| :---------- | :----------------------------------------------------------------------------- |
| Python      | 3.10 or higher                                                                 |
| pip         | Latest recommended                                                             |
| API Key     | At least one (OpenAI / Anthropic / Gemini / LapakVIP) — _or Ollama / a local server for free local models_ |
| Optional    | `bubblewrap` (filesystem sandbox, Linux), systemd user session (cgroup limits), Chrome/Chromium or `playwright install chromium` (Web Browse) |

### Quick Start

```bash
# 1. Clone the repository
git clone https://github.com/Masriyan/Octopus-Ai.git
cd Octopus-Ai

# 2. Make the start script executable
chmod +x start.sh

# 3. Launch (creates venv, installs deps, starts the backend which also serves the UI)
./start.sh
```

Then open the link that `start.sh` prints — **http://127.0.0.1:8000/#token=…** — in your browser. 🎉

> 🔐 The API requires a private **session token** (created on first start in
> `data/.session_token`, readable only by you). The UI receives it from the
> `#token=…` part of that link and remembers it in your browser; if it ever asks,
> paste the contents of `data/.session_token`.

### Manual Setup

If you prefer to set things up manually:

```bash
# Create virtual environment
python3 -m venv venv
source venv/bin/activate

# Install dependencies
pip install -r backend/requirements.txt
playwright install chromium   # optional, for Web Browse

# Copy environment config
cp .env.example .env
# Edit .env and add your API key(s)

# Start the backend (it also serves the UI)
cd backend
python3 -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload

# Open the UI with your session token (in another terminal)
echo "http://127.0.0.1:8000/#token=$(cat ../data/.session_token)"
```

### Configure API Keys

1. Open **http://127.0.0.1:8000/#token=…** (the link `start.sh` prints)
2. Click the **⚙️ Settings** button in the sidebar
3. Select your preferred LLM provider
4. Enter your API key and click **Save**
5. Start chatting! 🐙

### Using Ollama (Free / Local)

```bash
# Install Ollama
curl -fsSL https://ollama.ai/install.sh | sh

# Pull a model
ollama pull llama3.2

# In Octopus AI settings → select "Ollama" as provider
```

---

## 📖 Usage

### Basic Chat

Simply type your message and Octopus AI will respond. It automatically detects when tools would be helpful and uses them proactively.

### Capability Quick-Start Cards

The welcome screen features interactive cards that demonstrate each tentacle:

| Card      | Example Prompt                                                       |
| :-------- | :------------------------------------------------------------------- |
| 🐚 Shell  | _"List all files in my home directory"_                              |
| 📁 Files  | _"Read and summarize the README.md in the current project"_          |
| 🔍 Search | _"Search the web for the latest AI news"_                            |
| 💻 Code   | _"Write a Python script to calculate Fibonacci numbers and run it"_  |
| 🌐 Web    | _"Fetch and summarize the contents of https://news.ycombinator.com"_ |
| 🎨 Image  | _"Generate an image of a cyberpunk octopus in neon lights"_          |
| 🗺️ Plan   | _"Plan and build a small CLI to-do app, then implement it"_          |
| 🦑 Multi  | _"Research X, delegate the analysis, and summarize your findings"_   |

### Settings & Configuration

| Setting                  | Description                                                       |
| :----------------------- | :--------------------------------------------------------------- |
| **LLM Provider**         | Switch between OpenAI, Anthropic, Gemini, Ollama, or Local       |
| **Model**                | Choose the model (local/Ollama models are auto-discovered)       |
| **Tool Mode**            | How tools are driven: auto / native / emulated / off             |
| **Temperature**          | Control response creativity (0.0 = focused, 1.0 = creative)      |
| **Tentacle Permissions** | Enable/disable individual tools (incl. Plan, Delegate & MCP)     |
| **Local Runtimes**       | Ollama & OpenAI-compatible base URLs / model / key               |
| **API Keys**             | Securely save provider API keys (stored in `.env`, not config)   |
| **MCP Servers**          | Status of external tool servers (configured in `data/config.json`) |
| **Long-term Memory**     | Browse and forget what the agent remembers across chats          |

### WebSocket Streaming

Octopus AI uses **WebSocket** connections for real-time, token-by-token streaming — no polling, no delays. The browser sends the session token as a WebSocket subprotocol.

---

## 📁 Project Structure

```
Octopus-Ai/
├── backend/
│   ├── main.py              # FastAPI server, access middleware, REST + WebSocket
│   ├── agent.py             # Core agent engine (plan/act/observe + emulation, budgets)
│   ├── llm_providers.py     # OpenAI / Anthropic / Gemini / Ollama / Local / LapakVIP
│   ├── provider_retry.py    # Retry/backoff for transient provider errors
│   ├── config.py            # Configuration manager (validated, atomic writes)
│   ├── session_token.py     # Local API session token
│   ├── audit_log.py         # JSONL audit log of tool calls
│   ├── mcp_client.py        # MCP (stdio) client → tools
│   ├── memory.py            # Conversation persistence (JSON)
│   ├── vector_memory.py     # Long-term RAG (Qdrant + embeddings)
│   ├── investigations.py    # Offline evidence store + triage
│   ├── investigation_api.py # /api/investigations router
│   ├── wait_ready.py        # Readiness probe used by start.sh
│   ├── requirements.txt     # Python dependencies
│   ├── pytest.ini
│   ├── tests/               # Pytest suite + frontend/browser regression scripts
│   └── tools/
│       ├── __init__.py      # Tool registry, approval gate, audit, schemas
│       ├── _proc.py         # Subprocess sandbox (bubblewrap/unshare, cgroups, rlimits)
│       ├── shell_tool.py    # 🐚 Shell command execution
│       ├── file_tool.py     # 📁 File system operations
│       ├── web_tool.py      # 🌐 Web browse (Playwright)
│       ├── code_tool.py     # 💻 Python code execution
│       ├── search_tool.py   # 🔍 DuckDuckGo web search
│       ├── image_tool.py    # 🎨 Image generation (DALL·E)
│       ├── plan_tool.py     # 🗺️ Live task planning
│       └── delegate_tool.py # 🤝 Sub-agent delegation
├── frontend/
│   ├── index.html           # Main application page
│   ├── css/main.css         # Deep-ocean dark theme
│   ├── js/app.js            # Frontend logic & WebSocket client (no build step)
│   └── vendor/              # Pinned marked, DOMPurify, highlight.js (served locally)
├── data/                    # Created at runtime (git-ignored)
│   ├── config.json          # User preferences (no secrets)
│   ├── .session_token       # API session token (mode 0600)
│   ├── conversations/       # Saved conversations
│   ├── logs/audit.jsonl     # Tool audit log
│   ├── vector_db/           # Qdrant vector store
│   └── workspace/           # File/Shell workspace (sandbox root)
├── docs/                    # User + developer documentation
│   └── images/              # Documentation assets
├── .env.example             # Environment variable template
├── .gitignore               # Git ignore rules
├── start.sh                 # One-command launcher
├── CHANGELOG.md             # Release history
├── CONTRIBUTING.md          # Contribution guidelines
├── LICENSE                  # MIT License
└── README.md                # ← You are here
```

---

## 🛠️ Development

### Backend (FastAPI, serves the UI too)

```bash
cd backend
python3 -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

### Tests

```bash
cd backend && ../venv/bin/python -m pytest -q        # backend
node --test tests/frontend_regressions.cjs            # frontend logic
../venv/bin/python tests/frontend_browser.py          # real Chrome
```

### API Documentation

Visit **http://127.0.0.1:8000/docs** for the interactive Swagger UI (calls need the `X-Octopus-Token` header — see [API Reference](docs/api-reference.md)).

### REST API Endpoints

| Method   | Endpoint                         | Description                              |
| :------- | :------------------------------- | :--------------------------------------- |
| `GET`    | `/api/health`                    | Health check (version, tool count, sandbox status) — no token needed |
| `GET`    | `/api/config`                    | Get configuration (keys masked)          |
| `POST`   | `/api/config`                    | Update configuration                     |
| `POST`   | `/api/config/apikey`             | Save an API key                          |
| `GET`/`POST` | `/api/config/system-prompt`  | Get / set custom system prompt           |
| `GET`    | `/api/tools`                     | List registered tentacles                |
| `GET`    | `/api/conversations`             | List all conversations                   |
| `POST`   | `/api/conversations`             | Create new conversation                  |
| `GET`    | `/api/conversations/{id}`        | Get conversation with messages           |
| `PATCH`  | `/api/conversations/{id}`        | Rename conversation                      |
| `DELETE` | `/api/conversations/{id}`        | Delete conversation                      |
| `GET`    | `/api/conversations/{id}/export` | Export as JSON or Markdown               |
| `POST`   | `/api/upload`                    | Upload a file for the agent (≤10MB)      |
| `GET`    | `/api/models/{provider}`         | List models (live for `ollama`/`local`/`lapakvip`) |
| `GET`    | `/api/memory`                    | Browse long-term memory                  |
| `DELETE` | `/api/memory/{id}` · `/api/memory?conv_id=` | Forget memories               |
| `GET`    | `/api/audit`                     | Recent tool audit-log entries            |
| `GET`    | `/api/mcp`                       | MCP server status                        |
| `*`      | `/api/investigations…`           | Offline investigations ([docs](docs/investigations.md)) |
| `WS`     | `/ws/chat/{conv_id}`             | WebSocket for real-time chat + tools     |

All endpoints except `/api/health` require the session token.

---

## 🗺️ Roadmap

```mermaid
gantt
    title Octopus AI Development Roadmap
    dateFormat  YYYY-MM
    section Core
    Multi-LLM Providers       :done, 2025-01, 2025-02
    Tool System (8 tentacles) :done, 2025-01, 2025-02
    WebSocket Streaming       :done, 2025-02, 2025-03
    section Enhancements
    MCP Tool Servers          :done, 2026-12, 2026-12
    Long-term Memory (RAG)    :done, 2025-04, 2025-06
    Voice Input/Output        :2025-05, 2025-07
    section Infrastructure
    Docker Support            :2025-03, 2025-04
    Local Session Token       :done, 2026-12, 2026-12
    Multi-User Auth           :2025-05, 2025-07
    Cloud Deployment          :2025-06, 2025-08
```

---

## 🤝 Contributing

Contributions are welcome! Please see [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/amazing-tentacle`)
3. Commit your changes (`git commit -m 'Add amazing tentacle'`)
4. Push to the branch (`git push origin feature/amazing-tentacle`)
5. Open a Pull Request

---

## 📄 License

This project is licensed under the **MIT License** — see the [LICENSE](LICENSE) file for details.

---

## 🐙 Philosophy

> _An octopus has eight arms, each capable of independent action — tasting, gripping, exploring. Octopus AI embodies this: many tools, each specialized, working together to accomplish any task._

---

<p align="center">
  Made with 🐙 by <a href="https://github.com/Masriyan">Masriyan</a>
</p>

<p align="center">
  <a href="https://github.com/Masriyan/Octopus-Ai">⭐ Star this repo</a> •
  <a href="https://github.com/Masriyan/Octopus-Ai/issues">🐛 Report Bug</a> •
  <a href="https://github.com/Masriyan/Octopus-Ai/issues">💡 Request Feature</a>
</p>
