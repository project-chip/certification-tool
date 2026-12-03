"""Release sanity harness for the Matter Test Harness (TH).

Runs on the TH host (needs th-cli, a running backend and the DUT apps in ~/apps). Standard library only.

    python3 scripts/sanity/run_sanity.py --version-label v2.17-beta1
    python3 scripts/sanity/run_sanity.py --dry-run     # coverage gate + read-only commands only
    python3 scripts/sanity/run_sanity.py --list-suites # suite/test ids to put in manifest.json
    python3 scripts/sanity/run_sanity.py --list        # what --only and --phase accept

What it does, in order:
  0. Pre-flight: delete sanity projects left behind by earlier sessions.
  1. CLI commands that need no test run, against a throwaway project.
  2. Coverage gate: every live suite must be in the manifest (or explicitly excluded).
  3. One test per suite, DUT started in a known state (fresh or reuse credentials).
  4. Custom YAML + Python tests: add, rescan, check, run, remove, rescan.
  5. test-run-execution commands, repeat of a previous run, abort of a running test.
  6. Report (Markdown + JSON) in sanity_reports/<run>/ and exit code: 0 = GO, 1 = NO-GO.

Design rules: a step is PASS only when it ran and matched its expectation. Anything not run is NOT_RUN
and makes the verdict NO-GO unless it is an explicit, reasoned exclusion. An unknown interactive prompt
fails the step; the harness never guesses an answer.
"""
import argparse
import datetime
import json
import os
import re
import sys
import traceback
from typing import List, Optional, Tuple

from . import console
from .console import LiveStatus, paint
from .backend import none_running, wait_for_backend, wait_for_containers
from .dut import DutError
from .lock import LockError, acquire_lock
from .versions import describe, label_matches, parse_versions
from .phases import abort, cli_commands, coverage, custom, executions, preclean, suites
from .report import write_report
from .results import FAIL, NOT_RUN
from .session import Session, StopRun

# (name for --phase, title, function) in execution order; the pre-flight cleanup runs before phase 1.
PHASES = [
    ("cli", "CLI commands", lambda s: cli_commands.run(s)),
    ("coverage", "Coverage gate", lambda s: coverage.run(s)),
    ("suites", "Test suites (one test per suite)", lambda s: suites.run(s)),
    ("custom", "Custom tests (YAML + Python)", lambda s: custom.run(s)),
    ("executions", "CLI commands on executions and runs", lambda s: (executions.run(s), abort.run(s))),
]
PHASE_NAMES = [n for n, _, _ in PHASES]


def resolve_only(entries: List[dict], tokens: List[str]) -> Tuple[set, List[str]]:
    """Suite entries chosen by --only. A token may be an entry id (`python-old-format`), a test id (`TC_ACE_1_2`, which
    selects every entry that runs it) or a suite name (`FirstAppSuite`); case does not matter. Entries that a chosen
    entry depends on are added, because they have to run first. Returns (entry ids, tokens that matched nothing)."""
    chosen, unknown = set(), []
    for tok in tokens:
        t = tok.strip().lower()
        hit = [e["id"] for e in entries if t in (e["id"].lower(), e["test"].lower(), e["suite"].lower())]
        if not hit:
            unknown.append(tok)
        chosen.update(hit)
    by_id = {e["id"]: e for e in entries}
    queue = list(chosen)
    while queue:
        dep = by_id[queue.pop()].get("depends_on")
        if dep and dep in by_id and dep not in chosen:
            chosen.add(dep)
            queue.append(dep)
    return chosen, unknown


def resolve_phases(names: List[str]) -> Tuple[List[str], List[str]]:
    """Phases chosen by --phase, in execution order, and the names that are not phases."""
    wanted = [n.strip().lower() for n in names if n.strip()]
    return [n for n in PHASE_NAMES if n in wanted], [n for n in wanted if n not in PHASE_NAMES]


def list_entries(manifest: dict) -> str:
    """What --only and --phase accept, for --list and the end of --help."""
    rows = [f"  {e['id']:<38} {e['test']:<14} {e['suite']}" + (f"   (needs {e['depends_on']})" if e.get("depends_on") else "")
            for e in manifest.get("suites", [])]
    return ("--only takes any of these, comma separated: the id in the first column, the test, or the suite name\n"
            "(a suite name or a test shared by several entries selects all of them)\n\n"
            f"  {'ID':<38} {'TEST':<14} SUITE\n" + "\n".join(rows) +
            f"\n\n--phase takes: {', '.join(PHASE_NAMES)}  (comma separated; 'executions' also needs 'suites')")


def confirm_start(existing: Optional[List[Tuple[int, str]]] = None) -> bool:
    """Ask the operator to close the TH UI and wait for confirmation. The TH sends every test prompt to all
    connected web clients, so an open UI can answer or disturb the prompts the harness answers over the CLI."""
    print(f"\n{console.rule(72)}")
    print(paint(" Before starting", "bold", "yellow"))
    print(f"  {paint('1.', 'bold')} Close the TH web UI (every browser tab). The TH sends test prompts to all")
    print("     connected clients, so a click in the UI can answer or disturb a prompt.")
    print(f"  {paint('2.', 'bold')} Do not start other test runs. The harness uses the test engine exclusively.")
    if existing:
        print(f"  {paint('3.', 'bold')} {paint('These running DUT apps will be stopped (--kill-existing) and not restored:', 'yellow')}")
        for pid, cmd in existing:
            print(f"       pid {pid}: {cmd[:90]}")
    else:
        print(f"  {paint('3.', 'bold')} No DUT app is running. The harness starts its own and stops it at the end.")
    print(console.rule(72))
    try:
        answer = input(paint(" Press Enter once the UI is closed to continue, or type n to cancel: ", "bold")).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer in ("", "y", "yes", "c", "continue")


def build_parser(default_manifest: str) -> argparse.ArgumentParser:
    epilog = "Examples:\n" + "\n".join((
        "  run_sanity.py --version-label v2.17-beta1            the full run (about 10 min), the release verdict",
        "  run_sanity.py --only TC_ACE_1_2                      one test, by test id",
        "  run_sanity.py --only FirstAppSuite,yaml-manual       a suite name and an entry id",
        "  run_sanity.py --phase cli                            only the CLI commands",
        "  run_sanity.py --phase suites,custom --only yaml-chip-tool",
        "  run_sanity.py --dry-run                              validate the manifest, runs no test"))
    try:
        with open(default_manifest) as f:
            epilog += "\n\n" + list_entries(json.load(f))
    except (OSError, ValueError, KeyError):
        pass
    ap = argparse.ArgumentParser(description=__doc__, epilog=epilog, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", default=default_manifest)
    ap.add_argument("--out-dir", default="sanity_reports")
    ap.add_argument("--dry-run", action="store_true", help="coverage gate and read-only CLI commands only")
    ap.add_argument("--version-label", default="", help="TH version string for the report header and the run folder name")
    ap.add_argument("--yes", action="store_true", help="skip the 'close the TH UI' confirmation (unattended runs)")
    ap.add_argument("--kill-existing", action="store_true",
                    help="stop a DUT app (e.g. chip-all-clusters-app) that is already running instead of refusing to start")
    ap.add_argument("--only", default="", metavar="NAME[,NAME...]",
                    help="focused run: only these suite entries, given by entry id, test id or suite name (see --list); the "
                         "entries they depend on are added. Alone it runs the suites phase only. NOT a release verdict")
    ap.add_argument("--phase", default="", metavar="PHASE[,PHASE...]",
                    help=f"focused run: only these phases ({', '.join(PHASE_NAMES)}). Combine with --only to limit the suites "
                         "phase. 'executions' operates on a run that passed in this same run, so it needs 'suites'. "
                         "NOT a release verdict")
    ap.add_argument("--list", action="store_true", help="print what --only and --phase accept and exit (needs no backend)")
    ap.add_argument("--keep-project", choices=["auto", "always", "never"], default="auto",
                    help="keep the throwaway project after the run so failing commands can be re-run against it "
                         "(auto = only when the run did not end GO; the next run's pre-flight deletes it)")
    ap.add_argument("--wait-backend", type=int, default=0, metavar="SECONDS",
                    help="keep checking for up to this long when the TH containers are not up yet (e.g. just started); "
                         "default 0 = refuse at once")
    ap.add_argument("--live", choices=["auto", "always", "never"], default="auto",
                    help="live status line (elapsed, phase, counts, current step) at the bottom of the terminal; auto = only "
                         "on a real terminal, never when the CI variable is set or output is piped")
    ap.add_argument("--no-preclean", action="store_true", help="do not delete leftover sanity projects from earlier sessions")
    ap.add_argument("--color", choices=["auto", "always", "never"], default="auto",
                    help="colored output (auto = only on a terminal and when NO_COLOR is not set)")
    ap.add_argument("--list-suites", action="store_true", help="print live suites (public_id, size, sample tests) and exit")
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    default_manifest = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "manifest.json")
    a = build_parser(default_manifest).parse_args(argv)
    console.set_color(a.color)
    with open(a.manifest) as f:
        manifest = json.load(f)
    label = re.sub(r"[^A-Za-z0-9._+-]+", "-", a.version_label).strip("-")
    run_dir = os.path.join(a.out_dir, "sanity_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S") + (f"_{label}" if label else ""))
    s = Session(manifest, os.path.dirname(os.path.abspath(a.manifest)), run_dir, a.dry_run)

    if a.list:
        print(list_entries(manifest))
        return 0
    if a.only:
        chosen, unknown = resolve_only(manifest["suites"], a.only.split(","))
        if unknown:
            print(f" Nothing matches --only {', '.join(unknown)}.\n\n{list_entries(manifest)}", file=sys.stderr)
            return 2
        s.only = chosen
    if a.phase:
        s.phases, unknown = resolve_phases(a.phase.split(","))
        if unknown or not s.phases:
            print(f" Not a phase: {', '.join(unknown) or a.phase}. Phases: {', '.join(PHASE_NAMES)}", file=sys.stderr)
            return 2
        if "executions" in s.phases and "suites" not in s.phases:
            print(" --phase executions operates on a test run that passed in this same run, so it needs 'suites' too "
                  "(use --only to run just one suite entry).", file=sys.stderr)
            return 2
    elif s.only is not None:
        s.phases = ["suites"]  # --only alone: just the chosen suite entries

    # Every step talks to the TH through th-cli. With the containers down they would all fail one by one, so ask
    # Docker first. (That the API answers is itself tested in phase 1, with `th-cli test-runner-status`.)
    containers = wait_for_containers(a.wait_backend, notify=console.note)
    if containers.usable and containers.problems:
        print(paint(" The TH is not running, so nothing was started.", "bold", "yellow"), file=sys.stderr)
        if not none_running(containers.rows):  # only some containers are down: say which, it is what to fix
            for problem in containers.problems:
                print(f"   - {problem}", file=sys.stderr)
        print(" Start it with ./scripts/start.sh", file=sys.stderr)
        return 2
    if not containers.usable:
        # Docker cannot be queried (not installed, or this user may not use it): ask the API once instead.
        print(paint(f" Cannot check the containers with `docker ps` ({containers.detail}); asking the API instead.", "yellow"))
        state, why = wait_for_backend(s.th, a.wait_backend, notify=console.note)
        if state is None:
            print(paint(" The TH backend is not reachable, so nothing was started.", "bold", "yellow"), file=sys.stderr)
            print(f"   th-cli said: {why}\n\n Start it with ./scripts/start.sh. If it was just started, rerun with\n"
                  " --wait-backend 120. Nothing was changed.", file=sys.stderr)
            return 2

    if a.list_suites:
        if not coverage.load_live(s):
            print(s.results.steps[-1]["detail"])
            return 1
        for sid, tests in sorted(s.live.items()):
            print(f"{sid!r}: {len(tests)} tests, e.g. {sorted(tests)[:3]}")
        return 0

    # Two runs at once would share the engine and the DUT and delete each other's projects.
    if not a.dry_run:
        try:
            s.lock = acquire_lock()
        except LockError as e:
            print(f" {e}. Nothing was changed.", file=sys.stderr)
            return 2

    # A DUT app that is already running would be killed on the first test. Never do that silently.
    try:
        existing = [] if a.dry_run else s.dut.find_running()
    except DutError as e:
        print(f" {e}\n Cannot tell whether a DUT app is already running, so nothing was started.", file=sys.stderr)
        return 2
    if existing and not a.kill_existing:
        print(paint(" A DUT app is already running; the harness would have to kill it:", "bold", "yellow"), file=sys.stderr)
        for pid, cmd in existing:
            print(f"   pid {pid}: {cmd[:100]}", file=sys.stderr)
        print(" Stop it yourself, or rerun with --kill-existing to let the harness stop it (it is not restored).\n"
              " Nothing was changed.", file=sys.stderr)
        return 2

    # The final cleanup aborts whatever test is running. That must only ever be a run of this harness, so start only
    # when the test engine is idle (a test someone else started would be cancelled at the end).
    if not a.dry_run:
        state = s.th.runner_state()
        if state not in (None, "idle"):  # None: unreadable; phase 1 reports that, it is not a reason to refuse here
            print(paint(f" The test engine is not idle (state: {state}), so nothing was started.", "bold", "yellow"), file=sys.stderr)
            print(" A test run is in progress or loading. Wait for it to finish, or stop it with `th-cli abort-testing`;\n"
                  " the harness would cancel it at the end of its own run. Nothing was changed.", file=sys.stderr)
            return 2

    # Dry run only reads, so an open UI cannot interfere and no confirmation is needed.
    if not a.dry_run and not a.yes:
        if not sys.stdin.isatty():
            print("Not running in a terminal, so the 'close the TH UI' confirmation cannot be asked. "
                  "Close the UI yourself and pass --yes.", file=sys.stderr)
            return 2
        if not confirm_start(existing):
            print(paint("Cancelled. Nothing was changed.", "yellow"))
            return 2

    # The TH under test, as the TH itself reports it. A label is only a name; it must not claim another version.
    version_rc, version_out = s.th.run(["--version"])
    s.versions = parse_versions(version_out)
    version = a.version_label or s.versions.get("th", "unknown")
    print(f"\n TH under test: {paint(describe(s.versions), 'bold')}" + (f"   (label: {a.version_label})" if a.version_label else ""))
    live = None
    if a.live == "always" or (a.live == "auto" and sys.stdout.isatty() and os.environ.get("TERM") != "dumb"
                              and not os.environ.get("CI")):
        live = LiveStatus(s.results.status_line)
        live.start()
    try:
        if existing:
            preclean.stop_existing_dut(s, existing)
        if version_rc != 0 or "th" not in s.versions:
            # without the TH's own version nothing can say which build this report is about
            s.record("th-version-readable", "harness", FAIL,
                     f"`th-cli --version` {'failed (rc=' + str(version_rc) + ')' if version_rc != 0 else 'did not report the TH version'}; "
                     "the TH under test is unknown" + (f" and the label {a.version_label!r} cannot be verified" if a.version_label else "")
                     + f"\n{version_out.strip()[-300:]}")
        elif a.version_label and not label_matches(a.version_label, s.versions["th"]):
            s.record("th-version-matches-label", "harness", FAIL,
                     f"the label says {a.version_label!r} but the TH under test reports {s.versions['th']!r}. "
                     "Either the label is wrong or the wrong TH build is deployed; this report would be mislabelled")
        if not a.no_preclean:
            preclean.preclean(s)
        phases = [(t, f) for name, t, f in PHASES if s.phases is None or name in s.phases]
        if s.phases is not None and "cli" not in s.phases and not a.dry_run:
            cli_commands.create_project(s)  # the phase that makes the throwaway project is not running; the others need it
            if s.project_id is None:
                phases = []
        for n, (title, fn) in enumerate(phases, 1):
            s.results.phase(n, title, len(phases))
            fn(s)
            s.results.end_phase()
    except StopRun as stop:
        s.results.end_phase()
        s.record("remaining-steps-not-run", "harness", NOT_RUN, str(stop))
    except KeyboardInterrupt:
        s.record("interrupted", "harness", FAIL, "interrupted by user")
    except Exception as e:  # a phase crashed (e.g. a custom folder that cannot be written): keep what was collected
        s.results.end_phase()
        s.record("harness-exception", "harness", FAIL,
                 f"{type(e).__name__}: {e}\n" + "".join(traceback.format_exc().splitlines(True)[-6:]))
    finally:
        try:
            if not a.dry_run:  # dry run must never kill a DUT app the user is running
                try:
                    preclean.final_cleanup(s, keep=a.keep_project)
                except KeyboardInterrupt:
                    print("cleanup interrupted; writing report anyway", flush=True)
                except Exception as e:  # cleanup problems must not cost the report either
                    s.record("cleanup-failed", "harness", FAIL, f"{type(e).__name__}: {e}")
        finally:
            if live:
                live.stop()  # restore the terminal before the summary is printed
    return write_report(s, version)
