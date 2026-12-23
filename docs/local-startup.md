# Local Startup

Run `./start.sh` from the repository. Open the printed
**http://127.0.0.1:8000/#token=…** link only after the readiness message appears.
Every `/api/*` request and every WebSocket needs the session token from
`data/.session_token` (mode 0600, stable across restarts); only `/api/health`,
the page and its static assets are public. The token travels in the URL
fragment, which browsers never send to the server. The backend serves the frontend, API and
WebSocket on one origin; no frontend build or second server is required.
`frontend/dist/index.html`, if present, takes precedence over the source UI.

Startup waits up to 600 seconds for `/api/health` to return HTTP 200 with the
Octopus healthy response. Model initialization can still take time; this change
does not remove Hugging Face loading. Set `OCTOPUS_START_TIMEOUT=900` for a longer
wait. A busy port or failed backend is an error, not a successful launch. The
script cleans up only its own backend child and does not enable autoreload.

## Optional Legacy Frontend

An independently launched dev server on port 5500 remains supported; open it as
`http://127.0.0.1:5500/#token=<data/.session_token>` so it can call the API:

```sh
python3 -m http.server 5500 --bind 127.0.0.1 --directory frontend
```

Allowed origins are exactly `http://localhost:5500`,
`http://127.0.0.1:5500`, and `http://[::1]:5500`. The last requires an independently
IPv6-bound frontend server. The legacy UI connects to the IPv4 backend on 8000.
Private-network preflight permission is granted only after normal CORS validation.
Do not browse to `0.0.0.0`; it is a bind address, not an allowed frontend origin.

HTTP 400 OPTIONS logs alone do not identify the offending origin or headers.
Inspect the browser Network panel's OPTIONS request and response: origin,
requested method/headers, `Access-Control-Request-Private-Network`, and the
`Disallowed CORS ...` response. The installed Starlette can reject private-network
requests by default. This is a reproducible possibility, not proof that the
reported requests carried that header.

## Image Credentials

Image generation uses OpenAI DALL-E, regardless of the chat provider.
A missing key or a LapakVIP `lv-` key now fails before constructing an OpenAI
client. No automatic LapakVIP image routing is implemented.

Configure a genuine OpenAI key in Settings > OpenAI. Keep LapakVIP credentials in
Settings > LapakVIP / `LAPAKVIP_API_KEY`. Existing launching-shell environment
variables override `.env`; correct or unset a wrong `OPENAI_API_KEY` in that shell
before restarting. Never paste keys into issue reports or logs.

## Offline Verification

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 OPENAI_API_KEY= ANTHROPIC_API_KEY= GEMINI_API_KEY= LAPAKVIP_API_KEY= HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 venv/bin/pytest -q backend/tests
node --test backend/tests/frontend_regressions.cjs
venv/bin/python backend/tests/frontend_browser.py   # real Chrome (google-chrome-stable or CHROME_BIN)
bash -n start.sh
```

The pytest session fails if any test changes the real `data/` directory, and
tool-call audit entries from tests go to a temporary file (`OCTOPUS_AUDIT_LOG`).

HTTP tests isolate app config and the agent. JavaScript tests execute the actual
app script with DOM/fetch stubs; they do not replace a real-browser smoke test.
