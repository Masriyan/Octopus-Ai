"""Wait for actual HTTP readiness without loading app config or model dependencies."""
import json
import os
import sys
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


def wait_ready(pid, timeout, url="http://127.0.0.1:8000/api/health"):
    deadline = time.monotonic() + timeout
    opener = build_opener(ProxyHandler({}))
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            raise RuntimeError("Backend exited before HTTP readiness. Check startup logs.") from None
        try:
            with opener.open(url, timeout=min(2, max(0.01, deadline - time.monotonic()))) as response:
                data = json.load(response)
                if response.status == 200 and isinstance(data, dict) and data.get("status") == "healthy" and data.get("agent", "").startswith("Octopus AI"):
                    return
        except (OSError, URLError, ValueError):
            pass
        time.sleep(min(0.5, max(0, deadline - time.monotonic())))
    raise RuntimeError("Backend HTTP readiness timed out. Check model/download logs or increase OCTOPUS_START_TIMEOUT.")


if __name__ == "__main__":
    try:
        wait_ready(int(sys.argv[1]), float(sys.argv[2]))
    except (RuntimeError, ValueError) as exc:
        sys.exit(str(exc))
