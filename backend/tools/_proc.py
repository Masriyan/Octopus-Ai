"""
Octopus AI — shared subprocess runner for the Shell and Code tentacles.

Guarantees, on every platform:
  * argv execution (no string concatenation into a shell prefix), so the
    sandbox wraps the *whole* command, not its first token;
  * on Linux with bubblewrap: a filesystem sandbox — an empty root with only
    the OS (/usr, /etc) read-only, the workspace read-write, a private /tmp and
    private PID/network/IPC namespaces, so $HOME (SSH keys, .env, browser
    profiles) is invisible. Without bubblewrap it falls back to network-only
    isolation via ``unshare`` (reported by ``isolation_status()``);
  * a minimal environment (no API keys or other secrets from the server env);
  * a dedicated process group that is killed as a unit on timeout *and* on
    task cancellation, then reaped (no orphans, no zombies);
  * bounded output capture (excess bytes are drained and discarded, never
    buffered in the server's memory).
"""
import asyncio
import functools
import os
import shutil
import signal
import subprocess
import sys

DEFAULT_STDOUT_CAP = 10_000
DEFAULT_STDERR_CAP = 5_000
_READ_CHUNK = 64 * 1024

# Environment variables safe to pass through to tool subprocesses.
_ENV_ALLOWLIST = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ")


@functools.lru_cache(maxsize=1)
def unshare_available() -> bool:
    """True only if unprivileged ``unshare -r -n`` actually works on this host.

    Many systems disable unprivileged user namespaces (and macOS/Windows have no
    ``unshare`` at all); blindly prefixing commands there would make every call
    fail, so this is probed once."""
    if not sys.platform.startswith("linux") or not shutil.which("unshare"):
        return False
    try:
        r = subprocess.run(
            ["unshare", "-r", "-n", "true"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
        )
        return r.returncode == 0
    except Exception:
        return False


@functools.lru_cache(maxsize=1)
def bwrap_available() -> bool:
    """True only if unprivileged bubblewrap with the namespaces we use works."""
    if not sys.platform.startswith("linux") or not shutil.which("bwrap"):
        return False
    try:
        r = subprocess.run(
            ["bwrap", "--ro-bind", "/", "/", "--unshare-net", "--unshare-pid",
             "--die-with-parent", "--proc", "/proc", "true"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
        )
        return r.returncode == 0
    except Exception:
        return False


@functools.lru_cache(maxsize=1)
def systemd_scope_available() -> bool:
    """True if ``systemd-run --user --scope`` can give us a private cgroup.

    That is the only unprivileged way to cap the *number of processes* of one
    command tree (fork bombs) and its *total* memory: RLIMIT_NPROC counts every
    process of the OS user, so inside a user namespace it either does nothing or
    blocks the sandbox from starting."""
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not sys.platform.startswith("linux") or not runtime or not shutil.which("systemd-run"):
        return False
    try:
        r = subprocess.run(
            _scope_prefix(8, 64) + ["true"],
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "XDG_RUNTIME_DIR": runtime},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
        )
        return r.returncode == 0
    except Exception:
        return False


def _scope_prefix(tasks_max: int, memory_mb: int) -> list[str]:
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect",
            "-p", f"TasksMax={tasks_max}", "-p", f"MemoryMax={memory_mb}M",
            "-p", "MemorySwapMax=0"]


def with_group_limits(argv: list[str], env: dict, *, tasks_max: int, memory_mb: int):
    """Put the command tree in its own cgroup (process + total memory caps).

    systemd-run needs XDG_RUNTIME_DIR to find the user bus; it is removed again
    (``env -u``) before the sandboxed command starts, and inside bubblewrap /run
    is an empty tmpfs, so the command cannot reach the bus to escape."""
    if not systemd_scope_available():
        return list(argv), env
    env = dict(env, XDG_RUNTIME_DIR=os.environ["XDG_RUNTIME_DIR"])
    return _scope_prefix(tasks_max, memory_mb) + ["env", "-u", "XDG_RUNTIME_DIR", *argv], env


def sandbox_kind() -> str:
    if bwrap_available():
        return "bubblewrap"
    return "unshare" if unshare_available() else "none"


def isolation_status() -> dict:
    """Explicit platform capability report (surfaced in tool results/health)."""
    kind = sandbox_kind()
    return {
        "platform": sys.platform,
        "sandbox": kind,
        "filesystem_isolation": kind == "bubblewrap",
        "network_isolation": kind != "none",
        "resource_limits": os.name == "posix",
        "process_limit": "cgroup" if systemd_scope_available() else (
            "rlimit" if os.name == "posix" and kind != "bubblewrap" else "none"),
        "process_groups": os.name == "posix",
    }


def safe_env(home: str) -> dict:
    env = {k: os.environ[k] for k in _ENV_ALLOWLIST if k in os.environ}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env["HOME"] = str(home)
    env["TERM"] = "dumb"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def isolated_argv(argv: list[str]) -> list[str]:
    return ["unshare", "-r", "-n", *argv] if unshare_available() else list(argv)


# Top-level OS directories exposed read-only inside the sandbox. Symlinked ones
# (Fedora/Arch: /bin -> usr/bin) are recreated as symlinks.
_SYSTEM_DIRS = ("/usr", "/etc", "/opt", "/bin", "/sbin", "/lib", "/lib32", "/lib64")


def _under(path: str, roots) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def _symlink_hops(path: str, hops: list, depth: int = 0) -> str:
    """Resolve ``path`` component by component, recording every symlink as
    (target, link) so the chain can be rebuilt inside the sandbox. Returns the
    real path."""
    if depth > 40:
        return os.path.realpath(path)
    current = "/"
    for part in os.path.abspath(path).split("/")[1:]:
        candidate = os.path.join(current, part)
        if os.path.islink(candidate):
            target = os.readlink(candidate)
            hops.append((target, candidate))
            resolved = target if os.path.isabs(target) else os.path.join(current, target)
            current = _symlink_hops(os.path.normpath(resolved), hops, depth + 1)
        else:
            current = candidate
    return current


def sandbox_argv(argv: list[str], *, cwd: str, writable=(), readonly=()) -> list[str]:
    """Wrap ``argv`` in the strongest sandbox this host supports.

    ``writable``/``readonly`` are extra host paths to expose at the same
    location; the interpreter of ``argv[0]`` is exposed automatically, including
    every symlink hop leading to it (venv -> ~/.local/bin -> uv install)."""
    if not bwrap_available():
        return isolated_argv(argv)

    args = ["bwrap", "--die-with-parent", "--unshare-pid", "--unshare-net",
            "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try",
            "--hostname", "octopus-sandbox"]
    bound: list[str] = []
    for d in _SYSTEM_DIRS:
        if os.path.islink(d):
            args += ["--symlink", os.readlink(d), d]
        elif os.path.isdir(d):
            args += ["--ro-bind", d, d]
            bound.append(d)
    # Fresh, empty mounts; NOT host data, so host paths below them (e.g. a
    # workspace in /tmp) still get bound explicitly.
    args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/run"]

    hops: list = []
    ro_paths = []
    exe = argv[0] if os.path.isabs(argv[0]) else (shutil.which(argv[0]) or argv[0])
    if os.path.isabs(exe):
        # "…/backend/../venv/bin/python" would need backend/ inside the sandbox.
        exe = os.path.normpath(exe)
        argv = [exe, *argv[1:]]
    if os.path.isabs(exe) and not _under(os.path.realpath(exe), bound):
        real = _symlink_hops(exe, hops)
        ro_paths.append(os.path.dirname(os.path.dirname(real)))   # e.g. <python>/bin/.. = prefix
        if exe.startswith(sys.prefix) or os.path.realpath(sys.executable) == real:
            ro_paths += [os.path.realpath(sys.prefix), os.path.realpath(sys.base_prefix)]
    ro_paths += [os.path.realpath(p) for p in readonly]

    for path in dict.fromkeys(ro_paths):
        if os.path.exists(path) and not _under(path, bound):
            args += ["--ro-bind", path, path]
            bound.append(path)
    for path in dict.fromkeys(os.path.realpath(p) for p in writable):
        args += ["--bind", path, path]
        bound.append(path)
    for target, link in dict.fromkeys(hops):
        if not _under(link, bound):
            args += ["--symlink", target, link]
    args += ["--chdir", os.path.realpath(cwd), "--", *argv]
    return args


async def _drain(stream: asyncio.StreamReader, cap: int, sink: bytearray) -> int:
    """Read the stream to EOF, keeping at most ``cap`` bytes. Returns total size."""
    total = 0
    while True:
        chunk = await stream.read(_READ_CHUNK)
        if not chunk:
            return total
        total += len(chunk)
        room = cap - len(sink)
        if room > 0:
            sink.extend(chunk[:room])


def _kill_group(process) -> None:
    if process.returncode is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except (ProcessLookupError, PermissionError):
        try:
            process.kill()
        except ProcessLookupError:
            pass


async def run_limited(argv: list[str], *, cwd: str, env: dict, timeout: float,
                      preexec=None, stdout_cap: int = DEFAULT_STDOUT_CAP,
                      stderr_cap: int = DEFAULT_STDERR_CAP) -> dict:
    """Run ``argv`` with bounded time/output; always kill + reap the group."""
    kwargs = {}
    if os.name == "posix":
        kwargs["start_new_session"] = True
        if preexec is not None:
            kwargs["preexec_fn"] = preexec
    process = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL, cwd=cwd, env=env, **kwargs,
    )
    out, err = bytearray(), bytearray()
    readers = asyncio.gather(_drain(process.stdout, stdout_cap, out),
                             _drain(process.stderr, stderr_cap, err))
    timed_out = False
    try:
        try:
            out_total, err_total = await asyncio.wait_for(readers, timeout=timeout)
            await process.wait()
        except asyncio.TimeoutError:
            timed_out = True
            out_total, err_total = len(out), len(err)
    finally:
        # Runs on success, timeout, and CancelledError (Stop button).
        _kill_group(process)
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except (asyncio.TimeoutError, ProcessLookupError):
            pass
        if not readers.done():
            readers.cancel()
            try:
                await readers
            except (asyncio.CancelledError, Exception):
                pass

    result = {
        "stdout": out.decode("utf-8", errors="replace"),
        "stderr": err.decode("utf-8", errors="replace"),
        "exit_code": process.returncode if not timed_out else -1,
        "truncated": out_total > stdout_cap or err_total > stderr_cap,
    }
    if timed_out:
        result["status"] = "timeout"
        result["error"] = f"Timed out after {timeout:g}s (process group killed)"
    else:
        result["status"] = "success" if process.returncode == 0 else "error"
    return result
