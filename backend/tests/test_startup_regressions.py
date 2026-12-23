"""Offline checks: real routes/middleware with agent and credentials isolated."""
import asyncio
import importlib.util
import json
import os
import sys
import types
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def app_client(monkeypatch):
    fake_config = types.ModuleType("config")
    fake_config.DATA_DIR = Path("/tmp/opencode")
    fake_config.get_config = lambda: {"api_keys": {}}
    fake_config.update_config = Mock(return_value={})
    fake_config.save_config = Mock()
    monkeypatch.setitem(sys.modules, "config", fake_config)
    monkeypatch.setitem(sys.modules, "agent", types.SimpleNamespace(agent=types.SimpleNamespace(memory=Mock())))
    import tools
    monkeypatch.setattr(tools, "register_all_tools", lambda: None)
    spec = importlib.util.spec_from_file_location("isolated_main", Path(__file__).parents[1] / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Real loopback Host: the server rejects unknown Host headers (DNS rebinding).
    with TestClient(module.app, base_url="http://127.0.0.1:8000",
                    headers={"X-Octopus-Token": os.environ["OCTOPUS_SESSION_TOKEN"]}) as client:
        yield client


@pytest.mark.parametrize("origin", ["http://localhost:5500", "http://127.0.0.1:5500", "http://[::1]:5500"])
@pytest.mark.parametrize("path", ["/api/config", "/api/config/apikey"])
@pytest.mark.parametrize("pna", [False, True])
def test_legacy_preflight(app_client, origin, path, pna):
    headers = {"Origin": origin, "Access-Control-Request-Method": "POST",
               "Access-Control-Request-Headers": "content-type"}
    if pna:
        headers["Access-Control-Request-Private-Network"] = "true"
    response = app_client.options(path, headers=headers)
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    assert "content-type" in response.headers["access-control-allow-headers"]
    assert (response.headers.get("access-control-allow-private-network") == "true") == pna


@pytest.mark.parametrize("origin", ["http://0.0.0.0:5500", "null", "http://localhost:5501", "https://evil.example", "http://localhost.evil.example:5500"])
def test_reject_other_origins(app_client, origin):
    response = app_client.options("/api/config", headers={"Origin": origin,
        "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type",
        "Access-Control-Request-Private-Network": "true"})
    assert response.status_code == 400
    assert "origin" in response.text
    assert "access-control-allow-origin" not in response.headers
    assert "access-control-allow-private-network" not in response.headers


def test_same_origin_ui_and_api(app_client):
    assert app_client.get("/").status_code == 200
    assert "Octopus" in app_client.get("/").text
    for path in ("/index.html", "/js/app.js", "/css/main.css", "/api/health"):
        assert app_client.get(path).status_code == 200
    for path in ("/.env", "/data/config.json", "/api/not-found", "/js/%2e%2e/%2e%2e/.env"):
        assert app_client.get(path).status_code == 404
    assert app_client.post("/api/config", json={"temperature": 0.5}).status_code == 200
    assert app_client.post("/api/config/apikey", json={"provider": "invalid", "key": "fake"}).status_code == 400


@pytest.mark.parametrize("key", ["", "   ", "lv-offline-test", " lv-offline-test "])
def test_image_rejects_key_before_client(monkeypatch, key):
    monkeypatch.setitem(sys.modules, "config", types.SimpleNamespace(get_config=lambda: {"api_keys": {"openai": key}}))
    constructor = Mock(side_effect=AssertionError("Must not construct network client"))
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=constructor))
    from tools.image_tool import ImageTool
    result = asyncio.run(ImageTool().execute("offline test"))
    assert result["status"] == "error"
    assert "OpenAI" in result["error"]
    assert "lv-offline-test" not in result["error"]
    constructor.assert_not_called()


@pytest.mark.parametrize("base_url", [None, "https://api.openai.com/v1"])
def test_openai_rejects_lapakvip(monkeypatch, base_url):
    from llm_providers import OpenAIProvider
    constructor = Mock()
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=constructor))
    with pytest.raises(ValueError, match="LapakVIP"):
        OpenAIProvider("lv-offline-test", base_url)
    constructor.assert_not_called()


def test_lapakvip_still_uses_router(monkeypatch):
    from llm_providers import LapakVIPProvider
    constructor = Mock()
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(AsyncOpenAI=constructor))
    LapakVIPProvider("lv-offline-test")
    assert constructor.call_args.kwargs["base_url"] == LapakVIPProvider.DEFAULT_BASE_URL


def test_readiness_retries_until_healthy(monkeypatch):
    import wait_ready
    from io import BytesIO
    bad = BytesIO(json.dumps({"status": "starting"}).encode())
    bad.status = 200
    good = BytesIO(json.dumps({"status": "healthy", "agent": "Octopus AI"}).encode())
    good.status = 200
    opener = Mock()
    opener.open.side_effect = [OSError("not listening"), bad, good]
    monkeypatch.setattr(wait_ready, "build_opener", lambda *_: opener)
    monkeypatch.setattr(wait_ready.time, "sleep", lambda _: None)
    wait_ready.wait_ready(os.getpid(), 5)
    assert opener.open.call_count == 3


def test_readiness_timeout_and_dead_process(monkeypatch):
    import wait_ready
    with pytest.raises(RuntimeError, match="timed out"):
        wait_ready.wait_ready(os.getpid(), 0)
    monkeypatch.setattr(wait_ready.os, "kill", Mock(side_effect=ProcessLookupError))
    with pytest.raises(RuntimeError, match="exited"):
        wait_ready.wait_ready(999999, 1)


def test_readiness_real_http(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from wait_ready import wait_ready

    class Handler(BaseHTTPRequestHandler):
        calls = 0

        def do_GET(self):
            Handler.calls += 1
            self.send_response(503 if Handler.calls == 1 else 200)
            self.end_headers()
            self.wfile.write(b'{"status":"healthy","agent":"Octopus AI"}')

        def log_message(self, *_):
            pass

    # The probe must ignore shell proxy settings for its loopback health request.
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            wait_ready(os.getpid(), 5, f"http://127.0.0.1:{server.server_port}/api/health")
            assert Handler.calls == 2
        finally:
            server.shutdown()
            thread.join()
