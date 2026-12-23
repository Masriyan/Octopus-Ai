"""Offline execution-policy regressions; no real providers, memory, or tools."""
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import AsyncMock, Mock

import pytest

from tools import BaseTool, ToolRegistry
from tools.plan_tool import PlanTool


class ProbeTool(BaseTool):
    name = "shell_probe"
    parameters = {
        "type": "object",
        "properties": {"command": {"type": "string"}, "timeout": {"type": "integer"}},
        "required": ["command"],
    }

    async def execute(self, **kwargs):
        return {"status": "success"}


@pytest.fixture
def harness(monkeypatch):
    config = {"llm_provider": "fake", "tool_mode": "native",
              "tools_enabled": {"shell": True, "plan": True, "delegate": True}}
    config_module = ModuleType("config")
    config_module.get_config = lambda: config
    monkeypatch.setitem(sys.modules, "config", config_module)
    providers = ModuleType("llm_providers")
    monkeypatch.setitem(sys.modules, "llm_providers", providers)
    memory = ModuleType("memory")
    memory.MemoryManager = Mock
    monkeypatch.setitem(sys.modules, "memory", memory)
    registry = ToolRegistry()
    tool = ProbeTool()
    tool.execute = AsyncMock(return_value={"status": "success"})
    registry.register(tool)
    registry.register(PlanTool())
    return config, providers, registry, tool


@pytest.mark.asyncio
@pytest.mark.parametrize("case,code", [
    ("disabled", "category_disabled"), ("missing", "category_disabled"),
    ("truthy", "category_disabled"), ("unknown", "unknown_tool"),
    ("category", "unknown_category"), ("off", "tool_not_allowed"),
])
async def test_execution_denies_policy(harness, case, code):
    config, _, registry, tool = harness
    name = tool.name
    if case == "disabled":
        config["tools_enabled"]["shell"] = False
    elif case == "missing":
        config["tools_enabled"] = {}
    elif case == "truthy":
        config["tools_enabled"]["shell"] = "true"
    elif case == "unknown":
        name = "missing_tool"
    elif case == "category":
        tool.category = "unknown"
        config["tools_enabled"]["unknown"] = True
    elif case == "off":
        config["tool_mode"] = "off"
    result = await registry.execute(name, {"command": "unused"})
    assert result["status"] == "blocked"
    assert result["code"] == code
    assert "denied" in result["error"]
    tool.execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [None, [], "{}", False, {},
    {"command": 1}, {"command": "ok", "timeout": True},
    {"command": "ok", "timeout": "3"}, {"command": "ok", "extra": True}])
async def test_invalid_arguments(harness, args):
    _, _, registry, tool = harness
    assert (await registry.execute(tool.name, args))["code"] == "invalid_arguments"
    tool.execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("steps", [[{}], ["bad"], [{"title": "x", "status": "invalid"}]])
async def test_nested_schema_validation(harness, steps):
    registry = harness[2]
    assert (await registry.execute("update_plan", {"steps": steps}))["code"] == "invalid_arguments"


@pytest.mark.asyncio
async def test_permission_rechecked_after_schema_advertisement(harness):
    config, _, registry, tool = harness
    assert registry.get_enabled_schemas(config["tools_enabled"])
    assert await registry.execute(tool.name, {"command": "ok"}) == {"status": "success"}
    tool.execute.assert_awaited_once_with(command="ok")
    config["tools_enabled"]["shell"] = False
    assert (await registry.execute(tool.name, {"command": "ok"}))["code"] == "category_disabled"
    tool.execute.assert_awaited_once()
    assert registry.get_enabled_schemas({}) == []
    tool.category = "unknown"
    assert registry.get_enabled_schemas({"unknown": True}) == []


class Provider:
    supports_native_tools = True

    def __init__(self, calls, emulated=False):
        self.calls = calls
        self.emulated = emulated
        self.turn = 0
        self.messages = None

    async def chat_stream(self, messages, **kwargs):
        self.messages = messages
        self.turn += 1
        if self.turn == 1:
            if self.emulated:
                call = self.calls[0]
                yield {"type": "text", "content": json.dumps({
                    "tool": call["name"], "arguments": call["arguments"]})}
            else:
                yield {"type": "tool_calls", "tool_calls": self.calls}
        else:
            yield {"type": "text", "content": "finished"}


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["native", "emulated", "off"])
@pytest.mark.parametrize("name,args,code", [
    ("shell_probe", {"command": "ok"}, "category_disabled"),
    ("missing", {}, "unknown_tool"),
    ("update_plan", [], "invalid_arguments"),
])
async def test_agent_paths_use_gate(harness, monkeypatch, mode, name, args, code):
    config, providers, registry, tool = harness
    config["tool_mode"] = mode
    config["tools_enabled"]["shell"] = False
    provider = Provider([{"name": name, "arguments": args}], emulated=mode == "emulated")
    providers.get_provider = lambda *a: provider
    spec = importlib.util.spec_from_file_location(
        "authorization_test_agent", Path(__file__).parents[1] / "agent.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "registry", registry)
    agent = module.OctopusAgent()
    agent._tools_registered = True
    agent._build_messages = Mock(return_value=[{"role": "system", "content": "test"}])
    agent._retrieve_memories = AsyncMock(return_value=None)
    gate = AsyncMock(wraps=registry.execute)
    monkeypatch.setattr(registry, "execute", gate)
    events = [e async for e in agent.process_message("test", "test")]
    result = next(e["result"] for e in events if e["type"] == "tool_result")
    assert result["code"] == ("tool_not_allowed" if mode == "off" and name != "missing" else code)
    assert gate.await_args.args == (name, args)
    tool.execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("native,tool_mode,expected", [
    (False, "auto", "emulated"), (True, "emulated", "emulated"),
    (False, "native", "none"), (True, "auto", "native"),
])
async def test_delegate_tool_mode_matches_main_agent(harness, monkeypatch, native,
                                                     tool_mode, expected):
    """Sub-agents must reach tools the same way the main agent does, and must
    never report tool-less output as if tools had run."""
    from tools import delegate_tool

    config, providers, registry, tool = harness
    registry.register(delegate_tool.DelegateTool())
    config["tool_mode"] = tool_mode
    provider = Provider([{"name": "update_plan", "arguments": {"steps": []}}],
                        emulated=expected == "emulated")
    provider.supports_native_tools = native
    providers.get_provider = lambda *a: provider
    monkeypatch.setattr(delegate_tool, "registry", registry)

    result = await registry.execute("delegate_task", {"objective": "check"})

    assert result["tool_mode"] == expected
    # In "none" mode the sub-agent gets no schemas, so any tool call a provider
    # still emits must be blocked rather than executed.
    assert result["tools_executed"] == (0 if expected == "none" else 1)
    assert result["tools_blocked"] == (1 if expected == "none" else 0)
    tool.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_delegate_blocked_when_tool_mode_off(harness, monkeypatch):
    """tool_mode=off denies delegation itself, so no sub-agent ever starts."""
    from tools import delegate_tool

    config, providers, registry, tool = harness
    registry.register(delegate_tool.DelegateTool())
    config["tool_mode"] = "off"
    providers.get_provider = lambda *a: pytest.fail("Sub-agent started while tools were off")
    monkeypatch.setattr(delegate_tool, "registry", registry)

    result = await registry.execute("delegate_task", {"objective": "check"})

    assert result["status"] == "blocked"
    assert result["code"] == "tool_not_allowed"


@pytest.mark.asyncio
async def test_delegate_emulated_children_are_gated(harness, monkeypatch):
    """Emulated sub-agent actions go through the same policy gate."""
    from tools import delegate_tool

    config, providers, registry, tool = harness
    registry.register(delegate_tool.DelegateTool())
    config["tool_mode"] = "emulated"
    config["tools_enabled"]["shell"] = False
    provider = Provider([{"name": "shell_probe", "arguments": {"command": "unused"}}],
                        emulated=True)
    provider.supports_native_tools = False
    providers.get_provider = lambda *a: provider
    monkeypatch.setattr(delegate_tool, "registry", registry)

    result = await registry.execute("delegate_task", {"objective": "check"})

    assert result["tools_blocked"] == 1
    assert result["tools_executed"] == 0
    observations = [m for m in provider.messages if m["role"] == "user"
                    and "<observation" in m["content"]]
    assert "category_disabled" in observations[0]["content"]
    tool.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_delegate_children_use_gate_and_cannot_recurse(harness, monkeypatch):
    from tools import delegate_tool

    config, providers, registry, tool = harness
    delegate = delegate_tool.DelegateTool()
    registry.register(delegate)
    config["tools_enabled"]["shell"] = False
    calls = [{"name": "shell_probe", "arguments": {"command": "unused"}},
             {"name": "missing", "arguments": {}},
             {"name": "update_plan", "arguments": []},
             {"name": "delegate_task", "arguments": {"objective": "recurse"}},
             {"name": "update_plan", "arguments": {"steps": []}}]
    provider = Provider(calls)
    providers.get_provider = lambda *a: provider
    monkeypatch.setattr(delegate_tool, "registry", registry)
    gate = AsyncMock(wraps=registry.execute)
    monkeypatch.setattr(registry, "execute", gate)
    result = await registry.execute("delegate_task", {"objective": "test"})
    assert result["status"] == "success"
    assert gate.await_count == 6
    results = [json.loads(m["content"]) for m in provider.messages if m["role"] == "tool"]
    assert [r.get("code") for r in results] == [
        "category_disabled", "unknown_tool", "invalid_arguments", "tool_not_allowed", None]
    assert results[-1]["status"] == "success"
    tool.execute.assert_not_awaited()
