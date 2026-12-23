"""
Octopus AI — Main Server 🐙
FastAPI application with WebSocket for real-time chat and REST endpoints.
"""
import json
import asyncio
import os
import re
import time
import logging
import uuid
from collections import defaultdict
from urllib.parse import urlsplit
from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, PlainTextResponse
from pathlib import Path
from starlette.datastructures import Headers
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from config import get_config, update_config, save_config, DATA_DIR
from agent import agent
from tools import registry, register_all_tools, current_approver, current_conversation
from llm_providers import (OllamaProvider, LocalOpenAIProvider, LapakVIPProvider,
                           STATIC_MODELS, discover_models, get_provider)
from tools._proc import isolation_status
from session_token import (WS_PROTOCOL, load_session_token, presented_token,
                           token_matches)
from investigation_api import router as investigation_router

logger = logging.getLogger("octopus.server")

# ─── Rate Limiting Middleware ─────────────────────────────────────────────

class RateLimitMiddleware(BaseHTTPMiddleware):
    """Simple in-memory token bucket rate limiter."""
    def __init__(self, app, requests_per_minute: int = 120):
        super().__init__(app)
        self.rpm = requests_per_minute
        self.requests = defaultdict(list)

    async def dispatch(self, request: Request, call_next):
        client_ip = request.client.host if request.client else "unknown"
        now = time.time()
        # Clean old entries
        self.requests[client_ip] = [
            t for t in self.requests[client_ip] if now - t < 60
        ]
        if len(self.requests[client_ip]) >= self.rpm:
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded. Try again later."},
            )
        self.requests[client_ip].append(now)
        return await call_next(request)


app = FastAPI(
    title="Octopus AI",
    description="🐙 Multi-capability AI agent with many tentacles",
    version="3.0.0",
)
app.include_router(investigation_router)

class LoopbackCORSMiddleware(CORSMiddleware):
    """Support legacy PNA preflights on old and new Starlette releases."""

    def preflight_response(self, request_headers):
        from starlette.datastructures import Headers
        private_network = request_headers.get("access-control-request-private-network") == "true"
        # Validate origin/method/headers normally before granting private access.
        headers = Headers({k: v for k, v in request_headers.items()
                           if k != "access-control-request-private-network"})
        response = super().preflight_response(headers)
        if private_network and response.status_code == 200:
            response.headers["Access-Control-Allow-Private-Network"] = "true"
        return response


# Only the optional legacy frontend needs cross-origin access.
app.add_middleware(
    LoopbackCORSMiddleware,
    allow_origins=["http://localhost:5500", "http://127.0.0.1:5500", "http://[::1]:5500"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── Local access control (HTTP *and* WebSocket) ─────────────────────────
# There is no user authentication: the server is only safe if exactly the
# local user's browser, on this machine, can drive it. Three checks:
#   1. client address is loopback      (blocks LAN when bound to 0.0.0.0)
#   2. Host header is a loopback name  (blocks DNS rebinding)
#   3. Origin, when present, is this server itself or the legacy dev UI
#      — for WebSockets and every state-changing HTTP method (blocks
#      cross-site WebSocket hijacking and drive-by form/multipart posts).
# It is a pure ASGI middleware: Starlette's BaseHTTPMiddleware never sees
# websocket scopes, which previously let /ws/chat bypass the restriction.

LOOPBACK_CLIENTS = {"127.0.0.1", "::1", "localhost", "testclient"}
LEGACY_ORIGINS = {"http://localhost:5500", "http://127.0.0.1:5500", "http://[::1]:5500"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# Endpoints usable without the session token: readiness probe only. The UI page
# and static assets are outside /api and hold no secrets.
PUBLIC_API_PATHS = {"/api/health"}
SESSION_TOKEN_FILE = Path(DATA_DIR) / ".session_token"
SESSION_TOKEN = load_session_token(SESSION_TOKEN_FILE)


def _allowed_hostnames() -> set[str]:
    extra = os.getenv("OCTOPUS_ALLOWED_HOSTS", "")
    return {"127.0.0.1", "localhost", "::1"} | {h.strip().lower() for h in extra.split(",") if h.strip()}


def _hostname(host_header: str) -> str | None:
    try:
        return (urlsplit("//" + host_header).hostname or "").lower() or None
    except ValueError:
        return None


class LocalAccessMiddleware:
    def __init__(self, app):
        self.app = app
        self.allowed_hosts = _allowed_hostnames()

    def _reason(self, scope) -> str | None:
        client = scope.get("client")
        if not client or client[0] not in LOOPBACK_CLIENTS:
            return "External network access is blocked for security."
        headers = Headers(scope=scope)
        host = headers.get("host", "")
        if _hostname(host) not in self.allowed_hosts:
            return "Host not allowed (possible DNS rebinding)."
        origin = headers.get("origin")
        if origin is not None and (scope["type"] == "websocket" or scope.get("method") not in SAFE_METHODS):
            if origin not in {f"http://{host}", f"https://{host}"} | LEGACY_ORIGINS:
                return "Cross-origin request blocked."
        return None

    @staticmethod
    def _needs_token(scope) -> bool:
        if scope["type"] == "websocket":
            return True
        path = scope.get("path", "")
        # CORS preflights carry no custom headers; the CORS layer answers them.
        return (path.startswith("/api/") and path not in PUBLIC_API_PATHS
                and scope.get("method") != "OPTIONS")

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        reason = self._reason(scope)
        status = 403
        if reason is None and self._needs_token(scope):
            if not token_matches(presented_token(Headers(scope=scope), scope["type"]), SESSION_TOKEN):
                reason, status = "Missing or invalid session token.", 401
        if reason is None:
            return await self.app(scope, receive, send)
        logger.warning("Blocked %s %s: %s", scope["type"], scope.get("path"), reason)
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008, "reason": reason})
            return
        detail = f"Access forbidden: {reason}"
        if status == 401:
            detail += (" Open the URL printed by start.sh (…/#token=…) or paste the"
                       f" token from {SESSION_TOKEN_FILE}.")
        response = JSONResponse(status_code=status, content={"detail": detail})
        await response(scope, receive, send)


app.add_middleware(LocalAccessMiddleware)

# Rate limiting
app.add_middleware(RateLimitMiddleware, requests_per_minute=120)

# Reuse the agent's MemoryManager so we never open a second Qdrant client on
# the same local storage folder (embedded Qdrant allows only one per path).
memory = agent.memory


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Pre-register tools on startup."""
    register_all_tools()
    logger.info("🐙 Octopus AI started — tools registered")
    # MCP servers start in the background: a slow `npx` download must not
    # delay readiness. Their tools appear in the registry once handshaken.
    from mcp_client import manager as mcp_manager
    mcp_task = asyncio.create_task(mcp_manager.start_all(get_config(), registry))
    # The token itself is never logged (logs are often shared or world-readable).
    logger.info("Session token: %s — open http://127.0.0.1:8000/#token=<token>",
                "OCTOPUS_SESSION_TOKEN" if os.getenv("OCTOPUS_SESSION_TOKEN") else SESSION_TOKEN_FILE)
    yield
    mcp_task.cancel()
    await mcp_manager.close_all()
    try:
        from tools.web_tool import sessions as browser_sessions
        await browser_sessions.close_all()
    except Exception:
        logger.exception("Browser shutdown failed")


app.router.lifespan_context = lifespan

# ─── WebSocket Chat Endpoint ──────────────────────────────────────────────

@app.websocket("/ws/chat/{conv_id}")
async def websocket_chat(websocket: WebSocket, conv_id: str):
    conv = memory.get_conversation(conv_id)
    if not conv:
        await websocket.close(code=1008, reason="Invalid conversation ID")
        return

    # Browsers send the session token as a subprotocol; echo back only the
    # neutral protocol name (never the token).
    offered = websocket.scope.get("subprotocols") or []
    await websocket.accept(subprotocol=WS_PROTOCOL if WS_PROTOCOL in offered else None)

    # The agent runs as a background task so we can keep listening for a
    # "stop" frame *while* a response is streaming (true cancellation).
    current_task: asyncio.Task | None = None
    cancel_event = asyncio.Event()
    pending_approvals: dict[str, asyncio.Future] = {}

    def resolve_pending(approved: bool = False):
        for fut in pending_approvals.values():
            if not fut.done():
                fut.set_result(approved)

    async def approve(tool: str, arguments: dict, risk: str) -> bool:
        """Ask the user in the UI; deny on timeout, stop, or disconnect."""
        request_id = uuid.uuid4().hex
        fut = asyncio.get_running_loop().create_future()
        pending_approvals[request_id] = fut
        try:
            timeout = float(get_config().get("approval_timeout_seconds", 300))
        except (TypeError, ValueError):
            timeout = 300.0
        timeout = min(max(timeout, 10.0), 3600.0)
        try:
            await websocket.send_json({
                "type": "approval_request", "id": request_id, "tool": tool,
                "risk": risk, "arguments": arguments, "timeout": timeout,
            })
            return await asyncio.wait_for(fut, timeout=timeout) is True
        except asyncio.TimeoutError:
            try:
                await websocket.send_json({"type": "approval_expired", "id": request_id})
            except Exception:
                pass
            return False
        finally:
            pending_approvals.pop(request_id, None)

    async def run_agent(text: str, ev: asyncio.Event):
        # Scoped to this task: concurrent conversations never share approvals.
        current_approver.set(approve)
        current_conversation.set(conv_id)
        try:
            # The agent yields its own terminal {"type": "done"} event, so we
            # simply forward events until it finishes or is cancelled.
            async for event in agent.process_message(conv_id, text, cancel_event=ev):
                if ev.is_set():
                    break
                await websocket.send_json(event)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception("Agent run failed")
            try:
                await websocket.send_json({"type": "error", "content": str(e)})
                await websocket.send_json({"type": "done", "content": ""})
            except Exception:
                pass

    try:
        while True:
            data = await websocket.receive_text()
            try:
                message = json.loads(data)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "content": "Malformed message"})
                continue

            if not isinstance(message, dict):
                await websocket.send_json({"type": "error", "content": "Malformed message"})
                continue
            mtype = message.get("type")

            if mtype == "approval_response":
                fut = pending_approvals.get(str(message.get("id", "")))
                if fut is not None and not fut.done():
                    fut.set_result(message.get("approved") is True)
                continue

            if mtype == "stop":
                cancel_event.set()
                resolve_pending(False)
                if current_task and not current_task.done():
                    current_task.cancel()
                await websocket.send_json({"type": "done", "content": "Stopped by user"})
                continue

            user_text = message.get("content", "")
            if not isinstance(user_text, str) or not user_text.strip():
                await websocket.send_json({"type": "error", "content": "Empty message"})
                continue

            if current_task and not current_task.done():
                await websocket.send_json({
                    "type": "error",
                    "content": "Still processing the previous message.",
                })
                continue

            cancel_event = asyncio.Event()
            current_task = asyncio.create_task(run_agent(user_text, cancel_event))

    except WebSocketDisconnect:
        pass
    except Exception as e:
        try:
            await websocket.send_json({"type": "error", "content": str(e)})
        except Exception:
            pass
    finally:
        cancel_event.set()
        resolve_pending(False)
        if current_task and not current_task.done():
            current_task.cancel()


# ─── REST Endpoints ───────────────────────────────────────────────────────

# Conversations
@app.get("/api/conversations")
async def list_conversations():
    return {"conversations": memory.list_conversations()}


@app.post("/api/conversations")
async def create_conversation():
    conv = memory.create_conversation()
    return conv


@app.get("/api/conversations/{conv_id}")
async def get_conversation(conv_id: str):
    conv = memory.get_conversation(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conv


@app.delete("/api/conversations/{conv_id}")
async def delete_conversation(conv_id: str):
    if memory.delete_conversation(conv_id):
        return {"status": "deleted"}
    raise HTTPException(status_code=404, detail="Conversation not found")


@app.patch("/api/conversations/{conv_id}")
async def rename_conversation(conv_id: str, data: dict):
    title = data.get("title", "")
    if not title:
        raise HTTPException(status_code=400, detail="Title is required")
    if memory.rename_conversation(conv_id, title):
        return {"status": "renamed", "title": title}
    raise HTTPException(status_code=404, detail="Conversation not found")


@app.get("/api/conversations/{conv_id}/export")
async def export_conversation(conv_id: str, format: str = "json"):
    result = memory.export_conversation(conv_id, format)
    if result is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    if format == "markdown":
        return PlainTextResponse(
            content=result,
            media_type="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="conversation_{conv_id}.md"'},
        )
    return PlainTextResponse(
        content=result,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="conversation_{conv_id}.json"'},
    )


# Configuration
@app.get("/api/config")
async def get_configuration():
    config = get_config()
    # Mask API keys for security
    safe_config = {**config}
    safe_keys = {}
    for provider, key in config.get("api_keys", {}).items():
        # Reveal only that a key is set (+ last 4 chars when long enough).
        if key:
            safe_keys[provider] = "…" + key[-4:] if len(key) >= 16 else "***"
        else:
            safe_keys[provider] = ""
    safe_config["api_keys"] = safe_keys
    if "local_openai_api_key" in safe_config and safe_config["local_openai_api_key"] not in ("", "not-needed"):
        safe_config["local_openai_api_key"] = "***"
    return safe_config


@app.post("/api/config")
async def update_configuration(updates: dict):
    try:
        update_config(updates)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "updated"}


@app.post("/api/config/apikey")
async def set_api_key(data: dict):
    """Set an API key for a provider."""
    provider = data.get("provider", "")
    key = data.get("key", "")
    if provider not in ("openai", "anthropic", "gemini", "lapakvip"):
        raise HTTPException(status_code=400, detail="Invalid provider")
    config = get_config()
    config["api_keys"][provider] = key
    save_config(config)
    return {"status": "saved", "provider": provider}


# Tools
@app.get("/api/tools")
async def list_tools():
    register_all_tools()
    return {"tools": registry.list_tools()}


# Models
@app.get("/api/models/{provider}")
async def list_models(provider: str):
    if provider == "ollama":
        cfg = get_config()
        ollama = OllamaProvider(cfg.get("ollama_base_url", "http://localhost:11434"))
        models = await ollama.list_models()
        return {"models": models}
    elif provider == "local":
        cfg = get_config()
        local = LocalOpenAIProvider(
            base_url=cfg.get("local_openai_base_url", "http://localhost:1234/v1"),
            api_key=cfg.get("local_openai_api_key", "") or "not-needed",
        )
        models = await local.list_models()
        return {"models": models}
    elif provider == "lapakvip":
        cfg = get_config()
        api_key = cfg.get("api_keys", {}).get("lapakvip", "")
        if not api_key:
            return {"models": [], "error": "LapakVIP API key not configured"}
        try:
            router = LapakVIPProvider(
                api_key=api_key,
                base_url=cfg.get("lapakvip_base_url") or LapakVIPProvider.DEFAULT_BASE_URL,
            )
        except ValueError as e:
            return {"models": [], "error": str(e)}
        return {"models": await router.list_models()}
    elif provider in ("openai", "anthropic", "gemini"):
        # Live discovery when a key is configured; the static list is only a
        # fallback hint and may be outdated.
        cfg = get_config()
        models = []
        if cfg.get("api_keys", {}).get(provider):
            try:
                models = await asyncio.wait_for(
                    discover_models(get_provider(provider, cfg)), timeout=10)
            except Exception as e:
                logger.info("Model discovery for %s failed: %s", provider, e)
        if models:
            return {"models": models, "source": "provider"}
        return {"models": STATIC_MODELS[provider], "source": "static"}
    return {"models": []}


# System Prompt
@app.get("/api/config/system-prompt")
async def get_system_prompt():
    config = get_config()
    return {"system_prompt": config.get("system_prompt", "")}


@app.post("/api/config/system-prompt")
async def set_system_prompt(data: dict):
    prompt = data.get("system_prompt", "")
    config = get_config()
    config["system_prompt"] = prompt
    save_config(config)
    return {"status": "saved"}


# File Upload
@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...)):
    """Upload a file for the agent to process."""
    upload_dir = (DATA_DIR / "uploads").resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)

    safe_name = sanitize_upload_name(file.filename)
    # Random prefix: never overwrite an existing upload, never collide.
    file_path = upload_dir / f"{uuid.uuid4().hex[:8]}_{safe_name}"
    if not file_path.resolve().is_relative_to(upload_dir):
        raise HTTPException(status_code=400, detail="Invalid filename")

    limit = 10 * 1024 * 1024
    size = 0
    try:
        with open(file_path, "xb") as f:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(status_code=413, detail="File too large (max 10MB)")
                f.write(chunk)
    except BaseException:
        file_path.unlink(missing_ok=True)
        raise

    return {
        "status": "uploaded",
        "filename": safe_name,
        "path": str(file_path),
        "size": size,
    }


_UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9._ -]")


def sanitize_upload_name(name: str | None) -> str:
    """Reduce a client-supplied filename to a safe basename.

    Strips any directory part (both separators, so `..\\x` and `/abs/x` are
    neutralised), control and unusual characters, and leading dots."""
    base = re.split(r"[\\/]", name or "")[-1]
    base = _UNSAFE_NAME_CHARS.sub("_", base).strip().lstrip(".")
    return base[:120] or "upload.bin"


# Health
@app.get("/api/health")
async def health_check():
    return {
        "status": "healthy",
        "agent": "Octopus AI 🐙",
        "version": "3.0.0",
        "tools": len(registry._tools),
        "isolation": isolation_status(),
    }


# ─── Memory inspector & audit trail ─────────────────────────────────────

async def _on_memory_worker(fn, *args):
    """Qdrant's embedded client is used from one worker thread (the embedding
    pool), so inspector reads/deletes never race a background upsert."""
    return await asyncio.wrap_future(memory._embed_pool.submit(fn, *args))


def _memory_point_id(point_id: str) -> str:
    try:
        return str(uuid.UUID(point_id))
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="invalid memory id")


@app.get("/api/memory")
async def list_memory(limit: int = 50, offset: str | None = None):
    if offset is not None:
        offset = _memory_point_id(offset)
    return await _on_memory_worker(memory.vector_db.list_memories, limit, offset)


@app.delete("/api/memory/{point_id}")
async def delete_memory_item(point_id: str):
    await _on_memory_worker(memory.vector_db.delete_memory, _memory_point_id(point_id))
    return {"status": "deleted"}


@app.delete("/api/memory")
async def forget_conversation_memory(conv_id: str):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", conv_id):
        raise HTTPException(status_code=400, detail="invalid conversation id")
    await _on_memory_worker(memory.vector_db.delete_conversation, conv_id)
    return {"status": "deleted"}


@app.get("/api/mcp")
async def mcp_status():
    from mcp_client import manager as mcp_manager
    return {"servers": mcp_manager.status,
            "tools": [{"name": t.name, "server": t._server, "risk": t._risk} for t in mcp_manager.tools]}


@app.get("/api/audit")
async def audit_trail(limit: int = 100):
    import audit_log
    return {"entries": await asyncio.to_thread(audit_log.tail, max(1, min(limit, 1000)))}


# ─── Serve Frontend (Production) ─────────────────────────────────────────

frontend_dir = Path(__file__).parent.parent / "frontend"
frontend_dist = frontend_dir / "dist"
frontend_root = frontend_dist if (frontend_dist / "index.html").is_file() else frontend_dir

# Mount only public asset directories, never the repository or data directory.
for asset_dir in ("assets", "css", "js", "vendor"):
    if (frontend_root / asset_dir).is_dir():
        app.mount(f"/{asset_dir}", StaticFiles(directory=frontend_root / asset_dir), name=asset_dir)


@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
async def serve_frontend():
    return FileResponse(frontend_root / "index.html")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000)
