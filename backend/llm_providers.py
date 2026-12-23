"""
Octopus AI — LLM Providers (Brain)
Multi-provider LLM integration: OpenAI, Anthropic, Gemini, Ollama.
"""
import json
from abc import ABC, abstractmethod
from typing import AsyncGenerator


class BaseLLMProvider(ABC):
    """Base class for LLM providers."""

    # Whether this provider can call tools via a native function-calling API.
    # When False, the agent falls back to prompt-based tool emulation so even
    # small/local models can still drive the tentacles.
    supports_native_tools: bool = True

    @abstractmethod
    async def chat_stream(
        self, messages: list, tools: list = None, model: str = None, temperature: float = 0.7
    ) -> AsyncGenerator[dict, None]:
        """Stream chat completions. Yields dicts with keys: type, content, tool_calls, done."""
        pass

    @abstractmethod
    async def chat(
        self, messages: list, tools: list = None, model: str = None, temperature: float = 0.7
    ) -> dict:
        """Non-streaming chat completion."""
        pass


class OpenAIProvider(BaseLLMProvider):
    def __init__(self, api_key: str, base_url: str = None):
        from urllib.parse import urlparse
        api_key = (api_key or "").strip()
        if not base_url or urlparse(base_url).hostname == "api.openai.com":
            if not api_key:
                raise ValueError("OpenAI API key missing. Configure Settings > OpenAI or OPENAI_API_KEY.")
            if api_key.startswith("lv-"):
                raise ValueError("LapakVIP keys cannot be used with OpenAI. Select LapakVIP and set LAPAKVIP_API_KEY, or configure a genuine OpenAI key. Check the launching shell environment, which overrides .env.")
        from openai import AsyncOpenAI
        kwargs = {"api_key": api_key or "not-needed"}
        kwargs["base_url"] = base_url or "https://api.openai.com/v1"
        # Retries are done once, by the agent (provider_retry): SDK retries would
        # multiply them (3x3 requests per error) and hide them from the UI.
        self.client = AsyncOpenAI(max_retries=0, **kwargs)

    @staticmethod
    def _wire_messages(messages: list) -> list:
        """Drop internal-only fields (provider_meta) that strict OpenAI-style
        APIs reject as unknown properties."""
        out = []
        for m in messages:
            if m.get("tool_calls"):
                m = {**m, "tool_calls": [{k: v for k, v in tc.items() if k != "provider_meta"}
                                         for tc in m["tool_calls"]]}
            out.append(m)
        return out

    async def chat_stream(self, messages, tools=None, model="gpt-4o-mini", temperature=0.7):
        kwargs = {
            "model": model,
            "messages": self._wire_messages(messages),
            "temperature": temperature,
            "stream": True,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        stream = await self.client.chat.completions.create(**kwargs)

        tool_calls_acc = {}  # Accumulate tool call chunks

        async for chunk in stream:
            delta = chunk.choices[0].delta if chunk.choices else None
            if not delta:
                continue

            # Text content
            if delta.content:
                yield {"type": "text", "content": delta.content, "done": False}

            # Tool calls (streamed in chunks)
            if delta.tool_calls:
                for tc in delta.tool_calls:
                    idx = tc.index
                    if idx not in tool_calls_acc:
                        tool_calls_acc[idx] = {
                            "id": tc.id or "",
                            "name": "",
                            "arguments": ""
                        }
                    if tc.id:
                        tool_calls_acc[idx]["id"] = tc.id
                    if tc.function:
                        if tc.function.name:
                            tool_calls_acc[idx]["name"] = tc.function.name
                        if tc.function.arguments:
                            tool_calls_acc[idx]["arguments"] += tc.function.arguments

            # Some OpenAI-compatible servers (vLLM, LM Studio, routers) finish a
            # tool-calling turn with finish_reason "stop": emit whatever calls
            # were streamed, whatever the finish reason says.
            if chunk.choices[0].finish_reason:
                if tool_calls_acc:
                    yield {"type": "tool_calls", "tool_calls": self._parse_calls(tool_calls_acc), "done": False}
                    tool_calls_acc = {}
                yield {"type": "done", "content": "", "done": True}
                return

        if tool_calls_acc:  # stream ended without any finish_reason
            yield {"type": "tool_calls", "tool_calls": self._parse_calls(tool_calls_acc), "done": False}
        yield {"type": "done", "content": "", "done": True}

    @staticmethod
    def _parse_calls(acc: dict) -> list:
        parsed = []
        for idx in sorted(acc):
            tc = acc[idx]
            try:
                args = json.loads(tc["arguments"]) if tc["arguments"] else {}
            except json.JSONDecodeError:
                # Surface the malformed JSON instead of silently calling with {}.
                args = {"_invalid_json_arguments": tc["arguments"][:500]}
            parsed.append({"id": tc["id"] or f"call_{idx}_{tc['name']}",
                           "name": tc["name"], "arguments": args})
        return parsed

    async def chat(self, messages, tools=None, model="gpt-4o-mini", temperature=0.7):
        kwargs = {
            "model": model,
            "messages": self._wire_messages(messages),
            "temperature": temperature,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        response = await self.client.chat.completions.create(**kwargs)
        msg = response.choices[0].message

        result = {"type": "text", "content": msg.content or "", "tool_calls": []}

        if msg.tool_calls:
            for tc in msg.tool_calls:
                try:
                    args = json.loads(tc.function.arguments)
                except json.JSONDecodeError:
                    args = {}
                result["tool_calls"].append({
                    "id": tc.id,
                    "name": tc.function.name,
                    "arguments": args
                })
            result["type"] = "tool_calls"

        return result


class AnthropicProvider(BaseLLMProvider):
    def __init__(self, api_key: str):
        from anthropic import AsyncAnthropic
        self.client = AsyncAnthropic(api_key=api_key, max_retries=0)  # see provider_retry

    def _convert_tools_to_anthropic(self, tools: list) -> list:
        """Convert OpenAI tool format to Anthropic format."""
        converted = []
        for tool in tools:
            func = tool.get("function", tool)
            converted.append({
                "name": func["name"],
                "description": func.get("description", ""),
                "input_schema": func.get("parameters", {})
            })
        return converted

    @staticmethod
    def _convert_messages_to_anthropic(messages: list) -> tuple:
        """Convert canonical OpenAI messages to Anthropic format.

        Handles assistant `tool_calls` → `tool_use` blocks, groups tool
        results into a single user turn of `tool_result` blocks, accumulates
        all system messages, and merges consecutive same-role turns so the
        result strictly alternates user/assistant as the API requires.
        """
        system_parts = []
        converted = []

        def push(role: str, content):
            # content is either a str or a list of blocks
            if converted and converted[-1]["role"] == role:
                prev = converted[-1]["content"]
                prev_blocks = prev if isinstance(prev, list) else [{"type": "text", "text": prev}]
                new_blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
                converted[-1]["content"] = prev_blocks + new_blocks
            else:
                converted.append({"role": role, "content": content})

        pending_tool_results = []

        def flush_tools():
            nonlocal pending_tool_results
            if pending_tool_results:
                push("user", pending_tool_results)
                pending_tool_results = []

        for msg in messages:
            role = msg.get("role")
            content = msg.get("content")

            if role == "system":
                if content:
                    system_parts.append(content)
                continue

            if role == "tool":
                pending_tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": msg.get("tool_call_id", ""),
                    "content": content or "",
                })
                continue

            # Any non-tool message ends a run of tool results
            flush_tools()

            if role == "user":
                push("user", content or "")
            elif role == "assistant":
                blocks = []
                if content:
                    blocks.append({"type": "text", "text": content})
                for tc in msg.get("tool_calls", []) or []:
                    fn = tc.get("function", tc)
                    raw_args = fn.get("arguments", {})
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    except (json.JSONDecodeError, TypeError):
                        args = {}
                    blocks.append({
                        "type": "tool_use",
                        "id": tc.get("id", ""),
                        "name": fn.get("name", ""),
                        "input": args or {},
                    })
                if blocks:
                    push("assistant", blocks)

        flush_tools()
        return "\n\n".join(system_parts), converted

    async def chat_stream(self, messages, tools=None, model="claude-sonnet-4-20250514", temperature=0.7):
        system, conv_messages = self._convert_messages_to_anthropic(messages)

        kwargs = {
            "model": model,
            "messages": conv_messages,
            "max_tokens": 4096,
            "temperature": temperature,
        }
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = self._convert_tools_to_anthropic(tools)

        async with self.client.messages.stream(**kwargs) as stream:
            current_tool = None

            async for event in stream:
                if event.type == "content_block_start":
                    if hasattr(event.content_block, "type"):
                        if event.content_block.type == "tool_use":
                            current_tool = {
                                "id": event.content_block.id,
                                "name": event.content_block.name,
                                "arguments": ""
                            }
                elif event.type == "content_block_delta":
                    if hasattr(event.delta, "text"):
                        yield {"type": "text", "content": event.delta.text, "done": False}
                    elif hasattr(event.delta, "partial_json"):
                        if current_tool:
                            current_tool["arguments"] += event.delta.partial_json
                elif event.type == "content_block_stop":
                    if current_tool:
                        try:
                            args = json.loads(current_tool["arguments"])
                        except json.JSONDecodeError:
                            args = {}
                        yield {
                            "type": "tool_calls",
                            "tool_calls": [{
                                "id": current_tool["id"],
                                "name": current_tool["name"],
                                "arguments": args
                            }],
                            "done": False
                        }
                        current_tool = None
                elif event.type == "message_stop":
                    yield {"type": "done", "content": "", "done": True}

    async def chat(self, messages, tools=None, model="claude-sonnet-4-20250514", temperature=0.7):
        system, conv_messages = self._convert_messages_to_anthropic(messages)

        kwargs = {
            "model": model,
            "messages": conv_messages,
            "max_tokens": 4096,
            "temperature": temperature,
        }
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = self._convert_tools_to_anthropic(tools)

        response = await self.client.messages.create(**kwargs)

        result = {"type": "text", "content": "", "tool_calls": []}
        for block in response.content:
            if block.type == "text":
                result["content"] += block.text
            elif block.type == "tool_use":
                result["tool_calls"].append({
                    "id": block.id,
                    "name": block.name,
                    "arguments": block.input
                })
                result["type"] = "tool_calls"

        return result


class OllamaProvider(BaseLLMProvider):
    """Local Ollama runtime. Modern Ollama exposes an OpenAI-style tool API,
    so we pass tool schemas through and parse `message.tool_calls`."""

    supports_native_tools = True

    def __init__(self, base_url: str = "http://localhost:11434"):
        self.base_url = base_url.rstrip("/")

    @staticmethod
    def _convert_messages(messages: list) -> list:
        """Map canonical OpenAI messages to Ollama's chat schema.

        Ollama wants assistant tool calls as `tool_calls=[{function:{name,
        arguments(dict)}}]` and tool results as `{role:'tool', content, ...}`.
        """
        out = []
        for msg in messages:
            role = msg.get("role")
            if role == "assistant" and msg.get("tool_calls"):
                calls = []
                for tc in msg["tool_calls"]:
                    fn = tc.get("function", tc)
                    raw = fn.get("arguments", {})
                    try:
                        args = json.loads(raw) if isinstance(raw, str) else raw
                    except (json.JSONDecodeError, TypeError):
                        args = {}
                    calls.append({"function": {"name": fn.get("name", ""), "arguments": args or {}}})
                out.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
            elif role == "tool":
                out.append({
                    "role": "tool",
                    "content": msg.get("content") or "",
                    "tool_name": msg.get("name", ""),
                })
            else:
                out.append({"role": role, "content": msg.get("content") or ""})
        return out

    async def chat_stream(self, messages, tools=None, model="llama3.2", temperature=0.7):
        import httpx

        payload = {
            "model": model,
            "messages": self._convert_messages(messages),
            "stream": True,
            "options": {"temperature": temperature},
        }
        if tools:
            payload["tools"] = tools  # Ollama accepts the OpenAI function schema

        collected_calls = []
        async with httpx.AsyncClient(timeout=300) as client:
            async with client.stream("POST", f"{self.base_url}/api/chat", json=payload) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    try:
                        detail = json.loads(body).get("error", body)
                    except (json.JSONDecodeError, AttributeError):
                        detail = body
                    raise RuntimeError(f"Ollama error {response.status_code}: {str(detail)[:300]}")
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if data.get("error"):
                        raise RuntimeError(f"Ollama error: {str(data['error'])[:300]}")

                    message = data.get("message", {})
                    if message.get("content"):
                        yield {"type": "text", "content": message["content"], "done": False}

                    for tc in message.get("tool_calls", []) or []:
                        fn = tc.get("function", {})
                        args = fn.get("arguments", {})
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except json.JSONDecodeError:
                                args = {}
                        collected_calls.append({
                            "id": f"call_{len(collected_calls)}_{fn.get('name','')}",
                            "name": fn.get("name", ""),
                            "arguments": args or {},
                        })

                    if data.get("done"):
                        if collected_calls:
                            yield {"type": "tool_calls", "tool_calls": collected_calls, "done": False}
                        yield {"type": "done", "content": "", "done": True}

    async def chat(self, messages, tools=None, model="llama3.2", temperature=0.7):
        import httpx

        payload = {
            "model": model,
            "messages": self._convert_messages(messages),
            "stream": False,
            "options": {"temperature": temperature},
        }
        if tools:
            payload["tools"] = tools

        async with httpx.AsyncClient(timeout=300) as client:
            response = await client.post(f"{self.base_url}/api/chat", json=payload)
            data = response.json()
        if response.status_code >= 400 or data.get("error"):
            raise RuntimeError(f"Ollama error {response.status_code}: {str(data.get('error', ''))[:300]}")

        message = data.get("message", {})
        result = {"type": "text", "content": message.get("content", ""), "tool_calls": []}
        for i, tc in enumerate(message.get("tool_calls", []) or []):
            fn = tc.get("function", {})
            args = fn.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            result["tool_calls"].append({
                "id": f"call_{i}_{fn.get('name','')}",
                "name": fn.get("name", ""),
                "arguments": args or {},
            })
        if result["tool_calls"]:
            result["type"] = "tool_calls"
        return result

    async def list_models(self) -> list:
        """List locally available Ollama models."""
        import httpx
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                response = await client.get(f"{self.base_url}/api/tags")
                data = response.json()
                return [m["name"] for m in data.get("models", [])]
        except Exception:
            return []


class LocalOpenAIProvider(OpenAIProvider):
    """Any OpenAI-compatible local server (LM Studio, llama.cpp, vLLM,
    text-generation-webui, ...). Reuses the OpenAI wire format against a
    custom base_url; most such servers support native tool calling."""

    supports_native_tools = True

    def __init__(self, base_url: str = "http://localhost:1234/v1", api_key: str = "not-needed"):
        super().__init__(api_key=api_key, base_url=base_url)

    async def list_models(self) -> list:
        try:
            models = await self.client.models.list()
            return [m.id for m in models.data]
        except Exception:
            return []


class LapakVIPProvider(OpenAIProvider):
    """LapakVIP Router — an OpenAI-compatible aggregator that fronts many
    upstream models (Anthropic, OpenAI, Google, DeepSeek, ...) behind a single
    key. Model ids are namespaced, e.g. "lv/claude-sonnet-4.5".

    Only the OpenAI-compatible surface is used, so native tool calling works
    for upstream models that support it. Tool support varies per upstream
    model; if a model ignores tools, switch tool_mode to "emulated".
    """

    DEFAULT_BASE_URL = "https://router.lapakvip.com/api/v1"
    DEFAULT_MODEL = "lv/claude-sonnet-4.5"

    supports_native_tools = True

    def __init__(self, api_key: str, base_url: str = None):
        if not api_key:
            raise ValueError("LapakVIP API key not configured. Set it in Settings.")
        super().__init__(api_key=api_key, base_url=base_url or self.DEFAULT_BASE_URL)

    async def list_models(self) -> list:
        """Live model list from the router; empty on failure so callers can
        fall back to a static list instead of showing a hard error.

        The router lists **bare** ids ("deepseek-3.2") but accepts and documents
        the namespaced form ("lv/deepseek-3.2"). Both work on the wire, so we
        normalize to the documented shape — otherwise a saved model id would
        stop matching the list and the UI would silently select another model.
        """
        try:
            models = await self.client.models.list()
        except Exception:
            return []
        return sorted(
            m.id if m.id.startswith("lv/") else f"lv/{m.id}"
            for m in models.data
        )


class GeminiProvider(BaseLLMProvider):
    """Google Gemini API provider. Authenticates with an API key."""

    def __init__(self, api_key: str = None):
        from google import genai

        if not api_key:
            raise ValueError("api_key must be provided")
        self.client = genai.Client(api_key=api_key)

    def _convert_tools_to_gemini(self, tools: list) -> list:
        """Convert OpenAI tool format to Gemini function declarations.

        The JSON Schema is passed through as-is (``parameters_json_schema``) so
        nested ``items``, ``enum`` and object properties survive; the old
        hand-rolled flattening dropped them (arrays without ``items`` are
        rejected by the API, enums silently disappeared)."""
        from google.genai import types

        declarations = []
        for tool in tools:
            func = tool.get("function", tool)
            declarations.append(types.FunctionDeclaration(
                name=func["name"],
                description=func.get("description", ""),
                parameters_json_schema=func.get("parameters") or {"type": "object", "properties": {}},
            ))
        return [types.Tool(function_declarations=declarations)]

    def _convert_messages_to_gemini(self, messages: list) -> tuple:
        """Convert canonical OpenAI messages to Gemini format.

        Reconstructs assistant `tool_calls` → `function_call` parts, maps tool
        results to `function_response` parts using the *stored* function name
        (never a mangled id), groups consecutive tool results into one user
        turn, and accumulates system text into a single system_instruction.
        """
        from google.genai import types

        system_parts = []
        contents = []
        pending_fn_responses = []

        def flush_fn():
            nonlocal pending_fn_responses
            if pending_fn_responses:
                contents.append(types.Content(role="user", parts=pending_fn_responses))
                pending_fn_responses = []

        for msg in messages:
            role = msg.get("role")
            content = msg.get("content")

            if role == "system":
                if content:
                    system_parts.append(content)
                continue

            if role == "tool":
                name = msg.get("name") or "function"
                try:
                    data = json.loads(content) if isinstance(content, str) else content
                except (json.JSONDecodeError, TypeError):
                    data = {"result": content}
                if not isinstance(data, dict):
                    data = {"result": data}
                pending_fn_responses.append(
                    types.Part.from_function_response(name=name, response=data)
                )
                continue

            flush_fn()

            if role == "user":
                contents.append(types.Content(
                    role="user", parts=[types.Part.from_text(text=content or "")]
                ))
            elif role == "assistant":
                parts = []
                if content:
                    parts.append(types.Part.from_text(text=content))
                for tc in msg.get("tool_calls", []) or []:
                    fn = tc.get("function", tc)
                    raw_args = fn.get("arguments", {})
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    except (json.JSONDecodeError, TypeError):
                        args = {}
                    part = types.Part.from_function_call(name=fn.get("name", ""), args=args or {})
                    # Gemini 3 requires the thought signature of each function
                    # call to be sent back within the turn (base64 round-trip).
                    sig = (tc.get("provider_meta") or {}).get("gemini_thought_signature")
                    if sig:
                        import base64
                        part.thought_signature = base64.b64decode(sig)
                    parts.append(part)
                if parts:
                    contents.append(types.Content(role="model", parts=parts))

        flush_fn()
        system_instruction = "\n\n".join(system_parts) if system_parts else None
        return system_instruction, contents

    async def chat_stream(self, messages, tools=None, model="gemini-3-flash-preview", temperature=0.7):
        from google.genai import types

        system_instruction, contents = self._convert_messages_to_gemini(messages)

        config = types.GenerateContentConfig(
            temperature=temperature,
            max_output_tokens=4096,
        )
        if system_instruction:
            config.system_instruction = system_instruction
        if tools:
            config.tools = self._convert_tools_to_gemini(tools)

        # Async client: the sync SDK iterator blocked the whole event loop
        # (every WebSocket) for the duration of the stream. Errors propagate
        # to the agent, which reports them as errors, not as model text.
        stream = await self.client.aio.models.generate_content_stream(
            model=model, contents=contents, config=config,
        )
        n_calls = 0
        async for chunk in stream:
            if not chunk.candidates:
                continue
            candidate = chunk.candidates[0]
            if not candidate.content or not candidate.content.parts:
                continue
            for part in candidate.content.parts:
                if part.text and not getattr(part, "thought", False):
                    yield {"type": "text", "content": part.text, "done": False}
                elif part.function_call:
                    yield {"type": "tool_calls",
                           "tool_calls": [self._function_call(part, n_calls)], "done": False}
                    n_calls += 1

        yield {"type": "done", "content": "", "done": True}

    @staticmethod
    def _function_call(part, index: int) -> dict:
        fc = part.function_call
        call = {
            # Unique per turn: the same tool may be called several times.
            "id": fc.id or f"call_{index}_{fc.name}",
            "name": fc.name,
            "arguments": dict(fc.args) if fc.args else {},
        }
        sig = getattr(part, "thought_signature", None)
        if sig:
            import base64
            call["provider_meta"] = {"gemini_thought_signature": base64.b64encode(sig).decode()}
        return call

    async def chat(self, messages, tools=None, model="gemini-3-flash-preview", temperature=0.7):
        from google.genai import types

        system_instruction, contents = self._convert_messages_to_gemini(messages)

        config = types.GenerateContentConfig(
            temperature=temperature,
            max_output_tokens=4096,
        )
        if system_instruction:
            config.system_instruction = system_instruction
        if tools:
            config.tools = self._convert_tools_to_gemini(tools)

        response = await self.client.aio.models.generate_content(
            model=model,
            contents=contents,
            config=config,
        )

        result = {"type": "text", "content": "", "tool_calls": []}

        if response.candidates and response.candidates[0].content:
            for part in response.candidates[0].content.parts or []:
                if part.text and not getattr(part, "thought", False):
                    result["content"] += part.text
                elif part.function_call:
                    result["tool_calls"].append(self._function_call(part, len(result["tool_calls"])))
                    result["type"] = "tool_calls"

        return result


# Fallback hints only, shown when live discovery is unavailable (no key or
# offline). They go stale; discover_models() is the source of truth.
STATIC_MODELS = {
    "openai": ["gpt-4o", "gpt-4o-mini"],
    "anthropic": ["claude-sonnet-4-20250514", "claude-3-5-haiku-20241022"],
    "gemini": ["gemini-3-flash-preview", "gemini-2.5-flash", "gemini-2.5-pro"],
}

_NON_CHAT = ("embedding", "whisper", "tts", "dall-e", "moderation", "transcribe",
             "image", "realtime", "audio", "search", "davinci", "babbage")


async def discover_models(provider: BaseLLMProvider) -> list:
    """Ask the provider which models this key can use (chat-capable only)."""
    if isinstance(provider, GeminiProvider):
        names = []
        async for m in await provider.client.aio.models.list():
            actions = getattr(m, "supported_actions", None) or []
            if "generateContent" in actions:
                names.append(m.name.removeprefix("models/"))
        return sorted(names)
    if isinstance(provider, AnthropicProvider):
        return [m.id async for m in provider.client.models.list(limit=100)]
    if isinstance(provider, OpenAIProvider):
        page = await provider.client.models.list()
        return sorted(m.id for m in page.data if not any(t in m.id for t in _NON_CHAT))
    return []


def get_provider(provider_name: str, config: dict) -> BaseLLMProvider:
    """Factory function to get the appropriate LLM provider."""
    if provider_name == "openai":
        api_key = config.get("api_keys", {}).get("openai", "")
        if not api_key:
            raise ValueError("OpenAI API key not configured. Set it in Settings.")
        return OpenAIProvider(api_key)
    elif provider_name == "anthropic":
        api_key = config.get("api_keys", {}).get("anthropic", "")
        if not api_key:
            raise ValueError("Anthropic API key not configured. Set it in Settings.")
        return AnthropicProvider(api_key)
    elif provider_name == "gemini":
        api_key = config.get("api_keys", {}).get("gemini", "")
        if not api_key:
            raise ValueError("Gemini API key not configured. Set it in Settings.")
        return GeminiProvider(api_key=api_key)
    elif provider_name == "ollama":
        base_url = config.get("ollama_base_url", "http://localhost:11434")
        return OllamaProvider(base_url)
    elif provider_name == "local":
        base_url = config.get("local_openai_base_url", "http://localhost:1234/v1")
        api_key = config.get("local_openai_api_key", "") or "not-needed"
        return LocalOpenAIProvider(base_url=base_url, api_key=api_key)
    elif provider_name == "lapakvip":
        api_key = config.get("api_keys", {}).get("lapakvip", "")
        if not api_key:
            raise ValueError("LapakVIP API key not configured. Set it in Settings.")
        base_url = config.get("lapakvip_base_url") or LapakVIPProvider.DEFAULT_BASE_URL
        return LapakVIPProvider(api_key=api_key, base_url=base_url)
    else:
        raise ValueError(f"Unknown provider: {provider_name}")
