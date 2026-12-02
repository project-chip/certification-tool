"""Is the TH backend reachable? Checked before anything else, so a stopped backend is one clear refusal and not a
dozen failing steps."""
import json
import time
from typing import Callable, Optional, Tuple

from .thcli import ThCli, enum_name


def _last_line(text: str, limit: int = 300) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return (lines[-1] if lines else "(no output)")[:limit]


def probe(th: ThCli) -> Tuple[Optional[str], str]:
    """(runner state, "") when the backend answers, else (None, why). Any state (idle, running, ...) means it is up;
    whether the engine is idle is checked later."""
    rc, out = th.run(["test-runner-status", "--json"], timeout=30)
    if rc != 0:
        return None, _last_line(out)
    start = out.find("{")
    if start >= 0:
        try:
            data = json.JSONDecoder().raw_decode(out[start:])[0]
        except ValueError:
            data = None
        if isinstance(data, dict) and data.get("state") is not None:
            return enum_name(data["state"]), ""
    return None, "th-cli answered, but without a test runner state: " + _last_line(out)


def wait_for_backend(th: ThCli, wait_s: int = 0, interval: int = 3, notify: Optional[Callable[[str], None]] = None,
                     sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time
                     ) -> Tuple[Optional[str], str]:
    """Probe once, and keep probing for up to `wait_s` seconds (a backend that was just restarted needs a while)."""
    deadline = clock() + wait_s
    state, why = probe(th)
    if state is None and wait_s > 0 and notify:
        notify(f"backend not reachable yet, waiting up to {wait_s}s ({why[:80]})")
    while state is None and clock() < deadline:
        sleep(min(interval, max(0.0, deadline - clock())))
        state, why = probe(th)
    return state, why


def doctor_summary(th: ThCli, lines: int = 18) -> str:
    """Output of `th-cli doctor` (read-only; it checks the API and the backend/frontend/db/proxy containers), or ''
    if it is not available."""
    rc, out = th.run(["doctor"], timeout=60)
    if rc in (124, 127) or not out.strip():
        return ""
    return "\n".join(out.strip().splitlines()[-lines:])
