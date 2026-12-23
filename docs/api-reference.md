# 🔌 API Reference

The backend's HTTP + WebSocket surface. Base URL: `http://127.0.0.1:8000`.

> Interactive docs (Swagger UI): **http://127.0.0.1:8000/docs** (requests need the session token header)
> 📎 Related: [Architecture](architecture.md) · [Agent Engine](agent-engine.md)

> ⚠️ **Localhost-only + token.** All endpoints reject non-loopback clients and foreign `Host`/`Origin` headers (`LocalAccessMiddleware`), require the session token (except `/api/health`), and are rate-limited (120 req/min/IP). Do not expose this port publicly. See [Security](security.md).

---

## REST endpoints

### Health & tools
| Method | Path | Description |
| :-- | :-- | :-- |
| `GET` | `/api/health` | `{status, agent, version, tools}` |
| `GET` | `/api/tools` | List registered tentacles `[{name, description}]` |

### Conversations
| Method | Path | Description |
| :-- | :-- | :-- |
| `GET` | `/api/conversations` | List (id, title, updated_at, message_count) |
| `POST` | `/api/conversations` | Create; returns the new conversation |
| `GET` | `/api/conversations/{id}` | Full conversation with messages |
| `PATCH` | `/api/conversations/{id}` | Rename — body `{"title": "..."}` |
| `DELETE` | `/api/conversations/{id}` | Delete |
| `GET` | `/api/conversations/{id}/export?format=json\|markdown` | Download export |

### Configuration
| Method | Path | Description |
| :-- | :-- | :-- |
| `GET` | `/api/config` | Effective config (**API keys masked**) |
| `POST` | `/api/config` | Merge-update config — body = partial config. **400** on unknown keys, `api_keys`, wrong types |
| `POST` | `/api/config/apikey` | Save a key — `{"provider","key"}` (openai/anthropic/gemini/lapakvip) |
| `GET` | `/api/config/system-prompt` | `{system_prompt}` |
| `POST` | `/api/config/system-prompt` | `{system_prompt}` |

### Models
| Method | Path | Description |
| :-- | :-- | :-- |
| `GET` | `/api/models/{provider}` | List models. All providers are queried live when reachable/keyed; `openai`/`anthropic`/`gemini` fall back to a static hint list (`"source": "static"`). |

### Files
| Method | Path | Description |
| :-- | :-- | :-- |
| `POST` | `/api/upload` | multipart file upload (≤ 10 MB, streamed) → saved as `data/uploads/<random8>_<sanitized-basename>`; directory parts in the client filename are discarded, existing files are never overwritten. Response `filename` is the sanitized name. |

All state-changing requests and every WebSocket must come from the same origin (or the legacy `:5500` UI) with a loopback `Host`; otherwise **403** / WS close **1008**.

**Session token:** every `/api/*` route except `/api/health` needs `X-Octopus-Token: <data/.session_token>` (or `Authorization: Bearer …`), else **401**. WebSockets send it as subprotocols `["octopus.v1", "octopus.token.<token>"]`; the server accepts with `octopus.v1`.

### Observability, memory, MCP
| Method | Path | Description |
| :-- | :-- | :-- |
| `GET` | `/api/audit?limit=100` | Newest audit-log entries (`ts, conversation, tool, risk, approval, status, code, duration_ms, arguments`) |
| `GET` | `/api/memory?limit=50&offset=<id>` | Page of long-term memories `{enabled, total, items:[{id, conv_id, role, timestamp, content}], next_offset}` |
| `DELETE` | `/api/memory/{id}` | Forget one memory (UUID; 400 otherwise) |
| `DELETE` | `/api/memory?conv_id=<id>` | Forget every memory of a conversation |
| `GET` | `/api/mcp` | MCP server status `{servers:{name:{state, tools, protocol, error?}}, tools:[…]}` |

---

## WebSocket protocol

Endpoint: `ws://127.0.0.1:8000/ws/chat/{conv_id}` (the conversation must already exist, else the socket closes with code `1008`).

Authenticate by offering two subprotocols — browsers cannot set WebSocket headers:

```js
new WebSocket(url, ["octopus.v1", "octopus.token." + token])   // server accepts "octopus.v1"
```

Non-browser clients may send the `X-Octopus-Token` header instead. Missing or wrong token ⇒ close `1008`.

### Client → server
```jsonc
{ "content": "your message" }     // send a user message
{ "type": "stop" }                // cancel the in-flight response (pending approvals are denied)
{ "type": "approval_response", "id": "<approval id>", "approved": true }   // answer an approval_request
```
- Sending a new message while one is still streaming is rejected with an `error` event ("Still processing the previous message.").

### Server → client (event stream)
Each frame is one JSON object with a `type`:

| `type` | Fields | Meaning |
| :-- | :-- | :-- |
| `text` | `content` | a streamed token chunk (append to the current message) |
| `tool_start` | `tool`, `arguments`, `id` | a tentacle began |
| `tool_result` | `tool`, `result`, `id`, `duration_ms` | a tentacle finished (`result.status` = success/error/…) |
| `retry` | `attempt`, `max`, `delay`, `error` | a transient provider error; the same request is retried after `delay` s |
| `plan` | `steps: [{title, status}]` | the live plan checklist changed |
| `approval_request` | `id`, `tool`, `risk`, `arguments`, `timeout` | the agent wants to run a sensitive/destructive action and is **waiting** for `approval_response` |
| `approval_expired` | `id` | no answer within `timeout` — treated as denied |
| `status` | `status` (`completed`/`incomplete`/`cancelled`/`error`), `reason?` (`max_iterations`/`tool_budget`/`time_budget`), `duration_ms`, `tool_calls` | final, backend-determined outcome of the turn (sent before `done`) |
| `error` | `content` | a recoverable error message |
| `done` | `content` | the turn ended (also sent after `stop`) |

### Example exchange
```text
→ { "content": "list the files and plan it" }
← { "type": "text", "content": "Planning. " }
← { "type": "tool_start", "tool": "update_plan", "id": "pl", "arguments": {…} }
← { "type": "tool_start", "tool": "file_operations", "id": "fo", "arguments": {…} }
← { "type": "tool_result", "tool": "update_plan", "id": "pl", "result": {…} }
← { "type": "plan", "steps": [ {"title":"list files","status":"in_progress"} ] }
← { "type": "tool_result", "tool": "file_operations", "id": "fo", "result": {…} }
← { "type": "text", "content": "Done — I listed the workspace." }
← { "type": "status", "status": "completed", "duration_ms": 842, "tool_calls": 2 }
← { "type": "done", "content": "" }
```

---

## curl quickstart

```bash
# health (public)
curl 127.0.0.1:8000/api/health

# everything else needs the session token
AUTH="X-Octopus-Token: $(cat data/.session_token)"

# create a conversation
CID=$(curl -s -H "$AUTH" -XPOST 127.0.0.1:8000/api/conversations | python3 -c 'import sys,json;print(json.load(sys.stdin)["id"])')

# list ollama models
curl -H "$AUTH" 127.0.0.1:8000/api/models/ollama

# set the provider/model
curl -H "$AUTH" -XPOST 127.0.0.1:8000/api/config -H 'Content-Type: application/json' \
  -d '{"llm_provider":"ollama","model":"llama3.2"}'

# last tool calls (audit log)
curl -H "$AUTH" '127.0.0.1:8000/api/audit?limit=20'
```

WebSocket is easiest from the browser UI, or a small Python client using `websockets`.
