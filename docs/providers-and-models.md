# 🧠 Providers & Models

Octopus speaks to five kinds of model backend through one uniform interface. This guide covers each, plus the **tool calling modes** that make even small local models tool-capable.

> 📎 Related: [Configuration](configuration.md) · [Agent Engine](agent-engine.md) · [Code Structure](code-structure.md#llm_providerspy--the-model-adapters)

---

## The provider interface

Every provider implements `BaseLLMProvider` in `backend/llm_providers.py`:

```python
class BaseLLMProvider:
    supports_native_tools: bool = True
    async def chat_stream(self, messages, tools=None, model=None, temperature=0.7): ...  # yields events
    async def chat(self, messages, tools=None, model=None, temperature=0.7): ...          # one-shot
```

`chat_stream` yields dicts the agent understands:
- `{"type": "text", "content": "…"}`
- `{"type": "tool_calls", "tool_calls": [{"id","name","arguments"}]}`
- `{"type": "done"}`

`get_provider(name, config)` is the factory that the agent calls.

---

## Supported providers

| Provider (`llm_provider`) | Class | Auth | Native tools | Notes |
| :-- | :-- | :-- | :-- | :-- |
| `openai` | `OpenAIProvider` | API key | ✅ | GPT-4o family |
| `anthropic` | `AnthropicProvider` | API key | ✅ | Claude (Sonnet/Haiku/Opus) |
| `gemini` | `GeminiProvider` | API key | ✅ | Gemini 3 / 2.5 |
| `ollama` | `OllamaProvider` | none (local) | ✅ | native tool calling via `/api/chat` |
| `local` | `LocalOpenAIProvider` | optional | ✅ | any OpenAI-compatible server (`base_url`) |
| `lapakvip` | `LapakVIPProvider` | API key (`lv-…`) | ✅ *(varies by upstream model)* | router fronting many upstream models |

### OpenAI
Set `OPENAI_API_KEY` (or in Settings). Models: `gpt-4o-mini`, `gpt-4o`, `gpt-4-turbo`. Also used internally by the **Image** tentacle (DALL·E).

### Anthropic
Set `ANTHROPIC_API_KEY`. The provider rebuilds `tool_use`/`tool_result` blocks, **merges consecutive same-role turns** (Anthropic requires strict alternation), and accumulates all system messages into one.

### Google Gemini
Set `GEMINI_API_KEY` (or in Settings).

The provider maps tool results to `function_response` using the **stored function name** (so multi-tool turns stay correct).

### Ollama (local, free)
```bash
curl -fsSL https://ollama.ai/install.sh | sh
ollama pull llama3.2        # choose a tool-capable model for best results
ollama serve               # usually auto-started
```
- Default endpoint `http://localhost:11434` (`OLLAMA_BASE_URL`).
- **Native tool calling** is used — Octopus passes the OpenAI tool schema and parses `message.tool_calls`.
- Installed models are **auto-discovered**: pick **Ollama**, then hit the ⟳ refresh in the header.

### Local (OpenAI-compatible)
For **LM Studio**, **llama.cpp** (`server`), **vLLM**, **text-generation-webui**, etc.
1. Start the server, e.g. LM Studio → "Local Server" on `http://localhost:1234/v1`.
2. Settings → **Local Runtimes**: set base URL, optional API key, and model name.
3. Select the **Local** provider. Models are listed via `/v1/models` (⟳ to refresh).

### LapakVIP Router
An **OpenAI-compatible aggregator**: one `lv-…` key reaches many upstream models
(Anthropic, OpenAI, Google, DeepSeek, Zhipu, xAI, Moonshot, MiniMax, Alibaba, …).
Model ids are namespaced, e.g. `lv/claude-sonnet-4.5`.

1. Get a key from the LapakVIP dashboard.
2. Settings → **API Keys** → *LapakVIP API Key* → **Save**.
3. Select the **LapakVIP** provider. Models are listed live via `/v1/models` (⟳ to refresh); a static shortlist is shown until a key is set.

Only the OpenAI-compatible surface is used, so `LapakVIPProvider` subclasses
`OpenAIProvider` and native tool calling works for upstream models that support it.

- Base URL defaults to `https://router.lapakvip.com/api/v1` (`LAPAKVIP_BASE_URL` to override for a proxy).
- **Tool support varies per upstream model.** If a model ignores tools, set `tool_mode: emulated`.
- The router bills **credits per token**, and costs differ sharply between models — `lv/deepseek-3.2` is far cheaper than `lv/claude-opus-5`. A drained balance returns **429**; a bad model id returns **400**. Current pricing lives in the LapakVIP docs, not here.
- Prompts and tool output leave your machine. For sensitive work prefer Ollama or Local.

---

## Tool modes

Configured by `tool_mode` (Settings → **Tool Calling Mode**). It decides *how* the agent drives tools:

| Mode | Behavior |
| :-- | :-- |
| `auto` *(default)* | Use **native** function-calling if the provider/model supports it, otherwise fall back to **emulation**. |
| `native` | Require native function-calling. If unsupported, tools are disabled for that turn. |
| `emulated` | Always use prompt-based emulation (works with *any* text model). |
| `off` | No tools — plain chat. |

### What emulation does
For models without native tools, the agent injects a small protocol into the prompt:

> To use a tool, reply with ONLY:
> ```action
> {"tool": "<name>", "arguments": { … }}
> ```
> …then you'll receive an `<observation>` with the result.

The agent buffers the model's reply, parses the action (so the raw JSON never reaches the UI), runs the tool, feeds back the observation, and loops — up to 8 steps. This is what lets a small local model still browse the web, run code, etc.

Details and the loop internals: **[Agent Engine](agent-engine.md#emulated-tool-calling)**.

---

## Errors and retries

Transient provider failures — HTTP 408/409/425/429/5xx/529, connection errors and timeouts — are retried by the agent up to `provider_max_retries` times (default 2) with exponential backoff, honouring a `Retry-After` header of up to 30 s. A retry only happens **before** the model streamed any text, and each one shows a "retrying" toast. The OpenAI and Anthropic SDK clients are created with `max_retries=0` so failures are not silently multiplied. Authentication errors, bad model ids (400/401/403/404) and a drained LapakVIP balance after the retries are reported immediately.

---

## Choosing a setup

| You want… | Use |
| :-- | :-- |
| Best quality, easiest | OpenAI / Anthropic / Gemini (cloud, API key) |
| Free & private, good tooling | **Ollama** with a tool-capable model + `tool_mode: auto` |
| A specific local server / GPU stack | **Local** (LM Studio / vLLM) via `base_url` |
| A tiny model that can't do native tools | any provider + `tool_mode: emulated` |
| Many models behind one key | **LapakVIP** (`lv/…` ids, billed in credits) |

---

## Adding a new provider

1. Subclass `BaseLLMProvider`; implement `chat_stream` + `chat`; set `supports_native_tools`.
2. Convert the canonical OpenAI-style messages to your API's format (see the Anthropic/Gemini converters for reference).
3. Add a branch in `get_provider(...)`.
4. (Optional) add `list_models()` and a case in `GET /api/models/{provider}`.
5. Add it to the frontend: a provider `<option>`/card and `getModelsFor`.

Step-by-step: **[Development Guide](development.md#adding-a-provider)**.
