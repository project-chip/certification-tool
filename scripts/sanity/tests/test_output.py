"""Output: live status line, per-phase summaries, heartbeat, JUnit XML, slowest steps."""
import io
import os
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stdout
from unittest import mock

from fakes import FakePrompts, FakeTh, make_session
from test_core import VERSION_OUTPUT
from th_sanity import console, report
from th_sanity.backend import Containers
from th_sanity.console import ERASE_LINE, LiveStatus
from th_sanity.prompts import PromptDriver
from th_sanity.results import FAIL, NOT_RUN, PASS, Results


class FakeTerminal(io.StringIO):
    def isatty(self):
        return True


def visible(raw: str) -> str:
    """What a terminal would show: apply the erase-line sequence (return to column 0, clear the line)."""
    out, line = [], ""
    i = 0
    while i < len(raw):
        if raw.startswith(ERASE_LINE, i):
            line, i = "", i + len(ERASE_LINE)
        elif raw[i] == "\n":
            out.append(line)
            line, i = "", i + 1
        else:
            line, i = line + raw[i], i + 1
    return "\n".join(out + [line])


class LiveFooter(unittest.TestCase):
    def setUp(self):
        self.term = FakeTerminal()
        self.saved = sys.stdout
        self.n = 0

        def render():
            self.n += 1
            return f"STATUS#{self.n}"
        self.live = LiveStatus(render, stream=self.term, interval=3600)  # the ticker is driven by hand in these tests
        self.addCleanup(lambda: setattr(sys, "stdout", self.saved))

    def test_the_footer_stays_below_the_output_and_never_leaves_a_stale_copy(self):
        self.live.start()
        print("first line")
        print("second line")
        self.live.stop()
        shown = visible(self.term.getvalue()).split("\n")
        self.assertEqual(shown[:2], ["first line", "second line"])
        self.assertEqual(shown[2], "")  # stopped: the footer is gone, only output remains

    def test_while_active_the_last_visible_line_is_the_footer(self):
        self.live.start()
        print("a line")
        screen = visible(self.term.getvalue())
        self.assertEqual(screen.split("\n")[0], "a line")
        self.assertTrue(screen.split("\n")[-1].startswith("STATUS#"))
        self.live.stop()

    def test_a_partial_line_is_never_interrupted_by_the_footer(self):
        self.live.start()
        sys.stdout.write("half a li")
        self.live.redraw()          # the ticker fires in the middle of the line
        sys.stdout.write("ne\n")
        self.live.stop()
        self.assertIn("half a line", visible(self.term.getvalue()))

    def test_print_with_separate_newline_write_does_not_double_the_footer(self):
        self.live.start()
        print("x", end="")        # text and "\n" arrive as separate writes in real prints
        print()
        lines = visible(self.term.getvalue()).split("\n")
        self.assertEqual(sum(1 for ln in lines if ln.startswith("STATUS#")), 1)
        self.live.stop()

    def test_the_ticker_repaints_so_a_long_step_shows_time_moving(self):
        self.live.start()
        before = self.n
        self.live.redraw()
        self.live.redraw()
        self.assertEqual(self.n, before + 2)
        self.live.stop()

    def test_stop_restores_stdout(self):
        self.live.start()
        self.assertIsNot(sys.stdout, self.saved)
        self.live.stop()
        self.assertIs(sys.stdout, self.saved)

    def test_a_broken_status_line_never_breaks_the_output(self):
        broken = LiveStatus(lambda: 1 / 0, stream=self.term, interval=3600)
        broken.start()
        print("still printed")
        broken.stop()
        self.assertIn("still printed", visible(self.term.getvalue()))

    def test_a_status_line_wider_than_the_terminal_is_truncated_not_wrapped(self):
        with mock.patch("shutil.get_terminal_size", return_value=os.terminal_size((20, 24))):
            wide = LiveStatus(lambda: "x" * 200, stream=self.term, interval=3600)
            wide.start()
            last = visible(self.term.getvalue()).split("\n")[-1]
            wide.stop()
        self.assertLessEqual(len(last), 20)
        self.assertTrue(last.endswith("…"))

    def test_attributes_of_the_real_stream_still_reach_callers(self):
        self.live.start()
        self.assertTrue(sys.stdout.isatty())
        self.live.stop()


class PhaseSummaries(unittest.TestCase):
    def run_phases(self):
        r = Results()
        buf = io.StringIO()
        with redirect_stdout(buf):
            r.phase(1, "CLI commands", 2)
            r.record("a", "cli", PASS)
            r.record("b", "cli", PASS)
            r.record("c", "cli", FAIL, "boom")
            r.end_phase()
            r.phase(2, "Suites", 2)
            r.record("d", "suites", PASS)
            r.record("e", "suites", NOT_RUN, "skipped")
            r.end_phase()
        return buf.getvalue().splitlines()

    def test_each_phase_ends_with_its_own_counts_and_the_running_total(self):
        done = [ln for ln in self.run_phases() if "done" in ln]
        self.assertEqual(len(done), 2)
        self.assertRegex(done[0], r"Phase 1/2 done in \d+s\s+this phase ✔ 2\s+✘ 1\s+○ 0\s+total ✔ 2\s+✘ 1\s+○ 0")
        self.assertRegex(done[1], r"Phase 2/2 done in \d+s\s+this phase ✔ 1\s+✘ 0\s+○ 1\s+total ✔ 3\s+✘ 1\s+○ 1")

    def test_steps_recorded_before_the_first_phase_do_not_count_as_its_own(self):
        r = Results()
        r.record("pre", "cleanup", PASS)
        with redirect_stdout(io.StringIO()) as buf:
            r.phase(1, "x", 1)
            r.record("a", "cli", FAIL, "x")
            r.end_phase()
        self.assertRegex(buf.getvalue(), r"this phase ✔ 0\s+✘ 1\s+○ 0\s+total ✔ 1\s+✘ 1")

    def test_end_phase_without_a_phase_prints_nothing(self):
        with redirect_stdout(io.StringIO()) as buf:
            Results().end_phase()
        self.assertEqual(buf.getvalue(), "")


class StatusLine(unittest.TestCase):
    def test_it_shows_elapsed_phase_counts_and_the_running_step(self):
        r = Results()
        with redirect_stdout(io.StringIO()):
            r.phase(3, "Test suites", 5)
            r.record("a", "suites", PASS)
            r.record("b", "suites", FAIL, "x")
        r.begin("run-python-no-auto-commissioning")
        line = r.status_line()
        self.assertIn("3/5 Test suites", line)
        self.assertRegex(line, r"✔ 1\s+✘ 1\s+○ 0")
        self.assertIn("▶ run-python-no-auto-commissioning 0s", line)

    def test_a_recorded_step_is_no_longer_running(self):
        r = Results()
        r.begin("x")
        with redirect_stdout(io.StringIO()):
            r.record("x", "cli", PASS)
        self.assertNotIn("▶", r.status_line())

    def test_a_cli_step_and_a_test_run_mark_themselves_as_running(self):
        seen = []
        th = FakeTh()
        s = make_session(th=th)
        th.handler = lambda a: (seen.append(s.results.current and s.results.current[0]) or (0, ""))
        s.cli_step("version", "cli", ["--version"])
        self.assertEqual(seen, ["version"])
        self.assertIsNone(s.results.current)


class Heartbeat(unittest.TestCase):
    def test_the_periodic_line_carries_the_counts_so_far(self):
        r = Results()
        with redirect_stdout(io.StringIO()):
            r.record("a", "cli", PASS)
            r.record("b", "cli", PASS)
            r.record("c", "cli", FAIL, "x")
        r.progress = "suite 4/8"
        line = PromptDriver(FakeTh(), r, None).heartbeat_text(30, 900, "- Start Python test [EXECUTING]")
        self.assertIn("suite 4/8", line)
        self.assertIn("✔ 2 ✘ 1 ○ 0", line)
        self.assertIn("step 30s/900s", line)
        self.assertIn("Start Python test", line)


class JunitAndSlowest(unittest.TestCase):
    def make(self):
        s = make_session()
        with redirect_stdout(io.StringIO()):
            s.record("ok-step", "suites", PASS, "fine", 16, command="th-cli run-tests -t T1", dut_command="/apps/x --wifi")
            s.record("bad<&>", "suites", FAIL, "boom <tag> & \x00 bell\x07\nsecond line", 58, command="th-cli run-tests -t T2")
            s.record("excluded-x", "coverage", NOT_RUN, "needs a human")
            s.record("quick", "cli", PASS, "", 0.2)
        return s

    def test_junit_has_one_suite_per_category_and_correct_totals(self):
        s = self.make()
        path = os.path.join(s.out_dir, "r.xml")
        report.write_junit(path, s, "v1")
        root = ET.parse(path).getroot()
        self.assertEqual((root.get("tests"), root.get("failures"), root.get("skipped")), ("4", "1", "1"))
        suites = {x.get("name"): x for x in root.findall("testsuite")}
        self.assertEqual(set(suites), {"Test suites", "Coverage gate", "CLI commands"})
        self.assertEqual((suites["Test suites"].get("tests"), suites["Test suites"].get("failures")), ("2", "1"))

    def test_failure_skip_and_command_are_mapped(self):
        s = self.make()
        path = os.path.join(s.out_dir, "r.xml")
        report.write_junit(path, s, "v1")
        cases = {c.get("name"): c for c in ET.parse(path).getroot().iter("testcase")}
        bad = cases["bad<&>"]
        self.assertIn("boom <tag> &", bad.find("failure").get("message"))
        self.assertIn("second line", bad.find("failure").text)
        self.assertNotIn("\x00", bad.find("failure").text)      # control characters would make the file unreadable
        self.assertNotIn("\x07", bad.find("failure").text)
        self.assertIsNotNone(cases["excluded-x"].find("skipped"))
        out = cases["ok-step"].find("system-out").text
        self.assertIn("$ th-cli run-tests -t T1", out)
        self.assertIn("DUT started with: /apps/x --wifi", out)
        self.assertEqual(cases["ok-step"].get("time"), "16.0")

    def test_slowest_steps_ignore_sub_second_ones_and_are_longest_first(self):
        s = self.make()
        self.assertEqual([x["id"] for x in report.slowest(s.results.steps)], ["bad<&>", "ok-step"])

    def test_the_run_folder_gets_the_xml_and_the_summary_lists_the_slowest(self):
        s = self.make()
        with redirect_stdout(io.StringIO()) as out:
            report.write_report(s, "v1")
        self.assertTrue(os.path.isfile(os.path.join(s.out_dir, "report.xml")))
        self.assertIn("Slowest: ", out.getvalue())
        self.assertIn("## Slowest steps", open(os.path.join(s.out_dir, "report.md")).read())


class LiveOption(unittest.TestCase):
    def run_main(self, *extra, tty=False, env=None):
        from th_sanity import cli
        from th_sanity.dut import DutManager
        from th_sanity.thcli import ThCli
        tmp = tempfile.mkdtemp()
        manifest = os.path.join(tmp, "m.json")
        import json
        json.dump({"dut_profiles": {}, "suites": []}, open(manifest, "w"))
        started = []
        out = FakeTerminal() if tty else io.StringIO()
        with redirect_stdout(out), mock.patch.object(cli, "PHASES", []), mock.patch.object(cli.preclean, "preclean"), \
                mock.patch.object(cli, "acquire_lock"), mock.patch.object(cli, "wait_for_containers", return_value=Containers(usable=True)), \
                mock.patch.object(DutManager, "find_running", return_value=[]), mock.patch.object(ThCli, "run", return_value=(0, VERSION_OUTPUT)), \
                mock.patch.object(cli, "LiveStatus", side_effect=lambda r: started.append(r) or mock.Mock()), \
                mock.patch.dict(os.environ, env or {}, clear=False):
            cli.main(["--manifest", manifest, "--out-dir", os.path.join(tmp, "o"), "--yes", "--color", "never", *extra])
        return bool(started)

    def test_auto_is_off_when_output_is_not_a_terminal(self):
        self.assertFalse(self.run_main())

    def test_auto_is_on_for_a_terminal_but_not_in_ci_or_a_dumb_terminal(self):
        self.assertTrue(self.run_main(tty=True, env={"CI": "", "TERM": "xterm"}))
        self.assertFalse(self.run_main(tty=True, env={"CI": "true"}))
        self.assertFalse(self.run_main(tty=True, env={"CI": "", "TERM": "dumb"}))

    def test_never_and_always_override_the_detection(self):
        self.assertFalse(self.run_main("--live", "never", tty=True, env={"CI": ""}))
        self.assertTrue(self.run_main("--live", "always", tty=False))


if __name__ == "__main__":
    unittest.main()
