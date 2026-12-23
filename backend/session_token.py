"""Per-installation session token for the local API.

The loopback/Host/Origin checks in ``main.LocalAccessMiddleware`` stop remote
machines and malicious web pages, but every *local* process can still connect
to 127.0.0.1 — including processes of other OS users on a shared machine. The
API can run shell commands, so it additionally requires a secret that only the
owner can read:

* stored in ``data/.session_token`` with mode 0600 (re-created if the file is
  owned by someone else or readable by group/others),
* never served by the API itself — the UI receives it through the URL fragment
  printed by ``start.sh`` (``/#token=…``; fragments are not sent to the server
  and so never reach access logs) and keeps it in ``localStorage``,
* ``OCTOPUS_SESSION_TOKEN`` overrides it (headless clients, tests).
"""
from __future__ import annotations

import hmac
import os
import re
import secrets
from pathlib import Path

HEADER = "x-octopus-token"
WS_PROTOCOL = "octopus.v1"
WS_TOKEN_PREFIX = "octopus.token."

_VALID = re.compile(r"[A-Za-z0-9_-]{32,128}")


def _owned_privately(path: Path) -> bool:
    st = path.stat()
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return False
    return os.name == "nt" or not (st.st_mode & 0o077)


def load_session_token(path: Path) -> str:
    env = os.environ.get("OCTOPUS_SESSION_TOKEN", "").strip()
    if env:
        if not _VALID.fullmatch(env):
            raise RuntimeError("OCTOPUS_SESSION_TOKEN must be 32-128 chars of [A-Za-z0-9_-]")
        return env

    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(3):
        try:
            if _owned_privately(path):
                token = path.read_text(encoding="utf-8").strip()
                if _VALID.fullmatch(token):
                    return token
            path.unlink()  # wrong owner, loose permissions or garbage: replace it
        except FileNotFoundError:
            pass
        token = secrets.token_urlsafe(32)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue  # another worker (uvicorn --reload) created it first: re-read
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token + "\n")
        return token
    raise RuntimeError(f"Could not create a private session token at {path}")


def presented_token(headers, scope_type: str) -> str | None:
    """The token a client sent: header for HTTP/WS clients, or — because browsers
    cannot set headers on WebSockets — a ``octopus.token.<t>`` subprotocol."""
    token = headers.get(HEADER)
    if token:
        return token.strip()
    auth = headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    if scope_type == "websocket":
        for proto in headers.get("sec-websocket-protocol", "").split(","):
            proto = proto.strip()
            if proto.startswith(WS_TOKEN_PREFIX):
                return proto[len(WS_TOKEN_PREFIX):]
    return None


def token_matches(candidate: str | None, expected: str) -> bool:
    return bool(candidate) and hmac.compare_digest(candidate.encode(), expected.encode())
