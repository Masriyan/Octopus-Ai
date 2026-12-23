"""
Octopus AI — Tool System (Tentacles)
Base tool class and tool registry.
"""
import contextvars
import logging
import time
from abc import ABC, abstractmethod
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger("octopus.tools")


TOOL_CATEGORIES = frozenset({
    "shell", "file", "web", "code", "search", "image", "plan", "delegate", "mcp",
})

# Execution risk classes, least to most impactful.
RISK_LEVELS = ("read", "reversible", "sensitive", "destructive")

# approval_policy -> risk classes that need an explicit human decision.
APPROVAL_POLICIES = {
    "off": frozenset(),                                   # legacy: never ask
    "destructive": frozenset({"destructive"}),
    "sensitive": frozenset({"sensitive", "destructive"}),  # default
}
DEFAULT_APPROVAL_POLICY = "sensitive"

# The approver for the current agent run: an async callable
# (tool_name, arguments, risk) -> bool. It is set per WebSocket run in a
# ContextVar so concurrent conversations never share approvals, and it is
# inherited by gathered tool tasks and by delegated sub-agents. When unset
# (no interactive user), actions that need approval are DENIED: fail closed.
Approver = Callable[[str, dict, str], Awaitable[bool]]
current_approver: contextvars.ContextVar[Optional[Approver]] = contextvars.ContextVar(
    "octopus_current_approver", default=None)
# Conversation the current agent run belongs to (for the audit log).
current_conversation: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "octopus_current_conversation", default=None)


def _validate_arguments(value: Any, schema: dict, path: str = "arguments"):
    """Validate the schema subset used by built-in tools, without coercion."""
    supported = {"type", "properties", "required", "items", "enum",
                 "description", "default", "additionalProperties"}
    if set(schema) - supported:
        raise ValueError(f"{path}: unsupported schema constraints")
    types = {"object": dict, "array": list, "string": str,
             "integer": int, "number": (int, float), "boolean": bool,
             "null": type(None)}
    kind = schema.get("type")
    if kind not in types:
        raise ValueError(f"{path}: unsupported schema type")
    if not isinstance(value, types[kind]) or (
        kind in ("integer", "number") and isinstance(value, bool)
    ):
        raise ValueError(f"{path}: expected {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path}: value is not in the allowed enum")
    if kind == "object":
        for key in schema.get("required", []):
            if key not in value:
                raise ValueError(f"{path}.{key}: required argument missing")
        properties = schema.get("properties", {})
        for key, item in value.items():
            if key in properties:
                _validate_arguments(item, properties[key], f"{path}.{key}")
            elif schema.get("additionalProperties") is not True:
                raise ValueError(f"{path}.{key}: unknown argument")
    elif kind == "array":
        for index, item in enumerate(value):
            _validate_arguments(item, schema.get("items", {}), f"{path}[{index}]")


class BaseTool(ABC):
    """Base class for all Octopus tentacle tools."""
    name: str = ""
    # Permission category used by tools_enabled toggles. Defaults to the first
    # token of the tool name (e.g. "shell_execute" -> "shell").
    category: str = ""
    description: str = ""
    parameters: dict = {}

    @property
    def enable_key(self) -> str:
        return self.category or self.name.split("_")[0]

    def validate_arguments(self, arguments: dict) -> None:
        """Raise ValueError for arguments that do not fit ``parameters``."""
        _validate_arguments(arguments, self.parameters)

    def risk(self, arguments: dict) -> str:
        """Risk class of this call (see RISK_LEVELS). Override per tool."""
        return "read"

    @abstractmethod
    async def execute(self, **kwargs) -> dict:
        """Execute the tool and return results."""
        pass

    def to_function_schema(self) -> dict:
        """Convert to OpenAI-compatible function schema."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            }
        }


class ToolRegistry:
    """Registry of all available tentacle tools."""

    def __init__(self):
        self._tools: dict[str, BaseTool] = {}

    def register(self, tool: BaseTool):
        self._tools[tool.name] = tool

    def get(self, name: str) -> BaseTool | None:
        return self._tools.get(name)

    def list_tools(self) -> list[dict]:
        return [
            {"name": t.name, "description": t.description}
            for t in self._tools.values()
        ]

    def get_function_schemas(self) -> list[dict]:
        return [t.to_function_schema() for t in self._tools.values()]

    def get_enabled_schemas(self, enabled: dict) -> list[dict]:
        return [
            t.to_function_schema()
            for t in self._tools.values()
            if t.enable_key in TOOL_CATEGORIES
            and isinstance(enabled, dict) and enabled.get(t.enable_key) is True
        ]

    async def execute(self, name: str, arguments: Any, *,
                      allowed: bool = True, excluded_tools: tuple[str, ...] = ()) -> dict:
        """Common execution gate for native, emulated, and delegated calls.

        Every call — allowed, denied or failed — leaves one audit log line."""
        import audit_log
        started = time.monotonic()
        audit = {"risk": None, "approval": "not_required"}
        result = await self._execute(name, arguments, allowed=allowed,
                                     excluded_tools=excluded_tools, audit=audit)
        audit_log.record(
            tool=str(name), arguments=arguments, risk=audit["risk"], approval=audit["approval"],
            result=result, duration_ms=int((time.monotonic() - started) * 1000),
            conversation=current_conversation.get(),
        )
        return result

    async def _execute(self, name: str, arguments: Any, *, allowed: bool,
                       excluded_tools: tuple[str, ...], audit: dict) -> dict:
        from config import get_config

        def deny(code, reason):
            return {"status": "blocked", "code": code,
                    "error": f"Tool execution denied: {reason}"}

        tool = self.get(name) if isinstance(name, str) else None
        if tool is None:
            return deny("unknown_tool", "unknown tool")
        if tool.enable_key not in TOOL_CATEGORIES:
            return deny("unknown_category", f"unknown category for {name}")
        try:
            config = get_config()
            enabled = config.get("tools_enabled", {})
            if not allowed or config.get("tool_mode") == "off" or name in excluded_tools:
                return deny("tool_not_allowed", f"{name} is not allowed in this context")
            if not isinstance(enabled, dict) or enabled.get(tool.enable_key) is not True:
                return deny("category_disabled", f"category {tool.enable_key} is not enabled")
        except Exception:
            return deny("policy_unavailable", "tool permissions could not be loaded")
        try:
            if not isinstance(arguments, dict):
                raise ValueError("arguments: expected object")
            tool.validate_arguments(arguments)
        except (ValueError, TypeError, RecursionError) as e:
            return deny("invalid_arguments", str(e))

        # Human-in-the-loop gate. The model's own claim of user intent is never
        # sufficient authorization for sensitive or destructive actions.
        try:
            risk = tool.risk(arguments)
        except Exception:
            risk = "destructive"
        if risk not in RISK_LEVELS:
            risk = "destructive"
        audit["risk"] = risk
        policy = config.get("approval_policy", DEFAULT_APPROVAL_POLICY)
        needs = APPROVAL_POLICIES.get(policy, APPROVAL_POLICIES[DEFAULT_APPROVAL_POLICY])
        if risk in needs:
            approver = current_approver.get()
            if approver is None:
                audit["approval"] = "unavailable"
                return deny("approval_unavailable",
                            f"{name} ({risk}) needs user approval but no interactive user is attached")
            try:
                approved = await approver(name, arguments, risk) is True
            except Exception:
                logger.exception("Approval request failed")
                approved = False
            logger.info("approval decision tool=%s risk=%s approved=%s", name, risk, approved)
            audit["approval"] = "approved" if approved else "denied"
            if not approved:
                return deny("approval_denied", f"the user did not approve {name} ({risk})")
        try:
            return await tool.execute(**arguments)
        except Exception as e:
            return {"status": "error", "error": str(e)}


# Global registry
registry = ToolRegistry()


def register_all_tools():
    from tools.shell_tool import ShellTool
    from tools.file_tool import FileTool
    from tools.web_tool import WebTool
    from tools.code_tool import CodeTool
    from tools.search_tool import SearchTool
    from tools.image_tool import ImageTool
    from tools.plan_tool import PlanTool
    from tools.delegate_tool import DelegateTool

    for ToolClass in [ShellTool, FileTool, WebTool, CodeTool, SearchTool,
                      ImageTool, PlanTool, DelegateTool]:
        tool = ToolClass()
        if tool.name not in registry._tools:
            registry.register(tool)
