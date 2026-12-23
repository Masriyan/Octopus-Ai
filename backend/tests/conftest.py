import os
import sys
from pathlib import Path

import pytest

# Add the backend directory to the Python path for testing
backend_dir = Path(__file__).parent.parent
sys.path.insert(0, str(backend_dir))

# A fixed API session token, so importing main.py never creates or reads the
# real data/.session_token. Clients in tests send it as X-Octopus-Token.
TEST_SESSION_TOKEN = "test-session-token-0123456789abcdef"
os.environ["OCTOPUS_SESSION_TOKEN"] = TEST_SESSION_TOKEN

# Keep the audit trail of test tool calls out of the real data/logs.
import tempfile as _tempfile
os.environ["OCTOPUS_AUDIT_LOG"] = os.path.join(_tempfile.mkdtemp(prefix="octopus-audit-"), "audit.jsonl")


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "network: requires outbound internet access and an installed Playwright browser",
    )


def pytest_collection_modifyitems(config, items):
    """Keep the default suite offline and deterministic.

    Network tests hit real third-party sites and need `playwright install`, so
    they fail for reasons unrelated to the code under test. Opt in explicitly
    with OCTOPUS_RUN_NETWORK_TESTS=1.
    """
    if os.environ.get("OCTOPUS_RUN_NETWORK_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="Set OCTOPUS_RUN_NETWORK_TESTS=1 to run network tests")
    for item in items:
        if "network" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _isolated_workspace(tmp_path, monkeypatch):
    """Point the sandboxed File/Shell workspace at each test's tmp_path so the
    workspace jail allows the test's temp files."""
    monkeypatch.setenv("OCTOPUS_WORKSPACE_DIR", str(tmp_path))
    yield


# ── Guard: the suite must never touch the developer's real data/ ──────────

_REAL_DATA = backend_dir.parent / "data"


def _snapshot(root: Path) -> dict:
    snap = {}
    if root.is_dir():
        for p in root.rglob("*"):
            try:
                st = p.stat()
            except OSError:
                continue
            snap[str(p.relative_to(root))] = (st.st_size, st.st_mtime_ns) if p.is_file() else None
    return snap


@pytest.fixture(scope="session", autouse=True)
def real_data_dir_untouched():
    before = _snapshot(_REAL_DATA)
    yield
    after = _snapshot(_REAL_DATA)
    changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    assert not changed, f"tests modified the real data directory: {changed[:10]}"
