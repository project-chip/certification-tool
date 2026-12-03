"""Report writer: Markdown + JSON in the run folder, the console summary, and the `latest` pointer."""
import json
import os
import re
import xml.etree.ElementTree as ET
from typing import List

from . import console
from .console import SYMBOL, STATUS_COLOR, paint
from .results import FAIL, NOT_RUN, PASS, STATUSES, counts
from .session import Session
from .versions import describe


def _command_cell(step: dict) -> str:
    """Markdown table cell: the th-cli command, and how the DUT was started when the step used one."""
    def code(text: str) -> str:
        return "`" + text.replace("|", "\\|").replace("`", "'") + "`"
    cell = code(step["command"]) if step.get("command") else ""
    if step.get("dut_command"):
        cell += ("<br>" if cell else "") + "DUT: " + code(step["dut_command"])
    return cell


def slowest(steps: List[dict], n: int = 5) -> List[dict]:
    """The n longest steps (a second or more), longest first."""
    return sorted((x for x in steps if x["duration_s"] >= 1), key=lambda x: -x["duration_s"])[:n]


def _xml_text(text: str) -> str:
    """XML 1.0 cannot carry most control characters; a log line with one would make the whole file unreadable."""
    return re.sub("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd]", "", text)


def write_junit(path: str, s: Session, version: str) -> None:
    """JUnit XML, the format CI systems (GitHub Actions test reporters, Jenkins, GitLab) read: one suite per report
    category, one test case per step; a failed step is a failure, a step that did not run is skipped."""
    cats = s.results.by_category()
    total = counts(s.results.steps)
    root = ET.Element("testsuites", name=f"TH sanity {version}", tests=str(len(s.results.steps)), failures=str(total[FAIL]),
                      skipped=str(total[NOT_RUN]), time=f"{sum(x['duration_s'] for x in s.results.steps):.1f}")
    for cat, steps in cats.items():
        c = counts(steps)
        suite = ET.SubElement(root, "testsuite", name=cat, tests=str(len(steps)), failures=str(c[FAIL]),
                              skipped=str(c[NOT_RUN]), time=f"{sum(x['duration_s'] for x in steps):.1f}")
        for step in steps:
            case = ET.SubElement(suite, "testcase", classname=f"{cat}.{step['group']}", name=step["id"],
                                 time=f"{step['duration_s']:.1f}")
            first = (step["detail"].splitlines() or [""])[0][:200]
            if step["status"] == FAIL:
                ET.SubElement(case, "failure", message=_xml_text(first)).text = _xml_text(step["detail"])
            elif step["status"] == NOT_RUN:
                ET.SubElement(case, "skipped", message=_xml_text(first))
            out = "".join(f"{label}{value}\n" for label, value in (("$ ", step.get("command")), ("DUT started with: ", step.get("dut_command"))) if value)
            if out:
                ET.SubElement(case, "system-out").text = _xml_text(out)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def _markdown(s: Session, version: str, go: bool, fails, unexpected) -> str:
    cats = s.results.by_category()
    mode = "DRY RUN" if s.dry_run else (f"FOCUSED ({s.focus_text}): NOT a release verdict" if s.focused else "FULL")
    lines = [f"# TH sanity report - {version}", "", f"- Date: {os.path.basename(s.out_dir)}",
             f"- TH under test: {describe(s.versions)}", f"- Total time: {s.results.elapsed()}", f"- Mode: {mode}",
             f"- **Verdict: {'GO' if go else 'NO-GO'}**", f"- Live suites: {len(s.live)}", "",
             "## Summary by category", "", "| Category | PASS | FAIL | NOT_RUN |", "|---|---|---|---|"]
    for c, st in cats.items():
        n = counts(st)
        lines.append(f"| {c} | {n[PASS]} | {n[FAIL]} | {n[NOT_RUN]} |")
    for c, st in cats.items():
        lines += ["", f"## {c}", "", "| Step | Status | Time s | Command | Detail |", "|---|---|---|---|---|"]
        for step in st:
            det = step["detail"].splitlines()[0][:140] if step["detail"] else ""
            lines.append(f"| {step['id']} | {step['status']} | {step['duration_s']} | {_command_cell(step)} | {det.replace('|', '/')} |")
    longest = slowest(s.results.steps)
    if longest:
        lines += ["", "## Slowest steps", "", "| Step | Time s |", "|---|---|"] + [f"| {x['group']}/{x['id']} | {x['duration_s']} |" for x in longest]
    if fails or unexpected:
        lines += ["", "## Needs attention"]
        for step in fails + unexpected:
            lines += [f"### {step['group']}/{step['id']} ({step['status']})"]
            if step.get("command"):
                lines += ["Command:", "```", step["command"], "```"]
            if step.get("dut_command"):
                lines += ["DUT started with:", "```", step["dut_command"], "```"]
            lines += ["```", step["detail"], "```", f"log: {step['log']}" if step["log"] else ""]
    return "\n".join(lines) + "\n"


def _print_summary(s: Session, go: bool, fails, unexpected) -> None:
    rule = console.rule(60)
    print(f"\n{rule}\n" + paint(f" Summary  {'·' if console.UNICODE else '-'}  {s.results.elapsed()}", "bold"))
    print(paint(f" {'':<15}{'PASS':>7}{'FAIL':>7}{'SKIP':>7}", "gray"))
    for c, st in s.results.by_category().items():
        n = counts(st)
        print(f" {c:<15}" + "".join(paint(f"{n[k]:>7}", STATUS_COLOR[k] if n[k] else "gray") for k in STATUSES))
    print(rule)
    longest = slowest(s.results.steps)
    if longest:
        print(paint(" Slowest: ", "bold") + paint("  ".join(f"{x['id']} {x['duration_s']:.0f}s" for x in longest), "gray"))
        print(rule)
    if fails or unexpected:
        print(paint(" Needs attention:", "bold"))
        for step in fails + unexpected:
            why = (step["detail"].splitlines() or [""])[0][:90]
            print(f"  {paint(SYMBOL[step['status']], STATUS_COLOR[step['status']])} {step['group']}/{step['id']}  {paint(why, 'dim')}")
        print(rule)
    print(" " + (paint("  GO  ", "bold", "inv", "green") if go else paint("  NO-GO  ", "bold", "inv", "red"))
          + (paint("   focused run: not a release verdict", "yellow") if s.focused else ""))


def _point_latest_at(out_dir: str) -> None:
    latest = os.path.join(os.path.dirname(os.path.abspath(out_dir)), "latest")
    try:  # convenience pointer to the newest run folder
        if os.path.islink(latest):
            os.remove(latest)
        if not os.path.exists(latest):
            os.symlink(os.path.basename(os.path.abspath(out_dir)), latest)
    except OSError:
        pass


def write_report(s: Session, version: str) -> int:
    """Write report.md / report.json, print the summary, return the exit code (0 = GO, 1 = NO-GO)."""
    fails, unexpected = s.results.attention()
    go = not fails and not unexpected
    os.makedirs(s.out_dir, exist_ok=True)
    base = os.path.join(s.out_dir, "report")
    with open(base + ".md", "w") as f:
        f.write(_markdown(s, version, go, fails, unexpected))
    with open(base + ".json", "w") as f:
        json.dump({"version": version, "th_versions": s.versions, "focused": sorted(s.only) if s.only else None,
                   "phases": s.phases,
                   "verdict": "GO" if go else "NO-GO", "counts": counts(s.results.steps), "steps": s.results.steps}, f, indent=2)
    write_junit(base + ".xml", s, version)
    _print_summary(s, go, fails, unexpected)
    _point_latest_at(s.out_dir)
    print(f"Report: {base}.md  (also report.json and report.xml, JUnit format for CI)")
    print(f"Logs:   {s.out_dir}/{{suites,custom,cli}}/<step>/")
    return 0 if go else 1
