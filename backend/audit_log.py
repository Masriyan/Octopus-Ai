"""Append-only JSONL audit trail of every tool decision and execution.

One line per call that reaches ``ToolRegistry.execute`` (native, emulated and
sub-agent calls alike): when, which conversation, which tool, its risk class,
the approval decision, the outcome and how long it took.

Never written: tool *output* (file contents, command output, page text) and
credentials. Arguments are kept because "what exactly did the agent run" is the
point of an audit log, but they are truncated and pass through ``redact``.

File: ``data/logs/audit.jsonl`` (mode 0600, rotated to ``.1`` at 5 MB), or
``OCTOPUS_AUDIT_LOG``. Disable with ``"audit_log": false`` in config.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("octopus.audit")

MAX_BYTES = 5 * 1024 * 1024
_lock = threading.Lock()

_SECRET_VALUES = re.compile(
    r"(sk-(?:proj-|ant-)?[A-Za-z0-9_-]{8,}|lv-[A-Za-z0-9_-]{8,}|AIza[0-9A-Za-z_-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})"
)
_SECRET_ASSIGN = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|authorization|bearer)"
    r"((?:\\?\")?\s*[:=]\s*(?:\\?\")?|\s+)([^\s\\\"',;&]+)"
)


_AUTH_SCHEME = re.compile(r"(?i)\b(bearer|basic|token)\s+[A-Za-z0-9._~+/=-]{4,}")


def redact(text: str) -> str:
    text = _SECRET_VALUES.sub("[REDACTED]", text)
    # "Authorization: Bearer <tok>" — the value is the word after the scheme.
    text = _AUTH_SCHEME.sub(lambda m: f"{m.group(1)} [REDACTED]", text)
    return _SECRET_ASSIGN.sub(
        lambda m: m.group(0) if m.group(3) in ("[REDACTED]", "Bearer", "Basic", "bearer", "basic")
        else f"{m.group(1)}{m.group(2)}[REDACTED]", text)


def log_path() -> Path:
    override = os.environ.get("OCTOPUS_AUDIT_LOG")
    if override:
        return Path(override)
    from config import DATA_DIR
    return Path(DATA_DIR) / "logs" / "audit.jsonl"


def _enabled() -> bool:
    try:
        from config import get_config
        return get_config().get("audit_log", True) is not False
    except Exception:
        return True


def record(*, tool: str, arguments, risk: str | None, approval: str, result,
           duration_ms: int, conversation: str | None = None) -> None:
    """Best effort: an audit failure must never break the tool call."""
    if not _enabled():
        return
    try:
        args = json.dumps(arguments, default=str, ensure_ascii=False)
        status = result.get("status") if isinstance(result, dict) else None
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "conversation": conversation,
            "tool": tool,
            "risk": risk,
            "approval": approval,
            "status": status,
            "code": result.get("code") if isinstance(result, dict) else None,
            "duration_ms": duration_ms,
            "arguments": redact(args[:1000] + ("…" if len(args) > 1000 else "")),
        }
        if isinstance(result, dict) and result.get("error"):
            entry["error"] = redact(str(result["error"])[:300])
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        path = log_path()
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if path.stat().st_size > MAX_BYTES:
                    os.replace(path, path.with_name(path.name + ".1"))
            except FileNotFoundError:
                pass
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        logger.exception("Could not write audit log entry")


def tail(limit: int = 100) -> list[dict]:
    """The newest ``limit`` entries, newest last."""
    path = log_path()
    lines: deque[str] = deque(maxlen=max(1, min(limit, 1000)))
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                lines.append(line)
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out
