"""Offline DOM regression: python3 backend/tests/frontend_browser.py.

Requires Playwright and Chrome (or Playwright's installed Chromium).
Only public frontend files are read; all HTTP and WebSocket traffic is mocked.
"""
import os
import shutil
from pathlib import Path

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[2] / "frontend"


TOKEN = "browser_test_token_" + "x" * 24


def run(browser, blocked):
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    held = []
    posts = []
    config = {"llm_provider": "ollama", "model": "llama3.2", "temperature": 0.7}
    conv = {"id": "offline-chat", "title": "Offline Chat", "messages": []}

    def route(request):
        url = request.request.url
        path = url.removeprefix("http://octopus.test")
        method = request.request.method
        if not url.startswith("http://octopus.test/"):
            request.fulfill(status=200, body="")
        elif path == blocked and method == "GET":
            held.append(request)
        elif path == "/api/config":
            if method == "POST":
                posts.append(request.request.post_data_json)
            request.fulfill(json=config)
        elif path.startswith("/api/models/"):
            request.fulfill(json={"models": ["llama3.2"]})
        elif path == "/api/config/system-prompt":
            request.fulfill(json={"system_prompt": "Offline prompt"})
        elif path == "/api/conversations":
            request.fulfill(json=conv if method == "POST" else {"conversations": []})
        elif path == "/api/conversations/offline-chat":
            request.fulfill(json=conv)
        elif path == "/api/mcp":
            request.fulfill(json={"servers": {}, "tools": []})
        elif path in ("/", "/js/app.js", "/css/main.css") or path.startswith("/vendor/"):
            file = ROOT / ("index.html" if path == "/" else path.lstrip("/"))
            request.fulfill(path=str(file))
        else:
            raise AssertionError(f"Unexpected request: {method} {path}")

    context.route("**/*", route)
    context.route_web_socket("**/*", lambda ws: ws.on_message(lambda _: None))
    try:
        page.goto(f"http://octopus.test/#token={TOKEN}", wait_until="domcontentloaded")
        page.wait_for_timeout(100)
        page.locator("#settings-btn").click()
        expect(page.locator("#settings-modal")).to_be_visible(timeout=1500)
        page.locator("#system-prompt-input").fill("My draft")
        page.locator('.provider-card').filter(has=page.locator('input[value="openai"]')).click()
        expect(page.locator("#model-select")).to_have_value("gpt-4o-mini")
        page.locator("#close-settings").click()
        expect(page.locator("#settings-modal")).to_be_hidden()
        page.locator("#new-chat-btn").click()
        expect(page.locator("#chat-title")).to_have_text("Offline Chat")
        page.locator("#header-provider").select_option("gemini")
        expect(page.locator("#header-model")).to_have_value("gemini-3-flash-preview")
        for pending in held:
            pending.fulfill(json={
                "/api/config": config,
                "/api/models/ollama": {"models": ["stale-model"]},
                "/api/conversations": {"conversations": []},
                "/api/config/system-prompt": {"system_prompt": "Stale prompt"},
            }[blocked])
        page.wait_for_timeout(150)
        expect(page.locator("#header-provider")).to_have_value("gemini")
        expect(page.locator("#header-model")).to_have_value("gemini-3-flash-preview")
        expect(page.locator(".conversation-item")).to_have_count(1)
        expect(page.locator("#system-prompt-input")).to_have_value("My draft")
        page.locator("#settings-btn").click()
        page.locator(".modal-overlay").click(position={"x": 5, "y": 5})
        expect(page.locator("#settings-modal")).to_be_hidden()
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#toggle-sidebar").click()
        expect(page.locator("#sidebar")).to_have_class("sidebar open")
        page.locator("#settings-btn").click()
        page.locator("#close-settings").click()
        expect(page.locator("#settings-modal")).to_be_hidden()
        assert posts, "Provider changes were not saved"
        assert not errors, errors
        print(f"PASS blocked {blocked}: settings, provider, new chat, stale responses, mobile; errors={errors}")
    finally:
        print(f"Console/page errors ({blocked}): {errors}")
        context.close()


def run_agent_events(browser):
    """Tool cards and approval prompts must treat model output as inert text,
    and approval answers must go back over the WebSocket."""
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    sent = []
    conv = {"id": "offline-chat", "title": "Offline Chat", "messages": []}
    payload = "<img src=x onerror=window.__pwned=1>"
    api_tokens = []

    def route(request):
        url = request.request.url
        path = url.removeprefix("http://octopus.test")
        if not url.startswith("http://octopus.test/"):
            request.fulfill(status=200, body="")
        elif path == "/api/config":
            api_tokens.append(request.request.headers.get("x-octopus-token"))
            request.fulfill(json={"llm_provider": "ollama", "model": "llama3.2", "temperature": 0.7})
        elif path.startswith("/api/models/"):
            request.fulfill(json={"models": ["llama3.2"]})
        elif path == "/api/config/system-prompt":
            request.fulfill(json={"system_prompt": ""})
        elif path == "/api/conversations":
            request.fulfill(json=conv if request.request.method == "POST" else {"conversations": []})
        elif path == "/api/conversations/offline-chat":
            request.fulfill(json=conv)
        elif path in ("/", "/js/app.js", "/css/main.css") or path.startswith("/vendor/"):
            request.fulfill(path=str(ROOT / ("index.html" if path == "/" else path.lstrip("/"))))
        else:
            request.fulfill(status=404, body="")

    def on_ws(ws):
        def on_message(message):
            import json as _json
            data = _json.loads(message)
            sent.append(data)
            if data.get("type") == "approval_response":
                ws.send(_json.dumps({"type": "done", "content": ""}))
            elif data.get("content") == "again":
                # Same call id as the previous turn (Ollama-style ids repeat).
                ws.send(_json.dumps({"type": "tool_start", "tool": "file_operations", "id": "t1",
                                     "arguments": {"operation": "read", "path": "a"}}))
                ws.send(_json.dumps({"type": "tool_result", "id": "t1", "tool": "file_operations",
                                     "result": {"status": "blocked", "code": "approval_denied"}}))
                ws.send(_json.dumps({"type": "done", "content": ""}))
            elif data.get("content"):
                ws.send(_json.dumps({"type": "tool_start", "tool": "file_operations" + payload,
                                     "id": "t1", "arguments": {"operation": "write", "path": "a",
                                                               "content": payload}}))
                ws.send(_json.dumps({"type": "tool_result", "id": "t1", "tool": "file_operations",
                                     "result": {"status": "success", "message": payload}}))
                ws.send(_json.dumps({"type": "approval_request", "id": "ap1", "tool": "shell_execute",
                                     "risk": "sensitive", "arguments": {"command": payload}}))
        ws.on_message(on_message)

    context.route("**/*", route)
    context.route_web_socket("**/*", on_ws)
    try:
        page.goto(f"http://octopus.test/#token={TOKEN}", wait_until="domcontentloaded")
        page.locator("#new-chat-btn").click()
        expect(page.locator("#chat-title")).to_have_text("Offline Chat")
        assert TOKEN not in page.url, page.url               # fragment stripped from the address bar
        assert api_tokens and set(api_tokens) == {TOKEN}, api_tokens
        assert page.locator("#token-overlay").count() == 0
        page.locator("#message-input").fill("go")
        page.locator("#send-btn").click()
        expect(page.locator(".approval-card")).to_have_count(1, timeout=3000)
        page.wait_for_timeout(300)
        assert page.evaluate("window.__pwned") is None, "model-controlled HTML executed"
        assert page.locator(".tool-call img, .approval-card img").count() == 0
        expect(page.locator(".tool-args")).to_contain_text(payload)
        page.locator(".approval-deny").click()
        expect(page.locator(".approval-card")).to_contain_text("Denied")
        assert {"type": "approval_response", "id": "ap1", "approved": False} in sent, sent
        expect(page.locator("#send-btn")).to_be_visible(timeout=3000)
        page.locator("#message-input").fill("again")
        page.locator("#message-input").press("Enter")
        expect(page.locator(".tool-call")).to_have_count(2, timeout=3000)
        expect(page.locator(".tool-call .tool-status").nth(1)).to_have_text("Blocked")
        expect(page.locator(".tool-call .tool-status").nth(0)).to_have_text("Complete")
        assert not errors, errors
        print("PASS agent events: inert tool/approval rendering, approval response sent")
    finally:
        context.close()


def run_token_prompt(browser):
    """Without a token the UI asks for one; a pasted token is stored and used."""
    context = browser.new_context()
    page = context.new_page()
    seen = []

    def route(request):
        path = request.request.url.removeprefix("http://octopus.test")
        if path in ("/", "/js/app.js", "/css/main.css") or path.startswith("/vendor/"):
            request.fulfill(path=str(ROOT / ("index.html" if path == "/" else path.lstrip("/"))))
        elif path.startswith("/api/"):
            seen.append(request.request.headers.get("x-octopus-token"))
            ok = seen[-1] == TOKEN
            request.fulfill(status=200 if ok else 401,
                            json={"conversations": [], "system_prompt": "", "models": []} if ok else {"detail": "no"})
        else:
            request.fulfill(status=404, body="")

    context.route("**/*", route)
    try:
        page.goto("http://octopus.test/", wait_until="domcontentloaded")
        expect(page.locator("#token-overlay")).to_be_visible(timeout=3000)
        page.locator(".token-input").fill("bad")
        page.locator(".token-card button").click()
        expect(page.locator(".token-error")).not_to_be_empty()
        page.locator(".token-input").fill(TOKEN)
        page.locator(".token-card button").click()
        page.wait_for_load_state("domcontentloaded")
        expect(page.locator("#token-overlay")).to_have_count(0, timeout=3000)
        page.wait_for_timeout(300)
        assert seen[-1] == TOKEN, seen
        print("PASS token prompt: overlay without token, pasted token stored and sent")
    finally:
        context.close()


if __name__ == "__main__":
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get("CHROME_BIN") or shutil.which("google-chrome-stable"))
        try:
            for endpoint in ("/api/models/ollama", "/api/config", "/api/conversations", "/api/config/system-prompt"):
                run(browser, endpoint)
            run_agent_events(browser)
            run_token_prompt(browser)
        finally:
            browser.close()
