<p align="center">
  <img src="images/banner.png" alt="Octopus AI" width="100%"/>
</p>

# 🐙 Octopus AI — Documentation

Welcome to the full documentation for **Octopus AI v3** — a powerful, multi-model AI agent with many tentacles (tools), a planning/delegation engine, and support for cloud **and** local models.

This `docs/` folder is the single source of truth for **using** and **developing** Octopus AI.

---

## 📚 Table of Contents

### For Users
| Doc | What's inside |
| :-- | :-- |
| [User Guide](user-guide.md) | Install, run, the UI tour, settings, everyday usage, troubleshooting |
| [Providers & Models](providers-and-models.md) | OpenAI · Anthropic · Gemini · Ollama · Local (LM Studio/vLLM), tool modes |
| [Configuration Reference](configuration.md) | Every `config.json` / `.env` key explained |
| [Security & Sandboxing](security.md) | Session token, approval gate, filesystem sandbox, audit log, threat model |
| [Local Startup](local-startup.md) | `start.sh`, readiness, the tokenized link, legacy `:5500` UI, offline verification |
| [Offline Investigations](investigations.md) | Local evidence store + deterministic triage API |

### For Developers
| Doc | What's inside |
| :-- | :-- |
| [Architecture](architecture.md) | High-level design, request lifecycle, data flow |
| [Code Structure](code-structure.md) | Every file and what it does (backend + frontend) |
| [Agent Engine](agent-engine.md) | The plan → act → observe loop, tool emulation, delegation, memory |
| [Tools Reference](tools-reference.md) | All 8 tentacles, MCP tools + how to add your own |
| [API Reference](api-reference.md) | REST endpoints + WebSocket protocol |
| [Development Guide](development.md) | Dev setup, testing, conventions, adding providers |
| [Security Milestone](security-milestone.md) | Tool-dispatch authorization milestone (historical notes + current status) |

---

## ⚡ 60-second overview

```mermaid
graph LR
    U[🧑 User] -->|WebSocket + token| A[🐙 Agent Engine]
    A -->|chat_stream + retry| L[LLM Provider]
    A -->|approval gate| T[Tentacle Tools + MCP]
    T --> S[Sandbox + audit log]
    A --> M[Memory + Vector RAG]
    L -.tool calls.-> A
    T -.results.-> A
```

- **Frontend** — zero-build vanilla HTML/CSS/JS (`frontend/`), served by the backend, talks to it over REST + WebSocket with a local session token.
- **Backend** — FastAPI (`backend/`): an agent loop that streams tokens, calls tools (with approval for sensitive ones), and feeds results back to the model.
- **Providers** — OpenAI, Anthropic, Gemini, LapakVIP, Ollama, and any OpenAI-compatible local server.
- **Tools (tentacles)** — shell, files, web browse, code, search, image, plan, delegate — plus tools from external MCP servers.

> New here? Start with the **[User Guide](user-guide.md)**. Want to hack on it? Start with **[Architecture](architecture.md)** then **[Code Structure](code-structure.md)**.

---

## 🏷️ Version

This documentation describes **Octopus AI v3.0.0**. See [`../CHANGELOG.md`](../CHANGELOG.md) for the release history.
