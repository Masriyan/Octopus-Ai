#!/bin/bash
# ═══════════════════════════════════════════════════════
# 🐙 Octopus AI — Start Script
# Launches the backend with same-origin frontend serving
# ═══════════════════════════════════════════════════════

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

echo ""
echo "  🐙  Octopus AI — Starting..."
echo "  ═══════════════════════════════"
echo ""

# ── Check Python ──────────────────────────────────────
if ! command -v python3 &> /dev/null; then
    echo "  ❌ Python 3 is required but not installed."
    exit 1
fi

# ── Setup virtual environment if needed ───────────────
# Heavy deps (torch via sentence-transformers, ~6 GB with CUDA wheels) are often
# already installed system-wide. Set OCTOPUS_USE_SYSTEM_SITE_PACKAGES=1 to reuse
# them instead of downloading a second copy into the venv.
if [ ! -d "venv" ]; then
    if [ "$OCTOPUS_USE_SYSTEM_SITE_PACKAGES" = "1" ]; then
        echo "  📦 Creating virtual environment (reusing system packages)..."
        "${OCTOPUS_PYTHON:-python3}" -m venv --system-site-packages venv
    else
        echo "  📦 Creating virtual environment..."
        echo "     Tip: OCTOPUS_USE_SYSTEM_SITE_PACKAGES=1 reuses system packages"
        echo "     and skips multi-GB torch/CUDA downloads."
        "${OCTOPUS_PYTHON:-python3}" -m venv venv
    fi
fi

# ── Repair a venv whose interpreter vanished ─────────
# An OS upgrade (e.g. Fedora 3.14 -> 3.15) can remove the Python the venv was
# built with; venv/bin/python3 then points at a different version that cannot
# import the installed packages. Re-link it to a matching interpreter instead of
# re-downloading gigabytes of wheels for the wrong version.
venv_minor="$(sed -n 's/^version *= *\([0-9]*\.[0-9]*\).*/\1/p' venv/pyvenv.cfg 2>/dev/null)"
if [ -n "$venv_minor" ] && ! venv/bin/python -c "import sys; sys.exit(0 if '%d.%d' % sys.version_info[:2] == '$venv_minor' else 1)" 2>/dev/null; then
    echo "  🔧 venv was built for Python $venv_minor but that interpreter is gone; repairing..."
    match=""
    for cand in "$OCTOPUS_PYTHON" "python$venv_minor" "$HOME/.local/bin/python$venv_minor" \
                "$(command -v uv >/dev/null 2>&1 && uv python find "$venv_minor" 2>/dev/null)"; do
        [ -n "$cand" ] || continue
        cand_path="$(command -v "$cand" 2>/dev/null || true)"
        [ -n "$cand_path" ] || continue
        if "$cand_path" -c "import sys; sys.exit(0 if '%d.%d' % sys.version_info[:2] == '$venv_minor' else 1)" 2>/dev/null; then
            match="$cand_path"; break
        fi
    done
    if [ -z "$match" ]; then
        echo "  ❌ No Python $venv_minor found. Install it (e.g. 'uv python install $venv_minor'),"
        echo "     set OCTOPUS_PYTHON=/path/to/python$venv_minor, or delete venv/ to rebuild it."
        exit 1
    fi
    ln -sfn "$match" venv/bin/python3
    "$match" -m venv --upgrade venv
    echo "  ✅ venv now uses $match"
fi

source venv/bin/activate

# ── Install dependencies ─────────────────────────────
# Skip reinstalling when requirements have not changed since the last run, and
# keep pip's progress visible so a long download never looks like a hang.
REQ_FILE="backend/requirements.txt"
STAMP="venv/.requirements.sha256"
# The stamp covers the interpreter version too: an OS Python upgrade (e.g.
# 3.14 -> 3.15) silently repoints venv/bin/python3, leaving packages built for
# the old version unimportable even though requirements.txt is unchanged.
PY_VERSION="$(python -c 'import sys; print(sys.version.split()[0])')"
REQ_HASH="$(sha256sum "$REQ_FILE" | cut -d' ' -f1)-py$PY_VERSION"

if [ -f "$STAMP" ] && [ "$(cat "$STAMP")" = "$REQ_HASH" ] \
    && python -c 'import fastapi, uvicorn, openai' 2>/dev/null; then
    echo "  ✅ Dependencies already up to date (skipping install)"
else
    echo "  📦 Installing Python dependencies..."
    echo "     First run downloads several hundred MB (or several GB if torch is"
    echo "     not reused). This can take a while — progress is shown below."
    echo ""
    pip install --progress-bar on -r "$REQ_FILE"
    echo "$REQ_HASH" > "$STAMP"
fi

# ── Copy .env if not exists ───────────────────────────
if [ ! -f ".env" ]; then
    cp .env.example .env
    echo "  📝 Created .env file — please add your API keys!"
fi

# ── Start Backend ─────────────────────────────────────
echo "  Starting Octopus AI on http://127.0.0.1:8000"
# Fail before launch if another process owns the port; never stop that process.
python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 8000)); s.close()'
python3 -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000 &
BACKEND_PID=$!
cleanup() {
    kill "$BACKEND_PID" 2>/dev/null || true
    wait "$BACKEND_PID" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

echo "  Waiting for HTTP readiness (model initialization may take several minutes)..."
python3 backend/wait_ready.py "$BACKEND_PID" "${OCTOPUS_START_TIMEOUT:-600}"
kill -0 "$BACKEND_PID"

echo ""
echo "  ═══════════════════════════════════════════════"
echo "  🐙 Octopus AI is running!"
echo "  "
# The UI needs the per-installation session token (data/.session_token, 0600).
# It goes in the URL fragment, which browsers never send to the server.
SESSION_TOKEN="${OCTOPUS_SESSION_TOKEN:-$(cat data/.session_token 2>/dev/null)}"
echo "  Open this link (contains your private session token):"
echo "  http://127.0.0.1:8000/#token=$SESSION_TOKEN"
echo "  "
echo "  API:      http://127.0.0.1:8000  (header X-Octopus-Token)"
echo "  API Docs: http://127.0.0.1:8000/docs"
echo "  "
echo "  Press Ctrl+C to stop all services"
echo "  ═══════════════════════════════════════════════"
echo ""

wait "$BACKEND_PID"
