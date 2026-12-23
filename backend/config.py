"""
Octopus AI — Configuration Manager
Handles API keys, model preferences, and tool permissions.
"""
import copy
import json
import logging
import os
import tempfile
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("octopus.config")

BASE_DIR = Path(__file__).parent.parent
DATA_DIR = BASE_DIR / "data"
MEMORY_DIR = DATA_DIR / "memory"
CONFIG_FILE = DATA_DIR / "config.json"
DOTENV_FILE = BASE_DIR / ".env"

# Ensure directories exist
DATA_DIR.mkdir(exist_ok=True)
MEMORY_DIR.mkdir(exist_ok=True)

DEFAULT_CONFIG = {
    "llm_provider": "openai",
    "model": "gpt-4o-mini",
    "api_keys": {
        "openai": os.getenv("OPENAI_API_KEY", ""),
        "anthropic": os.getenv("ANTHROPIC_API_KEY", ""),
        "gemini": os.getenv("GEMINI_API_KEY", ""),
        # LapakVIP Router (OpenAI-compatible aggregator), keys look like "lv-..."
        "lapakvip": os.getenv("LAPAKVIP_API_KEY", ""),
    },
    "ollama_base_url": os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
    # OpenAI-compatible local server (LM Studio / llama.cpp / vLLM / ...)
    "local_openai_base_url": os.getenv("LOCAL_OPENAI_BASE_URL", "http://localhost:1234/v1"),
    "local_openai_api_key": os.getenv("LOCAL_OPENAI_API_KEY", ""),
    "local_openai_model": os.getenv("LOCAL_OPENAI_MODEL", ""),
    # LapakVIP Router (OpenAI-compatible aggregator). Override only if you use
    # a proxy or a different router deployment.
    "lapakvip_base_url": os.getenv(
        "LAPAKVIP_BASE_URL", "https://router.lapakvip.com/api/v1"
    ),
    # How tools are driven: auto = native when supported else emulated;
    # native = require provider function-calling; emulated = always prompt-based;
    # off = no tools.
    "tool_mode": "auto",
    "tools_enabled": {
        "mcp": True,                    # tools from servers in "mcp_servers" (if any)
        "shell": True,
        "file": True,
        "web": True,
        "code": True,
        "search": True,
        "image": True,
        "plan": True,
        "delegate": True,
    },
    # Human approval for tool actions, enforced in ToolRegistry.execute:
    #   "sensitive"   (default) ask before shell, code, file delete, ...
    #   "destructive" ask only before destructive actions (file delete)
    #   "off"         never ask (legacy behaviour; not recommended)
    "approval_policy": "sensitive",
    "approval_timeout_seconds": 300,
    # Backend-enforced execution budgets (clamped server-side).
    "max_agent_iterations": 10,
    "delegate_max_steps": 5,
    "delegate_timeout_seconds": 300,
    "audit_log": True,                  # data/logs/audit.jsonl (no tool output, secrets redacted)
    "provider_max_retries": 2,          # transient provider errors (429/5xx/network)
    "max_tool_calls_per_turn": 40,
    "max_turn_seconds": 900,
    # Extra host paths the Shell sandbox may READ (absolute). config.json only.
    "sandbox_readonly_paths": [],
    # External MCP tool servers (see docs/configuration.md). config.json only.
    "mcp_servers": {},
    "max_context_messages": 50,
    "temperature": 0.7,
    "theme": "dark-ocean",
    "system_prompt": "",
}


def load_config() -> dict:
    """Load config from disk, merging with defaults.

    A corrupt or unreadable config file fails CLOSED: every tool category is
    disabled (instead of silently reverting to the all-enabled defaults) and
    ``config_error`` explains why, until the file is fixed or re-saved."""
    merged = copy.deepcopy(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r") as f:
                saved = json.load(f)
            if not isinstance(saved, dict):
                raise ValueError("config root must be an object")
            merged = {**merged, **saved}
            # Merge nested dicts (except api_keys which we pull from env)
            for key in ["tools_enabled"]:
                nested = saved.get(key, {})
                merged[key] = {**DEFAULT_CONFIG[key], **(nested if isinstance(nested, dict) else {})}
        except (ValueError, OSError) as e:
            logger.error("Config file %s is unreadable (%s); all tools disabled until fixed",
                         CONFIG_FILE, e)
            merged["tools_enabled"] = {k: False for k in DEFAULT_CONFIG["tools_enabled"]}
            merged["config_error"] = f"config.json unreadable: {e}. Tools disabled until re-saved."


    # Always pull API keys fresh from environment
    merged["api_keys"] = {
        "openai": os.getenv("OPENAI_API_KEY", ""),
        "anthropic": os.getenv("ANTHROPIC_API_KEY", ""),
        "gemini": os.getenv("GEMINI_API_KEY", ""),
        "lapakvip": os.getenv("LAPAKVIP_API_KEY", ""),
    }
    return merged


def save_config(config: dict):
    """Persist config to disk, but avoid saving sensitive credentials."""
    config_to_save = copy.deepcopy(config)
    config_to_save.pop("config_error", None)

    # Pop API keys to save them to .env instead
    api_keys = config_to_save.pop("api_keys", {})
    if api_keys:
        import dotenv
        if not DOTENV_FILE.exists():
            DOTENV_FILE.touch()
        for provider, key in api_keys.items():
            if key:
                env_key = f"{provider.upper()}_API_KEY"
                dotenv.set_key(str(DOTENV_FILE), env_key, key)
                os.environ[env_key] = key

    # Atomic replace: a crash mid-write must never leave truncated JSON.
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".json", dir=CONFIG_FILE.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(config_to_save, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CONFIG_FILE)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def get_data_dir() -> str:
    """Return the path to the data directory."""
    return str(DATA_DIR)


def get_workspace_dir() -> Path:
    """Return the sandboxed workspace root that File/Shell tools are jailed to.

    Configurable via the OCTOPUS_WORKSPACE_DIR env var (handy for tests or to
    point the agent at a project folder); defaults to ``data/workspace``.
    """
    override = os.getenv("OCTOPUS_WORKSPACE_DIR")
    base = Path(override).expanduser() if override else (DATA_DIR / "workspace")
    base.mkdir(parents=True, exist_ok=True)
    return base.resolve()


def get_config() -> dict:
    return load_config()


# Keys the REST API may change. API keys go through /api/config/apikey only.
_ENUMS = {
    "tool_mode": {"auto", "native", "emulated", "off"},
    "approval_policy": {"sensitive", "destructive", "off"},
    "llm_provider": {"openai", "anthropic", "gemini", "ollama", "local", "lapakvip"},
}


# Settings that widen what the agent can reach. They are edited in
# data/config.json by the owner only, never through the HTTP API, so a
# compromised page or local client cannot loosen the sandbox or add programs.
FILE_ONLY_KEYS = {"sandbox_readonly_paths", "mcp_servers"}


def validate_updates(updates) -> None:
    """Reject unknown keys and wrongly-typed values (raises ValueError)."""
    if not isinstance(updates, dict):
        raise ValueError("updates must be an object")
    for key, value in updates.items():
        if key == "api_keys" or key in FILE_ONLY_KEYS or key not in DEFAULT_CONFIG:
            raise ValueError(f"unknown or read-only setting: {key}")
        default = DEFAULT_CONFIG[key]
        if key in _ENUMS:
            if value not in _ENUMS[key]:
                raise ValueError(f"invalid value for {key}")
        elif isinstance(default, bool):
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be a boolean")
        elif isinstance(default, (int, float)):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{key} must be a number")
        elif isinstance(default, str):
            if not isinstance(value, str):
                raise ValueError(f"{key} must be a string")
        elif isinstance(default, dict):
            if not isinstance(value, dict) or any(
                    k not in default or not isinstance(v, bool) for k, v in value.items()):
                raise ValueError(f"{key} must map known keys to booleans")


def update_config(updates: dict) -> dict:
    validate_updates(updates)
    config = load_config()
    for key, value in updates.items():
        if isinstance(value, dict) and isinstance(config.get(key), dict):
            config[key].update(value)
        else:
            config[key] = value
    save_config(config)
    return config
