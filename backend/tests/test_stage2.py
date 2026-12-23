"""Stage 2 regression tests: filesystem sandbox, provider retry, audit log,
turn budgets, legacy conversation migration, memory inspector, MCP client."""
import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from tools import _proc

needs_bwrap = pytest.mark.skipif(not _proc.bwrap_available(), reason="bubblewrap sandbox unavailable")
needs_cgroup = pytest.mark.skipif(not _proc.systemd_scope_available(), reason="systemd user scope unavailable")


# ── Filesystem sandbox ────────────────────────────────────────────────────

@pytest.fixture
def outside_secret(tmp_path):
    """A file next to (not inside) the workspace, like ~/.ssh next to a project."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET")
    os.environ["OCTOPUS_WORKSPACE_DIR"] = str(workspace)
    return workspace, secret


@needs_bwrap
@pytest.mark.asyncio
async def test_shell_cannot_read_outside_workspace(outside_secret, monkeypatch):
    workspace, secret = outside_secret
    monkeypatch.setenv("OCTOPUS_WORKSPACE_DIR", str(workspace))
    import importlib
    import tools.shell_tool as shell_tool
    importlib.reload(shell_tool)
    sh = shell_tool.ShellTool()
    r = await sh.execute(f"cat {secret} 2>&1; ls {Path.home()} 2>&1; echo ok > mine.txt; cat mine.txt")
    assert "TOP-SECRET" not in r["stdout"]
    assert "No such file" in r["stdout"]
    assert (workspace / "mine.txt").read_text().strip() == "ok"   # workspace stays writable
    assert r["isolation"]["filesystem_isolation"] is True


@needs_bwrap
@pytest.mark.asyncio
async def test_shell_sees_configured_readonly_path(outside_secret, monkeypatch):
    workspace, secret = outside_secret
    monkeypatch.setenv("OCTOPUS_WORKSPACE_DIR", str(workspace))
    import importlib
    import tools.shell_tool as shell_tool
    importlib.reload(shell_tool)
    import config
    real = config.get_config
    monkeypatch.setattr(config, "get_config", lambda: {**real(), "sandbox_readonly_paths": [str(secret.parent)]})
    r = await shell_tool.ShellTool().execute(f"cat {secret}; touch {secret.parent}/new 2>&1")
    assert "TOP-SECRET" in r["stdout"]
    assert "Read-only" in r["stdout"]
    assert not (secret.parent / "new").exists()


@needs_bwrap
@pytest.mark.asyncio
async def test_code_tool_cannot_see_home_or_repo():
    from tools.code_tool import CodeTool
    repo = Path(__file__).resolve().parents[2]
    r = await CodeTool().execute(
        "import os\n"
        f"print(os.path.exists({str(repo / 'backend')!r}), os.path.exists({str(Path.home() / '.ssh')!r}))\n"
        "import json; print(json.dumps([1]))")
    assert r["status"] == "success", r
    assert r["stdout"].split() == ["False", "False", "[1]"]


@needs_cgroup
@pytest.mark.asyncio
async def test_code_tool_fork_bomb_is_capped():
    from tools.code_tool import CodeTool
    r = await CodeTool().execute(
        "import os, time\nn = 0\nfor _ in range(200):\n"
        "    try:\n        pid = os.fork()\n    except OSError:\n        break\n"
        "    if pid == 0:\n        time.sleep(3); os._exit(0)\n    n += 1\nprint(n)", timeout=15)
    assert int(r["stdout"].strip()) < 40


def test_sandbox_paths_cannot_be_set_through_api():
    import config
    for key in ("sandbox_readonly_paths", "mcp_servers"):
        with pytest.raises(ValueError):
            config.validate_updates({key: ["/"]})


def test_sandbox_argv_rebuilds_interpreter_symlink_chain(tmp_path):
    if not _proc.bwrap_available():
        pytest.skip("bubblewrap unavailable")
    argv = _proc.sandbox_argv([sys.executable, "-c", "pass"], cwd=str(tmp_path), writable=[str(tmp_path)])
    assert argv[0] == "bwrap" and "--unshare-net" in argv and "--unshare-pid" in argv
    assert argv[argv.index("--") + 1] == os.path.normpath(sys.executable)
    # No host home directory is bound wholesale.
    binds = [argv[i + 1] for i, a in enumerate(argv) if a in ("--bind", "--ro-bind")]
    assert str(Path.home()) not in binds


# ── Provider retry / backoff ─────────────────────────────────────────────

from test_stage1_hardening import _plan_call, agent_harness, has_status  # noqa: E402,F401


def _agent_globals(agent):
    """agent.py is loaded from a spec in the harness: patch its real globals."""
    return type(agent).process_message.__globals__


class _HTTPError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status_code = status


def test_retry_classification(agent_harness):
    # Never `import agent` in tests: it builds the global agent on the REAL data dir.
    class _M:
        pass
    agent_mod = _M()
    agent_mod.is_retryable = _agent_globals(agent_harness[0])["is_retryable"]
    assert agent_mod.is_retryable(_HTTPError(429))
    assert agent_mod.is_retryable(_HTTPError(503))
    assert not agent_mod.is_retryable(_HTTPError(401))
    assert not agent_mod.is_retryable(_HTTPError(400))
    assert agent_mod.is_retryable(ConnectionResetError())
    assert agent_mod.is_retryable(RuntimeError("Ollama error 503: loading model"))
    assert not agent_mod.is_retryable(RuntimeError("Ollama error 404: model not found"))
    assert not agent_mod.is_retryable(ValueError("bad"))


@pytest.mark.asyncio
async def test_transient_error_before_output_is_retried(agent_harness, monkeypatch):
    agent, providers, cfg = agent_harness
    monkeypatch.setattr("provider_retry.retry_delay", lambda e, a: 0.01)

    class P:
        supports_native_tools = True
        calls = 0

        async def chat_stream(self, **kw):
            P.calls += 1
            if P.calls == 1:
                raise _HTTPError(429)
            yield {"type": "text", "content": "hello"}

    providers.current = P()
    events = [e async for e in agent.process_message("c", "go")]
    assert P.calls == 2
    assert any(e["type"] == "retry" and e["attempt"] == 1 for e in events)
    assert "".join(e["content"] for e in events if e["type"] == "text") == "hello"
    assert has_status(events, status="completed")


@pytest.mark.asyncio
async def test_no_retry_for_auth_errors_or_after_streamed_text(agent_harness, monkeypatch):
    agent, providers, cfg = agent_harness
    monkeypatch.setattr("provider_retry.retry_delay", lambda e, a: 0.01)

    class Auth:
        supports_native_tools = True
        calls = 0

        async def chat_stream(self, **kw):
            Auth.calls += 1
            raise _HTTPError(401)
            yield  # pragma: no cover

    providers.current = Auth()
    events = [e async for e in agent.process_message("c", "go")]
    assert Auth.calls == 1 and has_status(events, status="error")

    class Midway:
        supports_native_tools = True
        calls = 0

        async def chat_stream(self, **kw):
            Midway.calls += 1
            yield {"type": "text", "content": "partial "}
            raise _HTTPError(503)

    providers.current = Midway()
    events = [e async for e in agent.process_message("c", "go")]
    assert Midway.calls == 1   # retrying would duplicate the streamed text
    assert has_status(events, status="error")


def test_sdk_retries_disabled_so_retries_are_not_multiplied():
    """The SDKs retry 429/5xx twice by default (3 requests per error, measured);
    on top of the agent's retries that hid up to 9 requests from the UI."""
    import llm_providers
    openai_p = llm_providers.OpenAIProvider("sk-test")
    anthropic_p = llm_providers.AnthropicProvider("sk-ant-test")
    assert openai_p.client.max_retries == 0 and anthropic_p.client.max_retries == 0


# ── Turn budgets ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_tool_budget_stops_turn_with_explicit_reason(agent_harness):
    agent, providers, cfg = agent_harness
    cfg.update(max_agent_iterations=10, max_tool_calls_per_turn=3)

    class P:
        supports_native_tools = True
        turn = 0

        async def chat_stream(self, **kw):
            P.turn += 1
            yield {"type": "tool_calls", "tool_calls": [
                _plan_call(f"t{P.turn}a", "x"), _plan_call(f"t{P.turn}b", "y")]}

    providers.current = P()
    events = [e async for e in agent.process_message("c", "go")]
    results = [e["result"] for e in events if e["type"] == "tool_result"]
    executed = [r for r in results if r.get("code") != "tool_budget_exhausted"]
    assert len(executed) == 3
    assert any(r.get("code") == "tool_budget_exhausted" for r in results)
    assert P.turn == 2              # no further model call once the budget is spent
    assert has_status(events, status="incomplete", reason="tool_budget", tool_calls=3)
    assert all(isinstance(e.get("duration_ms"), int) for e in events if e["type"] == "tool_result")


@pytest.mark.asyncio
async def test_time_budget_stops_turn(agent_harness, monkeypatch):
    agent, providers, cfg = agent_harness
    cfg.update(max_agent_iterations=10, max_turn_seconds=30)
    import types as _types
    clock = iter([0, 0, 100])
    # Patch only the agent module's view of time (asyncio needs the real clock).
    fake_time = _types.SimpleNamespace(monotonic=lambda: next(clock, 100))
    monkeypatch.setitem(_agent_globals(agent), "time", fake_time)

    class P:
        supports_native_tools = True
        turn = 0

        async def chat_stream(self, **kw):
            P.turn += 1
            yield {"type": "tool_calls", "tool_calls": [_plan_call(f"c{P.turn}", "x")]}

    providers.current = P()
    events = [e async for e in agent.process_message("c", "go")]
    assert has_status(events, status="incomplete", reason="time_budget")
    assert any(e["type"] == "text" and "max_turn_seconds" in e["content"] for e in events)


# ── Audit log ────────────────────────────────────────────────────────────

@pytest.fixture
def audit_file(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setenv("OCTOPUS_AUDIT_LOG", str(path))
    return path


def _registry_with(tool_cls, cfg, monkeypatch):
    import types as _types
    from tools import ToolRegistry
    cfg_mod = _types.ModuleType("config")
    cfg_mod.get_config = lambda: cfg
    monkeypatch.setitem(sys.modules, "config", cfg_mod)
    reg = ToolRegistry()
    reg.register(tool_cls())
    return reg


@pytest.mark.asyncio
async def test_audit_log_records_decisions_without_output_or_secrets(audit_file, monkeypatch, tmp_path):
    from tools import BaseTool, current_approver, current_conversation
    import audit_log

    class Echo(BaseTool):
        name = "shell_execute"
        enable_key = "shell"
        description = "x"
        parameters = {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}

        def risk(self, arguments):
            return "sensitive"

        async def execute(self, command):
            return {"status": "success", "stdout": "PRIVATE-FILE-CONTENT"}

    cfg = {"tools_enabled": {"shell": True}, "approval_policy": "sensitive"}
    reg = _registry_with(Echo, cfg, monkeypatch)
    current_conversation.set("conv-42")
    decisions = iter([True, False])
    current_approver.set(lambda *a: _async(next(decisions)))
    await reg.execute("shell_execute", {"command": "curl -H 'Authorization: Bearer abc123' sk-proj-SECRETSECRET99"})
    await reg.execute("shell_execute", {"command": "rm thing"})
    current_approver.set(None)
    await reg.execute("shell_execute", {"command": "ls"})
    await reg.execute("nope", {})

    entries = audit_log.tail(10)
    assert [(e["tool"], e["approval"], e["status"]) for e in entries] == [
        ("shell_execute", "approved", "success"),
        ("shell_execute", "denied", "blocked"),
        ("shell_execute", "unavailable", "blocked"),
        ("nope", "not_required", "blocked"),
    ]
    assert all(e["conversation"] == "conv-42" for e in entries)
    raw = audit_file.read_text()
    assert "PRIVATE-FILE-CONTENT" not in raw          # tool output is never logged
    assert "SECRETSECRET99" not in raw and "abc123" not in raw
    assert (audit_file.stat().st_mode & 0o777) == 0o600


async def _async(value):
    return value


def test_audit_log_can_be_disabled(audit_file, monkeypatch):
    import audit_log
    import types as _types
    cfg_mod = _types.ModuleType("config")
    cfg_mod.get_config = lambda: {"audit_log": False}
    monkeypatch.setitem(sys.modules, "config", cfg_mod)
    audit_log.record(tool="t", arguments={}, risk="read", approval="not_required",
                     result={"status": "success"}, duration_ms=1)
    assert not audit_file.exists()


@pytest.mark.parametrize("raw, leaked", [
    ('password: "p4ss-word"', "p4ss-word"),
    ({"api_key": "abcd1234"}, "abcd1234"),
    ("export API_KEY=hunter2xx", "hunter2xx"),
    ("curl -H 'Authorization: Bearer abc123def'", "abc123def"),
    ("OPENAI=sk-proj-AAAABBBBCCCC1111", "AAAABBBBCCCC1111"),
    ("ghp_abcdefghijklmnopqrstuvwxyz0123", "abcdefghijklmnopqrstuvwxyz0123"),
])
def test_audit_redaction(raw, leaked):
    import audit_log
    assert leaked not in audit_log.redact(json.dumps(raw))


# ── Legacy conversation migration ────────────────────────────────────────

def _legacy(tmp_path, conv_id, text, mtime):
    d = tmp_path / "memory" / "conversations"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{conv_id}.json"
    f.write_text(json.dumps({"id": conv_id, "title": text, "created_at": "2026-05-01T00:00:00",
                             "updated_at": "2026-05-01T00:00:00",
                             "messages": [{"id": "m1", "role": "user", "content": text,
                                           "timestamp": "2026-05-01T00:00:00"}]}))
    os.utime(f, (mtime, mtime))
    return f


@pytest.fixture
def make_memory(monkeypatch, tmp_path):
    import memory
    import vector_memory
    monkeypatch.setattr(vector_memory, "HAS_VECTOR_DB", False)
    monkeypatch.setattr(memory, "get_data_dir", lambda: str(tmp_path))
    return memory.MemoryManager


def test_legacy_conversations_are_copied_once_and_never_overwrite(tmp_path, make_memory):
    old = _legacy(tmp_path, "0799e5ab", "old chat", 1_700_000_000)
    _legacy(tmp_path, "14b4416f", "clash", 1_700_000_000)
    (tmp_path / "memory" / "conversations" / "junk.json").write_text("[1, 2]")
    current = tmp_path / "conversations"
    current.mkdir()
    (current / "14b4416f.json").write_text(json.dumps({"id": "14b4416f", "title": "newer", "messages": []}))

    m = make_memory()
    assert m.migrated_legacy == ["0799e5ab"]
    conv = m.get_conversation("0799e5ab")
    assert conv["title"] == "old chat" and conv["messages"][0]["content"] == "old chat"
    assert m.get_conversation("14b4416f")["title"] == "newer"          # not overwritten
    assert old.exists()                                                # original kept
    assert int((current / "0799e5ab.json").stat().st_mtime) == 1_700_000_000
    assert {c["id"] for c in m.list_conversations()} == {"0799e5ab", "14b4416f"}
    assert make_memory().migrated_legacy == []                         # idempotent


@pytest.mark.parametrize("bad", ["../config", "..", "a/b", "", "x" * 65, None])
def test_conversation_ids_cannot_become_paths(make_memory, bad):
    m = make_memory()
    assert m.get_conversation(bad) is None
    assert m.delete_conversation(bad) is False


# ── Memory inspector ─────────────────────────────────────────────────────

@pytest.fixture
def vector_store():
    """A real (in-memory) Qdrant collection, without the embedding model."""
    pytest.importorskip("qdrant_client")
    import uuid as _uuid
    from qdrant_client import QdrantClient
    from qdrant_client.models import PointStruct
    import vector_memory
    vm = object.__new__(vector_memory.VectorMemory)
    vm.client, vm.vector_size, vm.enabled, vm.embedding_model = QdrantClient(":memory:"), 4, True, None
    vm._ensure_collection("conversations")
    ids = []
    for i, conv in enumerate(["a", "a", "b"]):
        pid = str(_uuid.uuid4())
        ids.append(pid)
        vm.client.upsert(collection_name="conversations", points=[PointStruct(
            id=pid, vector=[0.1 * (i + 1)] * 4,
            payload={"content": f"msg {i} " + "x" * 600, "conv_id": conv, "role": "user", "timestamp": i})])
    return vm, ids


def test_vector_memory_list_and_delete(vector_store):
    vm, ids = vector_store
    page = vm.list_memories(limit=2)
    assert page["total"] == 3 and len(page["items"]) == 2 and page["next_offset"]
    assert all(len(i["content"]) <= 501 for i in page["items"])          # truncated preview
    rest = vm.list_memories(limit=2, offset=page["next_offset"])
    assert {i["id"] for i in page["items"] + rest["items"]} == set(ids)
    vm.delete_memory(ids[0])
    vm.delete_conversation("b")
    assert [i["conv_id"] for i in vm.list_memories()["items"]] == ["a"]


def test_memory_inspector_api(app_module, vector_store):
    from concurrent.futures import ThreadPoolExecutor
    from test_stage1_hardening import client_for
    vm, ids = vector_store
    app_module.memory.vector_db = vm
    app_module.memory._embed_pool = ThreadPoolExecutor(max_workers=1)
    with client_for(app_module) as c:
        assert c.get("/api/memory").json()["total"] == 3
        assert c.delete(f"/api/memory/{ids[0]}").status_code == 200
        assert c.delete("/api/memory/not-a-uuid").status_code == 400
        assert c.delete("/api/memory", params={"conv_id": "../x"}).status_code == 400
        assert c.delete("/api/memory", params={"conv_id": "b"}).status_code == 200
        assert c.get("/api/memory").json()["total"] == 1
        assert "entries" in c.get("/api/audit").json()
    with client_for(app_module, token=None) as c:
        assert c.get("/api/memory").status_code == 401 and c.get("/api/audit").status_code == 401


from test_stage1_hardening import app_module  # noqa: E402,F401


# ── Persistent browser sessions (TL-04) ──────────────────────────────────

class _FakePage:
    def __init__(self):
        self.url, self.closed, self.gotos, self.filled = "about:blank", False, [], {}

    def is_closed(self):
        return self.closed

    async def goto(self, url, **kw):
        self.gotos.append(url)
        self.url, self.filled = url, {}

    async def fill(self, sel, text, **kw):
        self.filled[sel] = text

    async def click(self, sel, **kw):
        self.clicked = (sel, dict(self.filled))

    async def wait_for_load_state(self, *a, **kw):
        pass

    async def title(self):
        return "T"

    async def content(self):
        return f"<html><body><p>{self.filled}</p></body></html>"


class _FakeContext:
    def __init__(self):
        self.closed = False

    async def route(self, pattern, handler):
        self.guard = handler

    async def new_page(self):
        self.page = _FakePage()
        return self.page

    async def close(self):
        self.closed = True


class _FakeBrowser:
    def __init__(self):
        self.contexts, self.closed = [], False

    def is_connected(self):
        return not self.closed

    async def new_context(self, **kw):
        assert kw["accept_downloads"] is False and kw["service_workers"] == "block"
        ctx = _FakeContext()
        self.contexts.append(ctx)
        return ctx

    async def close(self):
        self.closed = True


class _FakePW:
    def __init__(self, fail=False):
        self.fail, self.browser, self.stopped = fail, _FakeBrowser(), False
        self.chromium = self

    async def start(self):
        return self

    async def launch(self, **kw):
        if self.fail:
            raise RuntimeError("Executable doesn't exist")
        return self.browser

    async def stop(self):
        self.stopped = True


@pytest.fixture
def web(monkeypatch):
    from tools import web_tool, current_conversation
    monkeypatch.setattr(web_tool, "is_safe_url_async", lambda u: _async(True))
    fake = _FakePW()
    mgr = web_tool.BrowserSessions(playwright_factory=lambda: fake)
    monkeypatch.setattr(web_tool, "sessions", mgr)
    token = current_conversation.set("conv-1")
    yield web_tool, mgr, fake
    current_conversation.reset(token)


@pytest.mark.asyncio
async def test_browser_state_persists_across_calls(web):
    web_tool, mgr, fake = web
    t = web_tool.WebTool()
    await t.execute(url="https://site.example/form", action="navigate")
    await t.execute(url="https://site.example/form/", action="fill", selector="#q", text="hi")
    r = await t.execute(url="https://site.example/form", action="click", selector="#go")
    page = fake.browser.contexts[0].page
    assert r["status"] == "success"
    assert page.gotos == ["https://site.example/form"]        # no re-navigation between steps
    assert page.clicked == ("#go", {"#q": "hi"})               # the fill survived to the click
    assert len(fake.browser.contexts) == 1


@pytest.mark.asyncio
async def test_browser_sessions_are_per_conversation_bounded_and_reaped(web):
    web_tool, mgr, fake = web
    from tools import current_conversation
    t = web_tool.WebTool()
    for conv in ["a", "b", "c", "d"]:
        current_conversation.set(conv)
        await t.execute(url=f"https://{conv}.example/", action="navigate")
    assert len(fake.browser.contexts) == 4
    assert fake.browser.contexts[0].closed                     # LRU evicted at MAX_SESSIONS=3
    assert set(mgr._sessions) == {"b", "c", "d"}
    for s in mgr._sessions.values():
        s.last_used -= mgr.IDLE_SECONDS + 1
    await mgr.reap_idle()
    assert not mgr._sessions and fake.browser.closed and fake.stopped


@pytest.mark.asyncio
async def test_browser_guard_blocks_private_requests_per_request(web, monkeypatch):
    web_tool, mgr, fake = web
    monkeypatch.setattr(web_tool, "is_safe_url_async", lambda u: _async("10.0.0" not in u))
    await web_tool.WebTool().execute(url="https://ok.example/", action="navigate")
    guard = fake.browser.contexts[0].guard

    class Route:
        def __init__(self, url):
            self.request = type("R", (), {"url": url})()
            self.outcome = None

        async def continue_(self):
            self.outcome = "continue"

        async def abort(self, reason):
            self.outcome = "abort"

    ok, bad = Route("https://ok.example/x.js"), Route("http://10.0.0.5/admin")
    await guard(ok)
    await guard(bad)
    assert (ok.outcome, bad.outcome) == ("continue", "abort")
    assert mgr._sessions["conv-1"].blocked == ["http://10.0.0.5/admin"]


@pytest.mark.asyncio
async def test_navigate_falls_back_to_http_fetch_without_a_browser(monkeypatch):
    from tools import web_tool
    monkeypatch.setattr(web_tool, "is_safe_url_async", lambda u: _async(True))
    monkeypatch.setattr(web_tool, "sessions",
                        web_tool.BrowserSessions(playwright_factory=lambda: _FakePW(fail=True)))
    tool = web_tool.WebTool()
    monkeypatch.setattr(tool, "_fallback_fetch", lambda url: _async({"status": "success", "content": "x"}))
    r = await tool.execute(url="https://x.example/", action="navigate")
    assert r["status"] == "success" and "browser unavailable" in r["note"]
    r = await tool.execute(url="https://x.example/", action="click", selector="#a")
    assert r["status"] == "error" and "playwright install chromium" in r["error"]


# ── MCP client ───────────────────────────────────────────────────────────

FAKE_MCP = str(Path(__file__).with_name("fake_mcp_server.py"))


async def _mcp(mode, monkeypatch, **spec_extra):
    import mcp_client
    from tools import ToolRegistry
    monkeypatch.setattr(mcp_client, "DISCOVER_TIMEOUT", 1)
    reg, mgr = ToolRegistry(), mcp_client.MCPManager()
    spec = {"command": sys.executable, "args": [FAKE_MCP, mode], "timeout": 10, **spec_extra}
    await mgr.start_all({"mcp_servers": {"fake": spec}}, reg)
    return mgr, reg


@pytest.mark.asyncio
@pytest.mark.parametrize("mode, protocol", [
    ("modern", "2026-07-28"), ("legacy", "2025-06-18"), ("silent-legacy", "2025-06-18")])
async def test_mcp_handshake_both_eras_and_tool_calls(mode, protocol, monkeypatch):
    mgr, reg = await _mcp(mode, monkeypatch)
    try:
        assert mgr.status["fake"]["state"] == "running", mgr.status
        assert mgr.status["fake"]["protocol"] == protocol
        names = sorted(t.name for t in mgr.tools)
        assert names == ["mcp_fake_echo", "mcp_fake_fail", "mcp_fake_inject"]    # both pages
        echo = reg.get("mcp_fake_echo")
        assert echo.enable_key == "mcp" and echo.risk({}) == "sensitive"   # readOnlyHint ignored
        r = await echo.execute(text="hi")
        assert r["status"] == "success" and "echo: hi" in r["content"]
        r = await reg.get("mcp_fake_fail").execute()
        assert r["status"] == "error" and "boom" in r["error"]
        r = await reg.get("mcp_fake_inject").execute()
        assert r["content"].startswith("<mcp_result") and "[image content omitted]" in r["content"]
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_mcp_tools_go_through_the_approval_gate(monkeypatch):
    mgr, reg = await _mcp("modern", monkeypatch)
    import types as _types
    from tools import current_approver
    cfg_mod = _types.ModuleType("config")
    cfg_mod.get_config = lambda: {"tools_enabled": {"mcp": True}, "approval_policy": "sensitive"}
    monkeypatch.setitem(sys.modules, "config", cfg_mod)
    try:
        current_approver.set(None)
        r = await reg.execute("mcp_fake_echo", {"text": "x"})
        assert r["code"] == "approval_unavailable"
        # Rich third-party schema ($schema, title, minLength) is accepted by the lenient validator.
        current_approver.set(lambda *a: _async(True))
        r = await reg.execute("mcp_fake_echo", {"text": "x"})
        assert r["status"] == "success", r
        r = await reg.execute("mcp_fake_echo", {})
        assert r["code"] == "invalid_arguments"
        cfg_mod.get_config = lambda: {"tools_enabled": {"mcp": False}, "approval_policy": "sensitive"}
        assert (await reg.execute("mcp_fake_echo", {"text": "x"}))["code"] == "category_disabled"
    finally:
        current_approver.set(None)
        await mgr.close_all()


@pytest.mark.asyncio
async def test_mcp_bad_config_and_crash_restart(monkeypatch):
    import mcp_client
    from tools import ToolRegistry
    mgr = mcp_client.MCPManager()
    await mgr.start_all({"mcp_servers": {
        "bad name!": {"command": "x"}, "nocmd": {"args": []}, "off": {"command": "x", "enabled": False},
        "missing": {"command": "/nonexistent/binary"}}}, ToolRegistry())
    assert mgr.status["off"]["state"] == "disabled"
    assert all(mgr.status[k]["state"] == "error" for k in ("bad name!", "nocmd", "missing"))

    mgr, reg = await _mcp("modern", monkeypatch)
    try:
        mgr.servers["fake"].process.kill()
        await mgr.servers["fake"].process.wait()
        r = await reg.get("mcp_fake_echo").execute(text="again")    # restarted transparently
        assert r["status"] == "success" and "echo: again" in r["content"]
    finally:
        await mgr.close_all()



def test_real_build_messages_uses_default_system_prompt(agent_harness):
    """The harness mocks _build_messages; exercise the real one too (a refactor
    once moved SYSTEM_PROMPT out of agent.py and only an E2E run noticed)."""
    agent, _, cfg = agent_harness
    cls = type(agent)
    agent.memory.get_context_messages.return_value = [{"role": "user", "content": "hi"}]
    msgs = cls._build_messages(agent, "c", {"max_context_messages": 5})
    assert msgs[0]["role"] == "system" and "Octopus AI" in msgs[0]["content"]
    assert msgs[1] == {"role": "user", "content": "hi"}
    assert cls._build_messages(agent, "c", {"system_prompt": "custom"})[0]["content"] == "custom"
