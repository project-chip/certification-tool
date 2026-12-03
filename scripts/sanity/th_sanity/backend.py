"""Are the TH containers running? Checked with `docker ps` before anything else, so a stopped backend is one clear
refusal that names the container, and not a dozen failing steps.

This looks at the containers, not at the API: `th-cli test-runner-status` and `th-cli doctor` are *tests* of the
harness run (phase 1), recorded in the report. If Docker itself cannot be queried (not installed, no permission for
the socket) the check falls back to asking the API once, and says so.
"""
import json
import re
import subprocess
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from .thcli import ThCli, enum_name

# th-cli reaches the backend through the proxy, and the backend needs its database. The frontend is not needed
# (and the UI is supposed to be closed anyway).
REQUIRED_SERVICES = ("proxy", "db", "backend")
FORMAT = '{{.Names}}\t{{.Status}}\t{{.Label "com.docker.compose.service"}}'


@dataclass
class Containers:
    usable: bool                      # False when `docker ps` itself could not be run
    problems: List[str] = field(default_factory=list)
    rows: List[Dict[str, str]] = field(default_factory=list)
    detail: str = ""                  # why docker was not usable


def _last_line(text: str, limit: int = 300) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return (lines[-1] if lines else "(no output)")[:limit]


def parse_docker_ps(text: str) -> List[Dict[str, str]]:
    rows = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0].strip():
            rows.append({"name": parts[0].strip(), "status": parts[1].strip(),
                         "service": parts[2].strip() if len(parts) > 2 else ""})
    return rows


def read_containers(run: Callable = subprocess.run) -> Tuple[Optional[List[Dict[str, str]]], str]:
    """(rows, "") from `docker ps -a`, or (None, why) when docker cannot be queried. `-a` so that a crashed container
    shows up as 'Exited (1) ...' instead of simply being absent."""
    try:
        done = run(["docker", "ps", "-a", "--format", FORMAT], capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        return None, "docker is not installed or not on PATH"
    except subprocess.TimeoutExpired:
        return None, "docker ps timed out"
    except OSError as e:
        return None, str(e)
    if done.returncode != 0:
        return None, _last_line(done.stderr or done.stdout)
    return parse_docker_ps(done.stdout), ""


def _matches(row: Dict[str, str], service: str) -> bool:
    # compose labels every container with its service; the name pattern covers containers started some other way
    return row["service"] == service or bool(re.search(rf"(^|[-_]){re.escape(service)}[-_]\d+$", row["name"]))


def check_services(rows: List[Dict[str, str]], required=REQUIRED_SERVICES) -> List[str]:
    """What is wrong with the required services; an empty list means they are all up."""
    problems = []
    for service in required:
        found = [r for r in rows if _matches(r, service)]
        if not found:
            problems.append(f"{service}: no such container (was the TH started? ./scripts/start.sh)")
            continue
        best = next((r for r in found if r["status"].startswith("Up")), found[0])
        status = best["status"]
        if not status.startswith("Up"):
            problems.append(f"{service}: not running ({best['name']}: {status})")
        elif "unhealthy" in status:
            problems.append(f"{service}: unhealthy ({best['name']}: {status})")
        elif "health: starting" in status:
            problems.append(f"{service}: still starting ({best['name']}: {status})")
    return problems


def none_running(rows: List[Dict[str, str]], required=REQUIRED_SERVICES) -> bool:
    """True when not one of the required services has a running container, i.e. the TH is simply not started."""
    return not any(r["status"].startswith("Up") and _matches(r, s) for r in rows for s in required)


def check_containers(reader: Callable = read_containers) -> Containers:
    rows, why = reader()
    if rows is None:
        return Containers(usable=False, detail=why)
    return Containers(usable=True, problems=check_services(rows), rows=rows)


def wait_for_containers(wait_s: int = 0, interval: int = 3, notify: Optional[Callable[[str], None]] = None,
                        reader: Callable = read_containers, sleep: Callable[[float], None] = time.sleep,
                        clock: Callable[[], float] = time.time) -> Containers:
    """Check once, and keep checking for up to `wait_s` seconds (containers that were just started need a while)."""
    deadline = clock() + wait_s
    result = check_containers(reader)
    if result.usable and result.problems and wait_s > 0 and notify:
        notify(f"waiting up to {wait_s}s for the TH containers ({result.problems[0]})")
    while result.usable and result.problems and clock() < deadline:
        sleep(min(interval, max(0.0, deadline - clock())))
        result = check_containers(reader)
    return result


# ---- fallback when docker cannot be queried: ask the API once
def probe(th: ThCli) -> Tuple[Optional[str], str]:
    """(runner state, "") when the backend answers, else (None, why). Any state (idle, running, ...) means it is up."""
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
    deadline = clock() + wait_s
    state, why = probe(th)
    if state is None and wait_s > 0 and notify:
        notify(f"backend not reachable yet, waiting up to {wait_s}s ({why[:80]})")
    while state is None and clock() < deadline:
        sleep(min(interval, max(0.0, deadline - clock())))
        state, why = probe(th)
    return state, why
