"""
Octopus AI — Code Tentacle 💻
Execute Python code in a throwaway directory with strict resource limits.

Isolation actually provided (see tools/_proc.py): minimal environment (no
server secrets), own process group killed on timeout/cancel, rlimits on
POSIX, and network isolation via `unshare -r -n` only where the host supports
unprivileged user namespaces. There is NO filesystem isolation: code can read
whatever the OS user can, which is why execution requires user approval.
"""
import os
import shutil
import sys
import tempfile

try:
    import resource  # POSIX only
except ImportError:  # pragma: no cover - Windows
    resource = None

from tools import BaseTool
from tools._proc import (isolation_status, run_limited, safe_env, sandbox_argv,
                         sandbox_kind, systemd_scope_available, with_group_limits)

# 256MB proved too small for some CPython builds (e.g. uv standalone 3.13/3.14
# abort with MemoryError during interpreter start-up), making the tool fail
# for every input. 512MB starts reliably while still bounding runaway code.
MEMORY_LIMIT_MB = 512


def set_resource_limits(nproc: bool = True, address_space: bool = True):
    """Set strict limits on the subprocess to prevent fork bombs and memory leaks.

    RLIMIT_NPROC counts *all* processes of the OS user; under bubblewrap it would
    stop the sandbox itself from starting, so there the cgroup TasksMax set by
    ``with_group_limits`` does that job instead."""
    if resource is None:
        return
    try:
        mb = 1024 * 1024
        if address_space:
            # Fallback only: RLIMIT_AS caps *virtual* memory, which breaks
            # threaded libraries (OpenBLAS/numpy). The cgroup MemoryMax used when
            # available caps real memory of the whole process tree instead.
            resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT_MB * mb, MEMORY_LIMIT_MB * mb))
        resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if nproc:
            # Per-user process cap (prevents fork bombs from the snippet)
            resource.setrlimit(resource.RLIMIT_NPROC, (10, 10))
    except (ValueError, OSError):
        # Some OSes (like certain macOS versions) might not support all limits
        pass


class CodeTool(BaseTool):
    name = "code_execute"
    description = (
        "Execute Python code and return the output. Runs in a throwaway directory with a "
        "minimal environment, CPU/memory limits and a timeout (max 30s). Requires user approval."
    )
    parameters = {
        "type": "object",
        "properties": {
            "code": {
                "type": "string",
                "description": "Python code to execute"
            },
            "timeout": {
                "type": "integer",
                "description": "Timeout in seconds (default: 10, max: 30)"
            }
        },
        "required": ["code"]
    }

    def risk(self, arguments: dict) -> str:
        return "sensitive"

    async def execute(self, code: str, timeout: int = 10, **kwargs) -> dict:
        timeout = min(max(int(timeout), 1), 30)
        workspace_dir = tempfile.mkdtemp(prefix="octopus_code_")
        try:
            script = os.path.join(workspace_dir, "snippet.py")
            with open(script, "w", encoding="utf-8") as f:
                f.write(code)
            argv, env = with_group_limits(
                sandbox_argv([sys.executable, "-I", script], cwd=workspace_dir,
                             writable=[workspace_dir]),
                safe_env(workspace_dir), tasks_max=32, memory_mb=MEMORY_LIMIT_MB)
            nproc = sandbox_kind() != "bubblewrap"
            cgroup = systemd_scope_available()
            result = await run_limited(
                argv, cwd=workspace_dir, env=env, timeout=timeout,
                preexec=lambda: set_resource_limits(nproc, address_space=not cgroup),
            )
            code_rc = result.get("exit_code")
            if isinstance(code_rc, int) and code_rc < 0 and result["status"] != "timeout":
                result["stderr"] += (f"\nProcess terminated by signal {-code_rc} "
                                     "(resource limit exceeded or killed)")
            result["isolation"] = isolation_status()
            return result
        except Exception as e:
            return {"status": "error", "error": str(e), "stdout": "", "stderr": ""}
        finally:
            # rmtree, not rmdir: snippets routinely create files in their cwd.
            shutil.rmtree(workspace_dir, ignore_errors=True)
