"""Run one test case through `th-cli run-tests` and record the outcome as a step."""
import json
import os
import re
import shutil
import time
from typing import Dict, List, Optional

from . import console
from .digest import failure_digest
from .results import FAIL, PASS
from .session import Session, shell_join


def merge_repeated_flags(args: List[str]) -> List[str]:
    """['--int-arg','A:1','--int-arg','B:2'] -> ['--int-arg','A:1 B:2'].

    th-cli keeps one value per inline flag, so a repeated `--int-arg` silently drops all but the last one (observed:
    three PIXIT values passed, one reached the test). The TH expects several values as one space-separated argument,
    the same format as the `int-arg` entries of a --tc-params-file."""
    merged: dict = {}
    for i, a in enumerate(args):
        if a.startswith("-"):
            merged.setdefault(a, [])
            if i + 1 < len(args) and not args[i + 1].startswith("-"):
                merged[a].append(args[i + 1])
    out: List[str] = []
    for flag, values in merged.items():
        out += [flag] + ([" ".join(values)] if values else [])
    return out


def expected_inline_params(args: List[str]) -> Dict[str, str]:
    """What th-cli's inline-argument parser should end up with for these arguments: one value per flag."""
    params: Dict[str, str] = {}
    i = 0
    while i < len(args):
        if args[i].startswith("-"):
            name = args[i].lstrip("-")
            if i + 1 < len(args) and not args[i + 1].startswith("-"):
                params[name] = args[i + 1]
                i += 2
                continue
            params[name] = ""
        i += 1
    return params


def echoed_inline_params(output: str) -> Optional[Dict[str, str]]:
    """The inline parameters th-cli says it passed on ('Extra SDK Test Parameters (Execution Only): {...}'),
    or None when the output has no such block (nothing to compare against)."""
    m = re.search(r"Extra SDK Test Parameters \(Execution Only\):\s*(\{.*?^\})", output, re.S | re.M)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except ValueError:
        return None


def missing_inline_params(sent: Dict[str, str], echoed: Dict[str, str]) -> Dict[str, str]:
    """Parameters that were sent but are absent or different in what th-cli echoed."""
    return {k: v for k, v in sent.items() if echoed.get(k) != v}


def run_test(s: Session, sid: str, group: str, test: str, expect: str, answers: List[dict], dut: Optional[str],
             dut_start: str, config: Optional[str] = None, timeout: Optional[int] = None,
             text_answers: Optional[List[dict]] = None, test_args: Optional[List[str]] = None,
             pics_folder: Optional[str] = None, actions: Optional[List[dict]] = None) -> Optional[int]:
    """Start the DUT (if the test needs one), run `test`, record PASS/FAIL, return the new execution id.

    A step passes only when th-cli finished by itself and the outcome (pass/fail) equals `expect`.
    Infrastructure problems (DUT did not start, unhandled prompt, timeout, no results line) always fail."""
    t0 = time.time()
    s.results.begin(sid)
    timeout = timeout or s.run_timeout
    sdir = s.step_dir(group, sid)
    if actions:  # controller commands answer prompts: refuse up front when the controller cannot run
        err = s.controller.check() if s.controller else 'the entry has "controller_actions" but the manifest has no "controller" section'
        if err:
            s.record(sid, group, FAIL, f"INFRA: {err}")
            return None
        s.controller.log_path = os.path.join(sdir, "controller.log")
    if dut:
        err = s.start_dut(dut, fresh=(dut_start != "reuse"), step_dir=sdir)
        if err:
            s.record(sid, group, FAIL, f"INFRA: DUT did not start: {err}")
            return None
    console.note(f"running {test} (timeout {timeout}s, transcript: {sdir}/transcript.out)")
    args = [s.th.binary, "run-tests", "-t", test, "-n", f"sanity-{sid}", "--no-color", "--no-streaming"]
    if s.project_id:
        args += ["--project-id", str(s.project_id)]
    if config:
        args += ["-c", config]
    if pics_folder:  # a test that needs PICS (e.g. CGEN.S.F00) is skipped, not run, without them
        args += ["-p", pics_folder]
    if test_args:  # inline test parameters, e.g. ["--int-arg", "PIXIT.CGEN.TCRevision:1"]
        args += ["--", *merge_repeated_flags(test_args)]
    cmd, dut_cmd = shell_join(args), (getattr(s.dut, "last_command", "") if dut else "")
    out, rc, why = s.prompts.run(args, answers + s.m.get("default_prompt_answers", []), timeout,
                                 transcript=os.path.join(sdir, "transcript.out"), text_rules=text_answers, actions=actions,
                                 transcript_notes=[f"DUT started with: {dut_cmd}"] if dut_cmd else None)
    log = (re.findall(r"Log output in:?\s*(\S+)", out) or [""])[-1]
    if log and os.path.isfile(log):  # keep th-cli's own run log with the step it belongs to
        try:
            log = shutil.copy(log, os.path.join(sdir, "th-cli-run.log"))
        except OSError:
            pass
    results = (re.findall(r"(?m)^Results:\s*(.+)$", out) or [""])[-1]
    if dut and not s.dut.is_alive():
        why = why or "DUT process died during the run"
    if why:
        extra = "" if why.startswith("UNHANDLED") else "\n" + out[-400:]
        s.record(sid, group, FAIL, f"INFRA: {why}{extra}", time.time() - t0, log, command=cmd, dut_command=dut_cmd)
        return s.th.last_execution()
    if test_args:
        # Never assume the parameters arrived: a dropped PIXIT only shows up later as a KeyError inside the test.
        sent, echoed = expected_inline_params(merge_repeated_flags(test_args)), echoed_inline_params(out)
        lost = missing_inline_params(sent, echoed) if echoed is not None else {}
        if lost:
            s.record(sid, group, FAIL, "INFRA: th-cli did not pass the inline test parameters through as sent, so this "
                     f"result says nothing about the test.\n  sent:   {json.dumps(sent)}\n  echoed: {json.dumps(echoed)}",
                     time.time() - t0, log, command=cmd, dut_command=dut_cmd)
            return s.th.last_execution()
    if not results and rc != 0:
        s.record(sid, group, FAIL, f"INFRA: rc={rc}, no Results line\n{out[-400:]}", time.time() - t0, log,
                 command=cmd, dut_command=dut_cmd)
        return s.th.last_execution()
    # th-cli exits 0 when nothing failed, which includes a test that was skipped or not applicable.
    # That is not a pass: it needs an actual 'passed' in the summary.
    actual = "fail" if rc != 0 else ("pass" if re.search(r"\bpassed\b", results) else "none")
    detail = f"{test}: {results or 'no results line'} (expected {expect}, got {actual})"
    if actual == "none":
        detail += "\nexit code 0 but no test passed: a skipped / not applicable test is not a pass"
    if actual != expect:  # say WHY on the console and in the report, not only that it failed
        digest = failure_digest(out)
        if digest:
            detail += "\nfailing lines in the th-cli output:\n" + "\n".join(digest)
    s.record(sid, group, PASS if actual == expect else FAIL, detail, time.time() - t0, log,
             command=cmd, dut_command=dut_cmd)
    return s.th.last_execution()
