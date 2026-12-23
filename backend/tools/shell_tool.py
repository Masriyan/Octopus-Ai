"""
Octopus AI — Shell Tentacle 🐚
Execute shell commands with safety checks.
"""
import os
import re
try:
    import resource  # POSIX only
except ImportError:  # pragma: no cover - Windows
    resource = None
from tools import BaseTool
from tools._proc import (isolation_status, run_limited, safe_env, sandbox_argv,
                         systemd_scope_available, unshare_available, with_group_limits)

MAX_TIMEOUT = 300  # seconds; the model may not request more wall time than this
_unshare_available = unshare_available  # backward-compatible alias


# Best-effort denylist for catastrophic commands. This is a guardrail, not a
# security boundary — the shell tentacle can be disabled entirely in Settings.
_DESTRUCTIVE = [
    (r"\brm\b.*\s-\S*[rf]\S*\s+(/|/\*|~)(\s|$)", "recursive force delete of root/home"),
    (r"--no-preserve-root", "rm --no-preserve-root"),
    (r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:", "fork bomb"),
    (r"\bmkfs(\.\w+)?\b", "mkfs (format filesystem)"),
    (r"\bdd\b[^\n]*\bof=/dev/(sd|nvme|vd|hd)", "dd to raw disk"),
    (r">\s*/dev/(sd|nvme|vd|hd)", "overwrite raw disk"),
    (r"\b(shutdown|reboot|halt|poweroff)\b", "power control"),
]


def _match_destructive(command: str):
    for pattern, name in _DESTRUCTIVE:
        if re.search(pattern, command):
            return name
    return None


def set_resource_limits_shell(address_space: bool = True):
    """Set limits on shell subprocesses to prevent resource exhaustion."""
    if resource is None:
        return
    try:
        # Limit memory to ~512MB for shell commands (they usually need more than raw code)
        mb = 1024 * 1024
        if address_space:  # fallback when no cgroup MemoryMax is available
            resource.setrlimit(resource.RLIMIT_AS, (512 * mb, 512 * mb))
        # Limit CPU time to 60 seconds
        resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
        # Prevent creating core dumps
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ValueError, OSError):
        pass

class ShellTool(BaseTool):
    name = "shell_execute"
    description = (
        "Execute a shell command inside the workspace. Runs with a minimal environment "
        "(no server secrets), network isolation where the host supports it, 512MB RAM / "
        "60s CPU caps, and a wall-clock timeout (max 300s). Requires user approval."
    )
    parameters = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "The shell command to execute"
            },
            "cwd": {
                "type": "string",
                "description": "Working directory inside the workspace (optional, defaults to the workspace root)"
            },
            "timeout": {
                "type": "integer",
                "description": "Timeout in seconds (default: 30, max: 300)"
            }
        },
        "required": ["command"]
    }

    def risk(self, arguments: dict) -> str:
        # Arbitrary commands can do anything the user can: always ask.
        return "sensitive"

    async def execute(self, command: str, cwd: str = None, timeout: int = 30, **kwargs) -> dict:
        from config import get_workspace_dir
        from pathlib import Path

        WORKSPACE_DIR = get_workspace_dir()
        timeout = min(max(int(timeout), 1), MAX_TIMEOUT)

        # Resolve & jail the working directory to the workspace
        if cwd:
            requested_cwd = Path(cwd).expanduser()
            if not requested_cwd.is_absolute():
                requested_cwd = (WORKSPACE_DIR / cwd).resolve()
            else:
                requested_cwd = requested_cwd.resolve()
            if not requested_cwd.is_relative_to(WORKSPACE_DIR):
                return {"status": "error", "error": "CWD must be inside the restricted workspace"}
            cwd_path = str(requested_cwd)
        else:
            cwd_path = str(WORKSPACE_DIR)

        # Refuse catastrophic commands (targeted denylist; approval is the real gate).
        hit = _match_destructive(command)
        if hit:
            return {"status": "blocked", "error": f"Refused: command matches a destructive pattern ({hit})."}

        try:
            # argv form: the sandbox wraps the WHOLE command line (pipes, `;`,
            # `&&`, subshells), not just its first token. Only the workspace is
            # writable; extra read-only paths come from config.json only.
            from config import get_config
            extra_ro = [p for p in (get_config().get("sandbox_readonly_paths") or [])
                        if isinstance(p, str) and os.path.isabs(p) and os.path.exists(p)]
            argv, env = with_group_limits(
                sandbox_argv(["/bin/sh", "-c", command], cwd=cwd_path,
                             writable=[str(WORKSPACE_DIR)], readonly=extra_ro),
                safe_env(WORKSPACE_DIR), tasks_max=128, memory_mb=1024)
            result = await run_limited(
                argv, cwd=cwd_path, env=env, timeout=timeout,
                preexec=lambda: set_resource_limits_shell(not systemd_scope_available()),
            )
        except Exception as e:
            return {"status": "error", "error": str(e), "stdout": "", "stderr": "", "exit_code": -1}
        result["command"] = command
        result["isolation"] = isolation_status()
        return result
