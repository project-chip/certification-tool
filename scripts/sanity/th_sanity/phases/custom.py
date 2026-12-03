"""Phase 4: side-loaded tests. Copy SDK tests into the custom folders, rescan once, check each shows up in its
'<suite>-custom' suite, run the ones that can run, remove them, rescan once more."""
import os
import re
import shutil
from typing import Dict, List, Optional, Tuple

from ..results import FAIL, NOT_RUN, PASS
from ..runtest import run_test
from ..session import CLI_OUTPUT, Session
from . import coverage


def find_custom(live: Dict[str, set], base: str, suite: Optional[str] = None) -> Optional[Tuple[str, str]]:
    """(suite, test id) of a side-loaded variant of `base`. Python overrides get a '-custom' id suffix;
    custom YAML tests land in a '<suite>-custom' suite, possibly with the same id as the SDK test."""
    norm = lambda t: re.sub(r"[^a-z0-9]", "", t.lower())  # noqa: E731
    for sname, tests in live.items():
        if suite is not None and sname != suite:
            continue
        for t in tests:
            if norm(base) in norm(t) and ("custom" in t.lower() or sname.lower().endswith("-custom")):
                return sname, t
    return None


def run(s: Session) -> None:
    g = "custom"
    fixtures = s.custom_fixtures()
    s.results.progress = "custom tests"
    if s.dry_run:
        for f in fixtures:
            s.record(f"custom-{f['id']}", g, NOT_RUN, "dry-run")
        return
    placed: List[Tuple[dict, str]] = []
    try:
        for f in fixtures:
            src = f["src"].format(th_root=s.th_root)
            dest_dir = f["dest_dir"].format(th_root=s.th_root)
            dest = os.path.join(dest_dir, os.path.basename(src))
            if os.path.exists(dest):
                s.record(f"custom-{f['id']}", g, NOT_RUN, f"{dest} already exists; refusing to overwrite or delete a user file")
            elif not os.path.isfile(src):
                s.record(f"custom-{f['id']}", g, FAIL, f"fixture source missing: {src}")
            elif not os.path.isdir(dest_dir):
                s.record(f"custom-{f['id']}", g, FAIL, f"custom folder missing: {dest_dir}")
            else:
                shutil.copyfile(src, dest)
                placed.append((f, dest))
        if not placed:
            return
        _record_placement(s, g, placed)
        s.cli_step("custom-rescan-add", g, ["rescan-tests"], timeout=180)
        rescan_file = os.path.join(s.step_dir(g, "custom-rescan-add"), CLI_OUTPUT)
        coverage.load_live(s)
        for f, _ in placed:
            _check_one(s, f, rescan_file)
    finally:
        for _, dest in placed:
            if os.path.exists(dest):
                os.remove(dest)
        if placed:
            s.cli_step("custom-rescan-remove", g, ["rescan-tests"], timeout=180)
            fresh = coverage.load_live(s)  # False: the old listing is kept, and it proves nothing about the removal
            for f, _ in placed:
                left = find_custom(s.live, f["test"], f.get("expect_suite")) if fresh else None
                if not fresh:
                    s.record(f"custom-{f['id']}-removed", g, FAIL,
                             "UNVERIFIED: the suite list could not be refreshed after the removal + rescan")
                    continue
                s.record(f"custom-{f['id']}-removed", g, PASS if not left else FAIL,
                         "custom variant gone after removal + rescan" if not left else f"{left[1]} STILL listed after removal + rescan")


def _record_placement(s: Session, g: str, placed: List[Tuple[dict, str]]) -> None:
    """Evidence that the fixtures really are in the custom folders when the rescan runs. They are removed again at
    the end, so afterwards the folders are empty and nothing else shows they were ever there."""
    lines, ok = [], True
    for f, dest in placed:
        size, want = os.path.getsize(dest) if os.path.isfile(dest) else -1, os.path.getsize(f["src"].format(th_root=s.th_root))
        ok &= size == want
        lines.append(f"{f['id']}: {dest} ({size} bytes{'' if size == want else f', expected {want}'})")
    s.record("custom-placed", g, PASS if ok else FAIL, f"{len(placed)} fixture file(s) in the custom folders before the rescan\n" + "\n".join(lines))


def _check_one(s: Session, f: dict, rescan_file: str) -> None:
    g, sid, want = "custom", f["id"], f.get("expect_suite")
    hit = find_custom(s.live, f["test"], want)
    if not hit:
        elsewhere = find_custom(s.live, f["test"])
        where = f"found in a different suite {elsewhere[0]!r}" if elsewhere else "not listed in any custom suite"
        note = ""
        folder = f["dest_dir"].format(th_root=s.th_root)
        if f.get("kind", "") == "yaml" or str(f["src"]).endswith((".yaml", ".yml")):
            note = ("\nThe file is in the custom folder (see custom-placed). By the backend code, `rescan-tests` re-reads the custom "
                    "PYTHON folder only: the custom YAML collection is built once, when the backend starts "
                    "(support/yaml_tests/__init__.py), so a YAML file needs a backend restart to be loaded.")
        try:
            listing = f"\ncustom folder when the rescan ran: {sorted(os.listdir(folder))}"
        except OSError:
            listing = ""
        s.record(f"custom-{sid}-visible", g, FAIL, f"{f['test']} expected in {want!r}: {where}{note}{listing}\nfull rescan output: {rescan_file}")
        return
    s.record(f"custom-{sid}-visible", g, PASS, f"{hit[1]} in suite {hit[0]!r}")
    if f.get("run") is False:
        s.record(f"custom-{sid}-run", g, NOT_RUN, f.get("run_note", "not run by design"), by_design=True)
    elif "custom" not in hit[1].lower():
        # Same id as the SDK test: `th-cli run-tests -t <id>` cannot say which one to run, so a
        # PASS here could silently be the SDK test. Refuse rather than report a false pass.
        s.record(f"custom-{sid}-run", g, NOT_RUN,
                 f"custom id {hit[1]!r} is identical to the SDK test id; th-cli cannot select the custom variant unambiguously")
    else:
        s.results.progress = f"custom {sid}"
        eid = run_test(s, f"custom-{sid}-run", g, hit[1], f.get("expect", "pass"), f.get("prompt_answers", []),
                       f.get("dut"), "fresh", text_answers=f.get("text_answers"), test_args=f.get("test_args"),
                       pics_folder=s.abs_path(f.get("pics_folder")), actions=f.get("controller_actions"))
        if eid:
            s.exec_ids[f"custom-{sid}"] = eid
