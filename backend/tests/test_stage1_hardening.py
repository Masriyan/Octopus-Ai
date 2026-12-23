"""Stage 1 regressions: each test pins a confirmed audit finding (Dec 2026).

All offline: fake providers, mocked transports, tmp workspaces.
"""
import asyncio
import base64
import importlib.util
import json
import os
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient

BACKEND = Path(__file__).parents[1]


# ─── App-level fixture (fake config + agent, real middleware/routes) ──────

@pytest.fixture
def app_module(monkeypatch, tmp_path):
    fake_config = types.ModuleType("config")
    fake_config.DATA_DIR = tmp_path / "data"
    fake_config.DATA_DIR.mkdir()
    fake_config.get_config = lambda: {
        "api_keys": {"openai": "sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ1234"},
        "approval_timeout_seconds": 30,
    }
    fake_config.update_config = Mock(return_value={})
    fake_config.save_config = Mock()
    monkeypatch.setitem(sys.modules, "config", fake_config)
    memory = Mock()
    memory.get_conversation.return_value = {"id": "c1", "messages": []}
    agent_ns = types.SimpleNamespace(memory=memory)

    async def process_message(conv_id, text, cancel_event=None):
        yield {"type": "text", "content": "AGENT_REACHED"}
        yield {"type": "done", "content": ""}

    agent_ns.process_message = process_message
    monkeypatch.setitem(sys.modules, "agent", types.SimpleNamespace(agent=agent_ns))
    import tools
    monkeypatch.setattr(tools, "register_all_tools", lambda: None)
    spec = importlib.util.spec_from_file_location("stage1_main", BACKEND / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._fake_config = fake_config
    module._agent = agent_ns
    return module


# Absolute URL: Starlette's TestClient otherwise sends "Host: testserver"
# for WebSockets, which the DNS-rebinding guard (correctly) rejects.
WS_URL = "ws://127.0.0.1:8000/ws/chat/c1"


def test_hostname_parsing_covers_ipv6(app_module):
    assert app_module._hostname("[::1]:8000") == "::1"
    assert app_module._hostname("localhost:8000") == "localhost"
    assert app_module._hostname("evil.example") == "evil.example"
    assert "::1" in app_module._allowed_hostnames()


def has_status(events, **fields):
    """Status events carry extra telemetry (duration_ms, tool_calls)."""
    return any(e.get("type") == "status" and all(e.get(k) == v for k, v in fields.items())
               for e in events)


TOKEN = os.environ["OCTOPUS_SESSION_TOKEN"]


def client_for(module, token=TOKEN, **kwargs):
    kwargs.setdefault("base_url", "http://127.0.0.1:8000")
    headers = dict(kwargs.pop("headers", {}))
    if token:
        headers["X-Octopus-Token"] = token
    return TestClient(module.app, headers=headers, **kwargs)


# ── Session token (local multi-user / local-process defense) ─────────────

def test_api_requires_session_token(app_module):
    with client_for(app_module, token=None) as c:
        assert c.get("/api/config").status_code == 401
        assert c.get("/api/config", headers={"X-Octopus-Token": "x" * 40}).status_code == 401
        assert c.get("/api/config", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
        assert c.get("/api/health").status_code == 200          # readiness probe stays public
        assert c.get("/").status_code == 200                     # UI page holds no secret
        assert TOKEN not in c.get("/").text


def test_websocket_requires_session_token(app_module):
    with client_for(app_module, token=None) as c:
        with pytest.raises(Exception):
            with c.websocket_connect(WS_URL) as ws:
                ws.receive_json()
        # Browser style: token as a subprotocol; the server echoes only the neutral name.
        with c.websocket_connect(WS_URL, subprotocols=["octopus.v1", f"octopus.token.{TOKEN}"]) as ws:
            assert ws.accepted_subprotocol == "octopus.v1"
        with pytest.raises(Exception):
            with c.websocket_connect(WS_URL, subprotocols=["octopus.v1", "octopus.token.wrong"]) as ws:
                ws.receive_json()


def test_session_token_file_is_private_and_stable(tmp_path, monkeypatch):
    import session_token
    monkeypatch.delenv("OCTOPUS_SESSION_TOKEN")
    f = tmp_path / "d" / ".session_token"
    t1 = session_token.load_session_token(f)
    assert len(t1) >= 32 and (f.stat().st_mode & 0o777) == 0o600
    assert session_token.load_session_token(f) == t1          # survives restarts / --reload
    f.chmod(0o644)                                              # leaked permissions => rotate
    t2 = session_token.load_session_token(f)
    assert t2 != t1 and (f.stat().st_mode & 0o777) == 0o600


# SEC-01 ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["/tmp/evil_abs.txt", "../../escape.txt", "..\\..\\win.txt",
                                  ".bashrc", "..", "a/b/../../c.txt"])
def test_upload_cannot_escape_upload_dir(app_module, name, tmp_path):
    with client_for(app_module) as c:
        r = c.post("/api/upload", files={"file": (name, b"data", "text/plain")})
    assert r.status_code == 200, r.text
    saved = Path(r.json()["path"]).resolve()
    uploads = (app_module._fake_config.DATA_DIR / "uploads").resolve()
    assert saved.parent == uploads and saved.read_bytes() == b"data"
    assert not r.json()["filename"].startswith(".")
    assert not Path("/tmp/evil_abs.txt").exists() or name != "/tmp/evil_abs.txt"


def test_upload_does_not_overwrite_and_enforces_size(app_module):
    with client_for(app_module) as c:
        a = c.post("/api/upload", files={"file": ("same.txt", b"1", "text/plain")}).json()["path"]
        b = c.post("/api/upload", files={"file": ("same.txt", b"2", "text/plain")}).json()["path"]
        big = c.post("/api/upload", files={"file": ("big.bin", b"x" * (10 * 1024 * 1024 + 1))})
    assert a != b
    assert big.status_code == 413
    assert len(list((app_module._fake_config.DATA_DIR / "uploads").glob("*big.bin"))) == 0


# SEC-02 / SEC-03 ───────────────────────────────────────────────────────

def test_remote_client_blocked_for_http_and_websocket(app_module):
    with client_for(app_module, client=("203.0.113.7", 4444)) as c:
        assert c.get("/api/config").status_code == 403
        with pytest.raises(Exception):
            with c.websocket_connect(WS_URL) as ws:
                ws.receive_json()


def test_dns_rebinding_host_rejected(app_module):
    with client_for(app_module, base_url="http://attacker.example:8000") as c:
        assert c.get("/api/config").status_code == 403
        with pytest.raises(Exception):
            with c.websocket_connect("ws://attacker.example:8000/ws/chat/c1") as ws:
                ws.receive_json()


@pytest.mark.parametrize("host", ["http://127.0.0.1:8000", "http://localhost:8000"])
def test_loopback_hosts_allowed(app_module, host):
    with client_for(app_module, base_url=host) as c:
        assert c.get("/api/health").status_code == 200


def test_cross_site_websocket_rejected_same_origin_allowed(app_module):
    with client_for(app_module) as c:
        with pytest.raises(Exception):
            with c.websocket_connect(WS_URL, headers={"Origin": "https://attacker.example"}) as ws:
                ws.receive_json()
        for origin in ("http://127.0.0.1:8000", "http://localhost:5500"):
            with c.websocket_connect(WS_URL, headers={"Origin": origin}) as ws:
                ws.send_text(json.dumps({"content": "hi"}))
                assert ws.receive_json()["content"] == "AGENT_REACHED"


def test_cross_site_state_change_rejected(app_module):
    with client_for(app_module) as c:
        r = c.post("/api/upload", files={"file": ("x.txt", b"x")},
                   headers={"Origin": "https://attacker.example"})
        assert r.status_code == 403
        r = c.post("/api/conversations", headers={"Origin": "null"})
        assert r.status_code == 403
        assert c.post("/api/config", json={"temperature": 0.5},
                      headers={"Origin": "http://127.0.0.1:8000"}).status_code == 200
        # Reads are not origin-gated (CORS already hides their responses).
        assert c.get("/api/health", headers={"Origin": "https://attacker.example"}).status_code == 200


def test_api_key_mask_reveals_only_last_four(app_module):
    with client_for(app_module) as c:
        masked = c.get("/api/config").json()["api_keys"]["openai"]
    assert masked == "…1234"


def test_config_post_validation_error_is_400(app_module):
    app_module._fake_config.update_config.side_effect = ValueError("unknown or read-only setting: x")
    with client_for(app_module) as c:
        assert c.post("/api/config", json={"x": 1}).status_code == 400


# SEC-07: approval round-trip over the WebSocket ────────────────────────

def test_websocket_approval_round_trip(app_module):
    from tools import current_approver

    async def process_message(conv_id, text, cancel_event=None):
        approver = current_approver.get()
        approved = await approver("shell_execute", {"command": "echo hi"}, "sensitive")
        yield {"type": "text", "content": f"approved={approved}"}
        yield {"type": "done", "content": ""}

    app_module._agent.process_message = process_message
    with client_for(app_module) as c, c.websocket_connect(WS_URL) as ws:
        for decision in (True, False):
            ws.send_text(json.dumps({"content": "run"}))
            req = ws.receive_json()
            assert req["type"] == "approval_request" and req["risk"] == "sensitive"
            assert req["arguments"] == {"command": "echo hi"}
            ws.send_text(json.dumps({"type": "approval_response", "id": req["id"], "approved": decision}))
            assert ws.receive_json()["content"] == f"approved={decision}"
            assert ws.receive_json()["type"] == "done"


def test_stop_denies_pending_approval(app_module):
    from tools import current_approver
    outcome = {}

    async def process_message(conv_id, text, cancel_event=None):
        outcome["approved"] = await current_approver.get()("shell_execute", {}, "sensitive")
        yield {"type": "done", "content": ""}

    app_module._agent.process_message = process_message
    with client_for(app_module) as c, c.websocket_connect(WS_URL) as ws:
        ws.send_text(json.dumps({"content": "run"}))
        assert ws.receive_json()["type"] == "approval_request"
        ws.send_text(json.dumps({"type": "stop"}))
        assert ws.receive_json()["type"] == "done"
    assert outcome.get("approved") in (False, None)


# ─── Registry approval gate ─────────────────────────────────────────────

class _SensitiveProbe:
    pass


@pytest.fixture
def gate(monkeypatch):
    from tools import BaseTool, ToolRegistry

    class Probe(BaseTool):
        name = "shell_probe"
        parameters = {"type": "object", "properties": {"command": {"type": "string"}},
                      "required": ["command"]}

        def risk(self, arguments):
            return "sensitive"

        async def execute(self, **kwargs):
            return {"status": "success"}

    cfg = {"tools_enabled": {"shell": True}, "tool_mode": "auto"}
    cfg_mod = types.ModuleType("config")
    cfg_mod.get_config = lambda: cfg
    monkeypatch.setitem(sys.modules, "config", cfg_mod)
    reg = ToolRegistry()
    reg.register(Probe())
    return reg, cfg


@pytest.mark.asyncio
async def test_sensitive_action_denied_without_interactive_user(gate):
    reg, _ = gate
    result = await reg.execute("shell_probe", {"command": "x"})
    assert result["code"] == "approval_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("answer,code", [(True, None), (False, "approval_denied"),
                                         ("yes", "approval_denied")])
async def test_approver_decision_is_enforced(gate, answer, code):
    from tools import current_approver
    reg, _ = gate
    approver = AsyncMock(return_value=answer)
    token = current_approver.set(approver)
    try:
        result = await reg.execute("shell_probe", {"command": "x"})
    finally:
        current_approver.reset(token)
    assert result.get("code") == code
    approver.assert_awaited_once_with("shell_probe", {"command": "x"}, "sensitive")


@pytest.mark.asyncio
async def test_policy_off_and_destructive_modes(gate):
    reg, cfg = gate
    cfg["approval_policy"] = "off"
    assert (await reg.execute("shell_probe", {"command": "x"}))["status"] == "success"
    cfg["approval_policy"] = "destructive"
    assert (await reg.execute("shell_probe", {"command": "x"}))["status"] == "success"


def test_builtin_risk_classes():
    from tools.file_tool import FileTool
    from tools.shell_tool import ShellTool
    from tools.code_tool import CodeTool
    from tools.web_tool import WebTool
    f = FileTool()
    assert f.risk({"operation": "read"}) == "read"
    assert f.risk({"operation": "write"}) == "reversible"
    assert f.risk({"operation": "delete"}) == "destructive"
    assert ShellTool().risk({"command": "ls"}) == "sensitive"
    assert CodeTool().risk({"code": "1"}) == "sensitive"
    assert WebTool().risk({"url": "https://x"}) == "read"


# ─── Shell / code subprocess isolation (SEC-05, SEC-06, TL-01/02) ───────

@pytest.mark.asyncio
async def test_shell_env_has_no_server_secrets(monkeypatch):
    from tools.shell_tool import ShellTool
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak")
    r = await ShellTool().execute("env")
    assert r["status"] == "success"
    assert "sk-should-not-leak" not in r["stdout"]
    assert "OPENAI_API_KEY" not in r["stdout"]


@pytest.mark.asyncio
async def test_shell_isolates_whole_command_line():
    from tools._proc import unshare_available
    from tools.shell_tool import ShellTool
    if not unshare_available():
        pytest.skip("unprivileged user namespaces unavailable on this host")
    host_ns = os.readlink("/proc/self/ns/net")
    r = await ShellTool().execute(
        "readlink /proc/self/ns/net; readlink /proc/self/ns/net && (readlink /proc/self/ns/net)")
    namespaces = r["stdout"].split()
    assert len(namespaces) == 3, r
    assert host_ns not in namespaces


@pytest.mark.asyncio
async def test_shell_timeout_kills_whole_process_group(tmp_path):
    from tools.shell_tool import ShellTool
    marker = tmp_path / "alive"
    r = await ShellTool().execute(f"true; (sleep 2; touch {marker}) & sleep 10", timeout=1)
    assert r["status"] == "timeout"
    await asyncio.sleep(3)
    assert not marker.exists(), "grandchild survived the timeout"


@pytest.mark.asyncio
async def test_shell_cancellation_kills_process_group(tmp_path):
    from tools.shell_tool import ShellTool
    marker = tmp_path / "alive_after_cancel"
    task = asyncio.create_task(ShellTool().execute(f"true; (sleep 2; touch {marker}) & sleep 10"))
    await asyncio.sleep(0.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(3)
    assert not marker.exists()


@pytest.mark.asyncio
async def test_shell_output_is_capped_and_timeout_clamped():
    from tools import shell_tool
    r = await shell_tool.ShellTool().execute("head -c 3000000 /dev/zero | tr '\\0' 'a'")
    assert len(r["stdout"]) == 10_000 and r["truncated"] is True
    assert shell_tool.MAX_TIMEOUT == 300


@pytest.mark.asyncio
async def test_shell_compound_command_starting_with_subshell_runs():
    from tools.shell_tool import ShellTool
    r = await ShellTool().execute("(echo sub) && echo after")
    assert r["status"] == "success" and r["stdout"].split() == ["sub", "after"]


@pytest.mark.asyncio
async def test_code_tool_env_and_cleanup(monkeypatch):
    import glob
    import tempfile
    from tools.code_tool import CodeTool
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-not-leak")
    before = set(glob.glob(os.path.join(tempfile.gettempdir(), "octopus_code_*")))
    r = await CodeTool().execute(
        "import os\nopen('artifact.txt','w').write('x')\nprint(os.environ.get('ANTHROPIC_API_KEY'))")
    assert r["status"] == "success", r
    assert r["stdout"].strip() == "None"
    after = set(glob.glob(os.path.join(tempfile.gettempdir(), "octopus_code_*")))
    assert after - before == set(), "temp dir leaked"


# SEC-12 ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("pattern", ["../" * 20 + "etc/passw*", "/etc/passwd", "~/.ssh/*"])
async def test_file_search_pattern_cannot_escape(pattern):
    from tools.file_tool import FileTool
    r = await FileTool().execute(operation="search", path=".", pattern=pattern)
    assert r["status"] == "error"


@pytest.mark.asyncio
async def test_file_search_returns_each_match_once(tmp_path):
    from tools.file_tool import FileTool
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.txt").write_text("x")
    r = await FileTool().execute(operation="search", path=".", pattern="**/*.txt")
    assert r["status"] == "success" and r["count"] == 1, r


@pytest.mark.asyncio
async def test_file_write_is_atomic_with_backup(tmp_path):
    from tools.file_tool import FileTool
    f = FileTool()
    await f.execute(operation="write", path="note.txt", content="v1")
    r = await f.execute(operation="write", path="note.txt", content="v2")
    assert (tmp_path / "note.txt").read_text() == "v2"
    assert Path(r["backup"]).read_text() == "v1"
    assert not list(tmp_path.glob(".octopus-*"))


# SEC-08 ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8000/api/config", "http://localhost/", "http://[::1]/",
    "http://169.254.169.254/latest/meta-data/", "http://10.0.0.1/", "http://192.168.1.1/",
    "http://100.64.0.1/", "http://[::ffff:127.0.0.1]/", "http://0.0.0.0/",
    "file:///etc/passwd", "ftp://1.1.1.1/", "http://unresolvable.invalid/",
    "http://app.localhost/",
])
def test_ssrf_guard_blocks(url):
    from tools.web_tool import is_safe_url
    assert is_safe_url(url) is False


def test_ssrf_guard_allows_public_literal():
    from tools.web_tool import is_safe_url
    assert is_safe_url("https://1.1.1.1/") is True


@pytest.mark.asyncio
async def test_fallback_fetch_rechecks_every_redirect(monkeypatch):
    from tools import web_tool

    def handler(request):
        if request.url.host == "1.1.1.1":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8000/api/config"})
        raise AssertionError(f"must not reach {request.url}")

    real = httpx.AsyncClient
    monkeypatch.setattr(web_tool.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    r = await web_tool.WebTool()._fallback_fetch("http://1.1.1.1/")
    assert r["status"] == "error" and "127.0.0.1" in r["error"]


def test_web_schema_exposes_extract_links():
    from tools import _validate_arguments
    from tools.web_tool import WebTool
    _validate_arguments({"url": "https://x", "extract_links": True}, WebTool().parameters)


# ─── Config (SEC-09, CFG-01, CFG-02) ─────────────────────────────────────

@pytest.fixture
def real_config(monkeypatch, tmp_path):
    sys.modules.pop("config", None)
    import config
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(config, "DOTENV_FILE", tmp_path / ".env")
    return config


def test_corrupt_config_fails_closed(real_config):
    real_config.CONFIG_FILE.write_text('{"tools_enabled": {"shell": false')
    cfg = real_config.get_config()
    assert not any(cfg["tools_enabled"].values())
    assert "config_error" in cfg


def test_defaults_not_mutated_and_save_is_atomic(real_config):
    real_config.update_config({"tools_enabled": {"shell": False}})
    assert real_config.DEFAULT_CONFIG["tools_enabled"]["shell"] is True
    assert json.loads(real_config.CONFIG_FILE.read_text())["tools_enabled"]["shell"] is False
    assert not list(real_config.CONFIG_FILE.parent.glob(".config-*"))


@pytest.mark.parametrize("updates", [
    {"api_keys": {"openai": "x"}}, {"unknown_key": 1}, {"tool_mode": "yolo"},
    {"approval_policy": "never"}, {"tools_enabled": {"shell": "true"}},
    {"tools_enabled": {"rootkit": True}}, {"temperature": "hot"}, {"max_agent_iterations": True},
])
def test_update_config_rejects_bad_input(real_config, updates):
    with pytest.raises(ValueError):
        real_config.update_config(updates)


# ─── Memory (MEM-01, SEC-16) ─────────────────────────────────────────────

@pytest.fixture
def memory_manager(monkeypatch, tmp_path):
    import memory
    import vector_memory
    monkeypatch.setattr(vector_memory, "HAS_VECTOR_DB", False)
    monkeypatch.setattr(memory, "get_data_dir", lambda: str(tmp_path))
    return memory.MemoryManager()


def test_corrupt_conversation_raises_instead_of_forking(memory_manager):
    conv = memory_manager.create_conversation()
    memory_manager._conv_path(conv["id"]).write_text("{corrupt")
    count = len(list(memory_manager.conv_dir.glob("*.json")))
    with pytest.raises(ValueError):
        memory_manager.add_message(conv["id"], "user", "hi")
    assert len(list(memory_manager.conv_dir.glob("*.json"))) == count


def test_delete_conversation_forgets_vectors(memory_manager):
    memory_manager.vector_db.enabled = True
    memory_manager.vector_db.delete_conversation = Mock()
    conv = memory_manager.create_conversation()
    assert memory_manager.delete_conversation(conv["id"])
    memory_manager._embed_pool.shutdown(wait=True)
    memory_manager.vector_db.delete_conversation.assert_called_once_with(conv["id"])


# ─── Agent loop (AG-01, AG-02, SEC-10, LC-01) ────────────────────────────

@pytest.fixture
def agent_harness(monkeypatch):
    from tools import ToolRegistry
    from tools.plan_tool import PlanTool
    cfg = {"llm_provider": "fake", "tool_mode": "native", "tools_enabled": {"plan": True},
           "max_agent_iterations": 3}
    cfg_mod = types.ModuleType("config")
    cfg_mod.get_config = lambda: cfg
    monkeypatch.setitem(sys.modules, "config", cfg_mod)
    providers = types.ModuleType("llm_providers")
    providers.current = None
    # agent.py binds get_provider at import: route it through providers.current.
    providers.get_provider = lambda *a: providers.current
    monkeypatch.setitem(sys.modules, "llm_providers", providers)
    mem_mod = types.ModuleType("memory")
    mem_mod.MemoryManager = Mock
    monkeypatch.setitem(sys.modules, "memory", mem_mod)
    spec = importlib.util.spec_from_file_location("stage1_agent", BACKEND / "agent.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    reg = ToolRegistry()
    reg.register(PlanTool())
    monkeypatch.setattr(module, "registry", reg)
    agent = module.OctopusAgent()
    agent._tools_registered = True
    agent._build_messages = Mock(return_value=[{"role": "system", "content": "sys"}])
    agent._retrieve_memories = AsyncMock(return_value=None)
    return agent, providers, cfg


def _plan_call(cid, title):
    return {"id": cid, "name": "update_plan",
            "arguments": {"steps": [{"title": title, "status": "pending"}]}}


@pytest.mark.asyncio
async def test_parallel_calls_streamed_as_separate_chunks_all_run(agent_harness):
    agent, providers, _ = agent_harness

    class P:
        supports_native_tools = True
        turn = 0

        async def chat_stream(self, **kw):
            P.turn += 1
            if P.turn == 1:
                yield {"type": "tool_calls", "tool_calls": [_plan_call("a", "A")]}
                yield {"type": "tool_calls", "tool_calls": [_plan_call("b", "B")]}
            else:
                yield {"type": "text", "content": "final"}

    providers.current = P()
    events = [e async for e in agent.process_message("c", "go")]
    started = [e["arguments"]["steps"][0]["title"] for e in events if e["type"] == "tool_start"]
    assert started == ["A", "B"]
    assert has_status(events, status="completed")


@pytest.mark.asyncio
async def test_iteration_limit_reports_incomplete(agent_harness):
    agent, providers, _ = agent_harness

    class P:
        supports_native_tools = True

        async def chat_stream(self, **kw):
            yield {"type": "tool_calls", "tool_calls": [_plan_call(None, "loop")]}

    providers.current = P()
    events = [e async for e in agent.process_message("c", "go")]
    assert sum(e["type"] == "tool_start" for e in events) == 3  # max_agent_iterations
    assert any(e["type"] == "text" and "incomplete" in e["content"] for e in events)
    assert has_status(events, status="incomplete", reason="max_iterations")
    saved = [c.args for c in agent.memory.add_message.call_args_list if c.args[1] == "assistant"]
    assert any("incomplete" in args[2] for args in saved)


@pytest.mark.asyncio
async def test_emulated_iteration_limit_reports_incomplete(agent_harness):
    agent, providers, cfg = agent_harness
    cfg["tool_mode"] = "emulated"

    class P:
        supports_native_tools = False

        async def chat_stream(self, **kw):
            yield {"type": "text", "content": json.dumps(
                {"tool": "update_plan", "arguments": {"steps": []}})}

    providers.current = P()
    events = [e async for e in agent.process_message("c", "go")]
    assert has_status(events, status="incomplete", reason="max_iterations")


@pytest.mark.asyncio
async def test_cancel_persists_partial_text(agent_harness):
    agent, providers, _ = agent_harness
    gate = asyncio.Event()

    class P:
        supports_native_tools = True

        async def chat_stream(self, **kw):
            yield {"type": "text", "content": "partial answer"}
            await gate.wait()  # hangs until cancelled

    providers.current = P()

    async def consume():
        async for _ in agent.process_message("c", "go"):
            pass

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    saved = [c.args for c in agent.memory.add_message.call_args_list if c.args[1] == "assistant"]
    assert saved and saved[-1][2].startswith("partial answer")


@pytest.mark.asyncio
async def test_rag_memories_injected_as_untrusted_user_data(agent_harness):
    agent, providers, _ = agent_harness
    agent._retrieve_memories = AsyncMock(return_value="<memory>x</memory>")
    seen = {}

    class P:
        supports_native_tools = True

        async def chat_stream(self, messages, **kw):
            seen["messages"] = list(messages)
            yield {"type": "text", "content": "ok"}

    providers.current = P()
    [e async for e in agent.process_message("conv-9", "go")]
    assert seen["messages"][1] == {"role": "user", "content": "<memory>x</memory>"}
    agent._retrieve_memories.assert_awaited_once_with("go", "conv-9")


# AG-03 ─────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_delegate_exhausted_is_incomplete_not_success(monkeypatch):
    from tools import ToolRegistry, delegate_tool
    from tools.plan_tool import PlanTool
    cfg = {"llm_provider": "fake", "tool_mode": "native",
           "tools_enabled": {"plan": True, "delegate": True}, "delegate_max_steps": 2}
    cfg_mod = types.ModuleType("config")
    cfg_mod.get_config = lambda: cfg
    monkeypatch.setitem(sys.modules, "config", cfg_mod)
    providers = types.ModuleType("llm_providers")

    class P:
        supports_native_tools = True

        async def chat_stream(self, **kw):
            yield {"type": "tool_calls", "tool_calls": [{"name": "update_plan",
                                                         "arguments": {"steps": []}}]}

    providers.get_provider = lambda *a: P()
    monkeypatch.setitem(sys.modules, "llm_providers", providers)
    reg = ToolRegistry()
    reg.register(PlanTool())
    reg.register(delegate_tool.DelegateTool())
    monkeypatch.setattr(delegate_tool, "registry", reg)
    result = await reg.execute("delegate_task", {"objective": "x"})
    assert result["status"] == "incomplete"
    assert "step limit" in result["reason"]
    assert result["tools_executed"] == 2


# ─── Providers (PR-01..05) ───────────────────────────────────────────────

def test_gemini_schema_keeps_items_and_enums():
    from llm_providers import GeminiProvider
    from tools.plan_tool import PlanTool
    from tools.file_tool import FileTool
    g = GeminiProvider(api_key="offline")
    decls = g._convert_tools_to_gemini([PlanTool().to_function_schema(),
                                        FileTool().to_function_schema()])[0].function_declarations
    plan = decls[0].parameters_json_schema
    assert plan["properties"]["steps"]["items"]["properties"]["status"]["enum"] == [
        "pending", "in_progress", "done"]
    assert "enum" in decls[1].parameters_json_schema["properties"]["operation"]


def test_gemini_thought_signature_round_trip_and_unique_ids():
    from google.genai import types as gt
    from llm_providers import GeminiProvider
    part = gt.Part.from_function_call(name="update_plan", args={"steps": []})
    part.thought_signature = b"sig-bytes"
    first = GeminiProvider._function_call(part, 0)
    second = GeminiProvider._function_call(part, 1)
    assert first["id"] != second["id"]
    assert base64.b64decode(first["provider_meta"]["gemini_thought_signature"]) == b"sig-bytes"
    g = GeminiProvider(api_key="offline")
    msg = {"role": "assistant", "content": None, "tool_calls": [{
        "id": first["id"], "type": "function", "provider_meta": first["provider_meta"],
        "function": {"name": "update_plan", "arguments": "{}"}}]}
    _, contents = g._convert_messages_to_gemini([msg])
    assert contents[0].parts[0].thought_signature == b"sig-bytes"


@pytest.mark.asyncio
async def test_gemini_stream_uses_async_client():
    from llm_providers import GeminiProvider
    g = GeminiProvider(api_key="offline")
    from google.genai import types as gt

    async def fake_stream():
        yield gt.GenerateContentResponse(candidates=[gt.Candidate(content=gt.Content(
            role="model", parts=[gt.Part.from_text(text="hello")]))])

    g.client = types.SimpleNamespace(aio=types.SimpleNamespace(models=types.SimpleNamespace(
        generate_content_stream=AsyncMock(return_value=fake_stream()))))
    chunks = [c async for c in g.chat_stream([{"role": "user", "content": "hi"}])]
    assert chunks[0] == {"type": "text", "content": "hello", "done": False}


@pytest.mark.asyncio
@pytest.mark.parametrize("status,body", [(404, '{"error":"model \\"nope\\" not found"}'),
                                         (200, '{"error":"out of memory"}\n')])
async def test_ollama_errors_are_raised(monkeypatch, status, body):
    import llm_providers
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(
        transport=httpx.MockTransport(lambda r: httpx.Response(status, text=body)), **kw))
    with pytest.raises(RuntimeError, match="Ollama error"):
        [c async for c in llm_providers.OllamaProvider().chat_stream([{"role": "user", "content": "x"}])]


@pytest.mark.asyncio
async def test_openai_tool_calls_kept_when_finish_reason_is_stop():
    from llm_providers import OpenAIProvider
    ns = types.SimpleNamespace

    def chunk(delta=None, finish=None):
        return ns(choices=[ns(delta=delta or ns(content=None, tool_calls=None), finish_reason=finish)])

    tc = ns(index=0, id="call_1", function=ns(name="update_plan", arguments='{"steps": []}'))

    async def stream():
        yield chunk(ns(content=None, tool_calls=[tc]))
        yield chunk(finish="stop")

    p = OpenAIProvider.__new__(OpenAIProvider)
    p.client = ns(chat=ns(completions=ns(create=AsyncMock(return_value=stream()))))
    out = [c async for c in p.chat_stream([{"role": "user", "content": "x"}])]
    calls = [c for c in out if c["type"] == "tool_calls"]
    assert calls and calls[0]["tool_calls"][0]["name"] == "update_plan"


def test_openai_wire_messages_strip_internal_meta():
    from llm_providers import OpenAIProvider
    msgs = [{"role": "assistant", "tool_calls": [{"id": "1", "type": "function",
             "function": {"name": "x", "arguments": "{}"}, "provider_meta": {"k": "v"}}]}]
    wire = OpenAIProvider._wire_messages(msgs)
    assert "provider_meta" not in wire[0]["tool_calls"][0]
    assert "provider_meta" in msgs[0]["tool_calls"][0]  # original untouched
