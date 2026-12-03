import io
import os
import stat
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from fakes import FakeTh, make_session  # noqa: F401  (also sets sys.path)
from th_sanity import prompts
from th_sanity.controller import Controller, find_pairing_code
from th_sanity.dut import DutError, DutManager, list_processes, parse_ps
from th_sanity.prompts import PromptDriver, answer_for, qr_discriminator
from th_sanity.results import FAIL, NOT_RUN, PASS, Results

def ps_usable() -> bool:
    try:
        list_processes()
        return True
    except DutError:
        return False


PS_OK = ps_usable()
DEFAULTS = [
    {"match": "Should the DUT be commissioned", "choose": "(?i)^yes$"},
    {"match": "reuse the previous commissioning", "choose": "(?i)^no$"},
    {"match": "(?i)commissioning mode|ready|continue|press", "choose": "(?i)^(yes|ok|done|continue|pass|ready|y)$"},
]
COMMISSION = "Should the DUT be commissioned to run this test case?\n  1: YES\n  2: NO\nPlease enter a number for an option above"
REUSE = ("Do you want to reuse the previous commissioning information?\nIf you select NO, a new commissioning "
         "will be performed\n  1: YES\n  2: NO\nPlease enter a number for an option above")


class AnswerFor(unittest.TestCase):
    def test_commissioning_prompt_is_yes(self):
        self.assertEqual(answer_for(COMMISSION, DEFAULTS), "1")

    def test_reuse_defaults_to_no_but_a_step_rule_overrides_it(self):
        self.assertEqual(answer_for(REUSE, DEFAULTS), "2")
        step = [{"match": "reuse the previous commissioning", "choose": "(?i)^yes$"}]
        self.assertEqual(answer_for(REUSE, step + DEFAULTS), "1")

    def test_manual_catch_all_picks_pass_and_never_fail(self):
        catch_all = [{"match": ".", "choose": "(?i)^(pass|yes|ok|done|continue|y)$"}]
        self.assertEqual(answer_for("Do it\n  1: PASS\n  2: FAIL\nPlease enter", catch_all), "1")
        self.assertIsNone(answer_for("Do it\n  2: FAIL\nPlease enter", catch_all))

    def test_no_matching_rule_means_no_answer(self):
        self.assertIsNone(answer_for("Something new\n  1: ALPHA\nPlease enter", DEFAULTS))


class DecodeQr(unittest.TestCase):
    def test_a_custom_flow_payload_differs_from_a_standard_one(self):
        from th_sanity.prompts import decode_qr
        custom = decode_qr("MT:-24J08M.00KA0648G00")   # test plan sheet, app started with --custom-flow 2 --capabilities 6
        standard = decode_qr("MT:-24J0AFN00KA0648G00")  # a standard payload
        self.assertEqual((custom["flow"], custom["rendezvous"]), (2, 6))
        self.assertEqual((standard["flow"], standard["rendezvous"]), (0, 4))
        for f in (custom, standard):
            self.assertEqual((f["discriminator"], f["passcode"], f["vendor"], f["product"]), (0xF00, 20202021, 0xFFF1, 0x8001))


class QrDiscriminator(unittest.TestCase):
    def test_known_payloads_decode_to_0xf00(self):
        for qr in ("MT:-24J0AFN00KA0648G00", "MT:Y.K9042C00KA0648G00", "MT:YNJV75HZ00KA0648G00"):
            self.assertEqual(qr_discriminator(qr), 0xF00, qr)


class Driver(unittest.TestCase):
    """PromptDriver against small bash scripts that behave like th-cli."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.th = FakeTh()
        self.results = Results()
        self.dut = type("D", (), {"log_path": None})()
        self.driver = PromptDriver(self.th, self.results, self.dut)
        self.driver.abort_settle_s = 0

    def script(self, body: str) -> list:
        path = os.path.join(self.tmp, "fake-th-cli.sh")
        with open(path, "w") as f:
            f.write(body)
        return ["bash", path]

    def test_after_an_unclean_end_the_run_is_aborted_and_the_runner_is_waited_for(self):
        waited = []
        self.th.wait_state = lambda want, timeout, stop=None: (waited.append((want, timeout)) or (False, "running"))
        self.driver.abort_settle_s = 7
        _, _, why = self.driver.run(self.script('printf "Please enter a number for an option above: "; sleep 30'), [], 20, idle=5)
        self.assertTrue(why.startswith("UNHANDLED PROMPT"))
        self.assertTrue(self.th.called("abort-testing"))
        self.assertEqual(waited, [("idle", 7)])
        self.assertIn("still 'running' 7s after the abort", why)

    def test_option_rules_match_the_prompt_being_asked_not_step_text_printed_before_it(self):
        """A step description that happens to match a rule must not answer an unrelated prompt."""
        body = ('printf "Step 1: the device is ready to continue [PASSED]\\n=====\\nWhich colour?\\n  1: Red\\n  2: Blue\\n'
                'Please enter a number for an option above: "; read a; echo "ANSWER=$a"')
        rules = [{"match": "ready to continue", "choose": "(?i)^blue$"}]
        out, _, why = self.driver.run(self.script(body), rules, 20, idle=5)
        self.assertTrue(why.startswith("UNHANDLED PROMPT"), why)
        self.assertNotIn("ANSWER=", out)
        rules = [{"match": "Which colour", "choose": "(?i)^blue$"}]  # a rule for the prompt itself still works
        out, _, why = self.driver.run(self.script(body), rules, 20, idle=5)
        self.assertEqual(why, "")
        self.assertIn("ANSWER=2", out)

    def test_nothing_leaks_when_the_child_cannot_be_started(self):
        fds = []
        real = prompts.pty.openpty
        prompts.pty.openpty = lambda: fds.extend(real()) or tuple(fds[-2:])
        try:
            with self.assertRaises(OSError):
                self.driver.run(["/nonexistent/th-cli"], [], 5)
        finally:
            prompts.pty.openpty = real
        for fd in fds:
            with self.assertRaises(OSError, msg=f"fd {fd} is still open"):
                os.fstat(fd)

    def test_the_child_is_stopped_and_the_pty_closed_when_the_transcript_cannot_be_written(self):
        started, fds = [], []
        real_popen, real_open = prompts.subprocess.Popen, prompts.pty.openpty
        prompts.subprocess.Popen = lambda *a, **k: started.append(real_popen(*a, **k)) or started[-1]
        prompts.pty.openpty = lambda: fds.extend(real_open()) or tuple(fds[-2:])
        try:
            with self.assertRaises(OSError):
                self.driver.run(self.script("sleep 30"), [], 5, transcript=os.path.join(self.tmp, "no-such-dir", "t.out"))
        finally:
            prompts.subprocess.Popen, prompts.pty.openpty = real_popen, real_open
        self.assertIsNotNone(started[0].poll(), "the child is still running")
        for fd in fds:
            with self.assertRaises(OSError, msg=f"fd {fd} is still open"):
                os.fstat(fd)

    def test_finished_run_returns_without_waiting_for_idle_timeout(self):
        out, rc, why = self.driver.run(self.script('echo "Results: 1 passed"; exit 0'), [], 20, idle=2)
        self.assertEqual((rc, why), (0, ""))
        self.assertIn("Results: 1 passed", out)
        self.assertFalse(self.th.called("abort-testing"))

    def test_transcript_starts_with_the_command_then_notes_then_the_output(self):
        transcript = os.path.join(self.tmp, "t.out")
        args = self.script('echo "hello from th-cli"')
        self.driver.run(args, [], 20, idle=2, transcript=transcript, transcript_notes=["DUT started with: /apps/x --wifi"])
        lines = open(transcript).read().splitlines()
        self.assertEqual(lines[0], "$ bash " + args[1])
        self.assertEqual(lines[1], "# DUT started with: /apps/x --wifi")
        self.assertEqual(lines[2], "")
        self.assertIn("hello from th-cli", lines[3:])

    def test_the_command_header_is_not_part_of_the_returned_output(self):
        out, _, _ = self.driver.run(self.script('echo only-this'), [], 20, idle=2,
                                    transcript=os.path.join(self.tmp, "t.out"))
        self.assertNotIn("$ bash", out)
        self.assertIn("only-this", out)

    def test_nonzero_exit_is_reported_not_hidden(self):
        _, rc, why = self.driver.run(self.script("echo hi; exit 3"), [], 20, idle=2)
        self.assertEqual((rc, why), (3, ""))

    def test_quiet_but_logging_is_not_idle(self):
        log = os.path.join(self.tmp, "run.log")
        body = f'echo "Log output in: {log}"; for i in 1 2 3 4; do echo x >> {log}; sleep 1; done; echo "Results: ok"'
        _, rc, why = self.driver.run(self.script(body), [], 30, idle=2)
        self.assertEqual((rc, why), (0, ""))

    def test_truly_silent_run_is_stopped_and_the_backend_run_aborted(self):
        _, _, why = self.driver.run(self.script("echo waiting; sleep 30"), [], 30, idle=2)
        self.assertIn("no th-cli output", why)
        self.assertIn("waiting", why)  # the last output is shown
        self.assertTrue(self.th.called("abort-testing"))

    def test_option_prompt_is_answered_from_rules(self):
        body = 'printf "Pick\\n  1: PASS\\n  2: FAIL\\nPlease enter a number for an option above: \\n"; read n; echo "choice=$n"'
        out, _, why = self.driver.run(self.script(body), [{"match": "Pick", "choose": "(?i)^pass$"}], 20, idle=5)
        self.assertEqual(why, "")
        self.assertIn("choice=1", out)

    def test_unknown_option_prompt_stops_the_run_and_shows_the_prompt(self):
        body = 'printf "Starting\\nOdd question?\\n  1: ALPHA\\nPlease enter a number for an option above: \\n"; sleep 30'
        _, _, why = self.driver.run(self.script(body), [], 20, idle=5)
        self.assertTrue(why.startswith("UNHANDLED PROMPT"))
        self.assertIn("Odd question?", why)
        self.assertTrue(self.th.called("abort-testing"))

    def test_file_upload_prompt_is_skipped_with_enter(self):
        body = 'echo "Enter the path to the file to upload (or press Enter to skip): "; read f; echo "file=[$f]"'
        out, _, why = self.driver.run(self.script(body), [], 20, idle=5)
        self.assertEqual(why, "")
        self.assertIn("file=[]", out)

    def test_text_prompts_use_the_dut_qr_code_and_its_discriminator(self):
        dut_log = os.path.join(self.tmp, "dut.log")
        with open(dut_log, "w") as f:
            f.write("boot\nSetupQRCode: [MT:-24J0AFN00KA0648G00]\n")
        self.dut.log_path = dut_log
        body = ('printf "Please enter the QR code payload\\nEnter value: "; read a; '
                'printf "Please enter 12-bit discriminator from the device advertisement\\nEnter value: "; read b; echo "QR=$a DISC=$b"')
        rules = [{"match": "QR code payload", "value": "@dut_qr"}, {"match": "12-bit discriminator", "value": "@qr_disc"}]
        out, _, why = self.driver.run(self.script(body), [], 20, idle=5, text_rules=rules)
        self.assertEqual(why, "")
        self.assertIn("QR=MT:-24J0AFN00KA0648G00 DISC=0xf00", out)

    def test_text_rules_match_the_current_prompt_not_earlier_step_text(self):
        """Real TC-DD-1.1: step 2.a prints 'QR code payload' between the two prompts, which made the QR rule answer the
        discriminator prompt with the QR code."""
        dut_log = os.path.join(self.tmp, "dut.log")
        with open(dut_log, "w") as f:
            f.write("SetupQRCode: [MT:-24J0AFN00KA0648G00]\n")
        self.dut.log_path = dut_log
        body = ('printf "=====\nPlease enter the QR code payload\n  Hint: MT:X\nEnter value: "; read a; '
                'printf "=====\n- Verify the QR code payload version is 000 [PASSED]\n'
                '=====\nPlease enter 12-bit discriminator from the device advertisement\n  Hint: 0xF00\nEnter value: "; '
                'read b; echo "QR=$a DISC=$b"')
        rules = [{"match": "QR code payload", "value": "@dut_qr"}, {"match": "12-bit discriminator", "value": "@qr_disc"}]
        out, _, why = self.driver.run(self.script(body), [], 20, idle=5, text_rules=rules)
        self.assertEqual(why, "")
        self.assertIn("QR=MT:-24J0AFN00KA0648G00 DISC=0xf00", out)

    def test_text_prompt_with_unresolvable_token_stops_the_run(self):
        self.dut.log_path = os.path.join(self.tmp, "missing.log")
        body = 'printf "Please enter the QR code payload\\nEnter value: "; sleep 30'
        _, _, why = self.driver.run(self.script(body), [], 20, idle=5, text_rules=[{"match": "QR", "value": "@dut_qr"}])
        self.assertTrue(why.startswith("UNHANDLED TEXT PROMPT"))


class Dut(unittest.TestCase):
    """DutManager with fake binaries. Unique binary name and wipe disabled: never touches a real chip app."""

    NAME = "fake-dut-for-sanity-tests"

    def setUp(self):
        self.apps = tempfile.mkdtemp()
        self.logs = tempfile.mkdtemp()

    def binary(self, body: str) -> None:
        path = os.path.join(self.apps, self.NAME)
        with open(path, "w") as f:
            f.write("#!/bin/bash\n" + body)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)

    def manager(self, **prof) -> DutManager:
        p = {"binary": self.NAME, "wipe": "", **prof}
        return DutManager({"d": p}, self.apps, self.logs)

    def test_fresh_start_waits_for_the_commissionable_marker(self):
        self.binary('echo boot; echo "mDNS service published: _matterc._udp"; sleep 30')
        m = self.manager()
        try:
            m.start("d", fresh=True)
            self.assertTrue(m.is_alive())
            self.assertIn("_matterc", m.ready_how)
        finally:
            m.stop()

    def test_reuse_start_accepts_the_operational_marker(self):
        self.binary('echo boot; echo "mDNS service published: _matter._tcp"; sleep 30')
        m = self.manager()
        try:
            m.start("d", fresh=False)
            self.assertIn("_matter", m.ready_how)
        finally:
            m.stop()

    def test_reuse_start_falls_back_to_a_quiet_log(self):
        self.binary('echo "booting"; echo "server up"; sleep 30')
        m = self.manager(quiet_s=2)
        try:
            m.start("d", fresh=False)
            self.assertIn("log quiet", m.ready_how)
        finally:
            m.stop()

    def test_fresh_start_does_not_accept_a_quiet_log_and_the_error_shows_the_log(self):
        self.binary('echo "only this line"; sleep 30')
        m = self.manager(ready_timeout_s=3, quiet_s=1)
        with self.assertRaises(DutError) as cm:
            m.start("d", fresh=True)
        self.assertIn("not ready within 3s", str(cm.exception))
        self.assertIn("only this line", str(cm.exception))
        self.assertFalse(m.is_alive())

    def test_early_exit_is_reported_with_the_log(self):
        self.binary('echo "crashed: no interface"; exit 7')
        m = self.manager()
        with self.assertRaises(DutError) as cm:
            m.start("d", fresh=True)
        self.assertIn("exited early (rc=7)", str(cm.exception))
        self.assertIn("no interface", str(cm.exception))

    def test_log_goes_to_the_given_step_folder(self):
        self.binary('echo "mDNS service published: _matterc._udp"; sleep 30')
        step = os.path.join(self.logs, "suites", "run-x")
        m = self.manager()
        try:
            m.start("d", fresh=True, log_dir=step)
            self.assertEqual(m.log_path, os.path.join(step, "dut.log"))
        finally:
            m.stop()

    def test_log_starts_with_the_command_that_started_the_dut(self):
        self.binary('echo "mDNS service published: _matterc._udp"; sleep 30')
        m = self.manager()
        try:
            m.start("d", fresh=True, log_dir=self.logs)
            with open(m.log_path) as f:
                lines = f.read().splitlines()
            self.assertEqual(lines[0], f"$ {m.last_command}")
            self.assertIn("mDNS service published", "\n".join(lines[1:]))  # the app's own output follows
        finally:
            m.stop()

    # --- processes that are already running (never use a real app name: tests must not touch real apps)
    def spawn(self, name=None):
        """A process whose command line starts with the fake binary path, like a compiled app would."""
        path = os.path.join(self.apps, name or self.NAME)
        with open(path, "w") as f:
            f.write('#!/bin/bash\nexec -a "$0" sleep 60\n')
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        proc = subprocess.Popen([path])
        self.addCleanup(lambda: (proc.kill(), proc.wait()))
        time.sleep(0.5)  # let exec replace the shell so `ps` shows the final command line
        return proc

    @unittest.skipUnless(PS_OK, "`ps` is not usable here")
    def test_find_running_matches_the_executable_only(self):
        proc = self.spawn()
        decoy_file = os.path.join(self.apps, "notes", self.NAME)
        os.makedirs(os.path.dirname(decoy_file))
        open(decoy_file, "w").write("x")
        decoy = subprocess.Popen(["tail", "-f", decoy_file])  # mentions the path but is not the app
        self.addCleanup(lambda: (decoy.kill(), decoy.wait()))
        time.sleep(0.3)
        found = self.manager().find_running()
        self.assertEqual([pid for pid, _ in found], [proc.pid])
        self.assertIn(self.NAME, found[0][1])

    @unittest.skipUnless(PS_OK, "`ps` is not usable here")
    def test_find_running_is_empty_when_nothing_runs(self):
        self.assertEqual(self.manager().find_running(), [])

    @unittest.skipUnless(PS_OK, "`ps` is not usable here")
    def test_find_running_ignores_the_managers_own_child(self):
        self.binary('echo "mDNS service published: _matterc._udp"; exec -a "$0" sleep 60')
        m = self.manager()
        try:
            m.start("d", fresh=True)
            time.sleep(0.3)
            self.assertEqual(m.find_running(), [])
        finally:
            m.stop()

    @unittest.skipUnless(PS_OK, "`ps` is not usable here")
    def test_stop_kills_a_leftover_app_but_not_a_process_that_only_mentions_it(self):
        proc = self.spawn()
        decoy_file = os.path.join(self.apps, "notes", self.NAME)
        os.makedirs(os.path.dirname(decoy_file))
        open(decoy_file, "w").write("x")
        decoy = subprocess.Popen(["tail", "-f", decoy_file])
        self.addCleanup(lambda: (decoy.kill(), decoy.wait()))
        m = self.manager()
        m.stop()
        proc.wait(timeout=5)
        self.assertIsNotNone(proc.returncode)
        self.assertIsNone(decoy.poll())  # still running
        self.assertEqual(m.find_running(), [])

    # --- the same logic with an injected process list (works without `ps`)
    def with_processes(self, rows, binary="chip-all-clusters-app"):
        return DutManager({"d": {"binary": binary}}, self.apps, self.logs, lister=lambda: rows)

    def test_running_apps_are_found_by_the_start_of_their_command_line(self):
        rows = [(10, "/home/u/apps/chip-all-clusters-app --wifi"), (11, "./chip-all-clusters-app"),
                (12, "tail -f /home/u/apps/chip-all-clusters-app"), (13, "vim chip-all-clusters-app.sh"),
                (14, "/x/not-chip-all-clusters-app"), (15, "python3 run_sanity.py --manifest chip-all-clusters-app")]
        found = self.with_processes(rows).find_running()
        self.assertEqual([pid for pid, _ in found], [10, 11])

    def test_the_harness_itself_and_its_own_child_are_never_reported(self):
        rows = [(os.getpid(), "chip-all-clusters-app"), (777, "chip-all-clusters-app"), (778, "chip-all-clusters-app")]
        m = self.with_processes(rows)
        m.proc = type("P", (), {"pid": 777})()
        self.assertEqual([pid for pid, _ in m.find_running()], [778])

    def test_a_failing_process_listing_is_an_error_not_an_empty_list(self):
        def boom():
            raise DutError("cannot list running processes with `ps`: nope")
        with self.assertRaises(DutError):
            DutManager({"d": {"binary": "x"}}, self.apps, self.logs, lister=boom).find_running()

    def test_parse_ps(self):
        text = "  101 /sbin/init splash\n 2002 ./chip-all-clusters-app --wifi\nnot a row\n"
        self.assertEqual(parse_ps(text), [(101, "/sbin/init splash"), (2002, "./chip-all-clusters-app --wifi")])

    def test_a_directory_with_the_binarys_name_is_reported_as_such(self):
        os.makedirs(os.path.join(self.apps, self.NAME))
        with self.assertRaises(DutError) as cm:
            self.manager().start("d")
        self.assertIn("is a directory", str(cm.exception))
        self.assertIn(self.NAME, str(cm.exception))

    def test_a_file_without_the_execute_bit_is_reported_as_such(self):
        path = os.path.join(self.apps, self.NAME)
        open(path, "w").write("#!/bin/bash\n")
        os.chmod(path, 0o644)
        with self.assertRaises(DutError) as cm:
            self.manager().start("d")
        self.assertIn("not executable", str(cm.exception))

    def test_a_missing_binary_says_not_found(self):
        with self.assertRaises(DutError) as cm:
            self.manager().start("d")
        self.assertIn("not found", str(cm.exception))

    def test_missing_binary_and_unknown_profile(self):
        m = self.manager()
        with self.assertRaises(DutError):
            m.start("d")
        with self.assertRaises(DutError):
            m.start("nope")


# Lines taken from `ps -aux` on the TH host (Raspberry Pi), reduced to the `ps -eo pid=,args=` form the harness reads.
REAL_PS = """
    1 /sbin/init fixrtc
  825 /usr/bin/python3 /usr/share/unattended-upgrades/unattended-upgrade-shutdown --wait-for-signal
 1051 /usr/bin/dockerd -H fd:// --containerd=/run/containerd/containerd.sock
 4621 -bash
 6234 /home/ubuntu/.vscode-server/cli/servers/Stable-2242/server/node /home/ubuntu/.vscode-server/cli/servers/Stable-2242/server/out/server-main.js --connection-token=remotessh
527097 traefik traefik --providers.docker --providers.docker.constraints=Label(`traefik.constraint-label-stack`, `chip-test-harness.com`) --providers.docker.exposedbydefault=false
527273 python3 ./app/main.py
529165 postgres: postgres app fd00:6d61:7474:6572::4(59086) idle
730942 ./chip-all-clusters-app
731306 sleep 180
731529 ps -aux
"""


class RealHostProcessList(unittest.TestCase):
    def test_only_the_chip_app_in_a_real_process_list_is_found(self):
        m = DutManager({"all-clusters": {"binary": "chip-all-clusters-app"}}, "/nonexistent", "/nonexistent",
                       lister=lambda: parse_ps(REAL_PS))
        self.assertEqual(m.find_running(), [(730942, "./chip-all-clusters-app")])

    def test_the_backend_running_in_docker_is_not_mistaken_for_a_dut(self):
        m = DutManager({"all-clusters": {"binary": "chip-all-clusters-app"}}, "/nonexistent", "/nonexistent",
                       lister=lambda: parse_ps(REAL_PS))
        self.assertNotIn(527273, [pid for pid, _ in m.find_running()])


# `th-cli --version` as printed on the TH host
VERSION_OUTPUT = """th-cli: A CLI tool for Matter Test Harness

Version: 0.1.0
CLI SHA: d53ca722
version: v2.16-beta3+winter2026
sha: 4606147-local
sdk_sha: 5741ad7
sdk_docker_tag: 5741ad7fa624f34bb032eb6a955485f4ad0ed253
db_revision: b7e2f1a9c3d4
"""


class TestHarnessVersion(unittest.TestCase):
    def test_the_th_version_is_the_backend_line_not_the_cli_line(self):
        from th_sanity.versions import describe, parse_versions
        v = parse_versions(VERSION_OUTPUT)
        self.assertEqual(v["th"], "v2.16-beta3+winter2026")
        self.assertEqual(v["cli"], "0.1.0")
        self.assertEqual(describe(v), "v2.16-beta3+winter2026 (sha 4606147-local, SDK 5741ad7)")

    def test_unreadable_output_is_reported_as_unknown(self):
        from th_sanity.versions import describe, parse_versions
        self.assertEqual(parse_versions("Not able to retrieve versions from server"), {})
        self.assertIn("unknown", describe({}))

    def test_a_label_must_not_claim_another_version(self):
        from th_sanity.versions import label_matches
        th = "v2.16-beta3+winter2026"
        self.assertFalse(label_matches("v2.17-beta1", th))       # the mislabelled run
        self.assertTrue(label_matches("v2.16-beta3", th))
        self.assertTrue(label_matches("2.16-beta3+winter2026", th))
        self.assertTrue(label_matches("v2.17-beta1", "v2.17-beta1+spring2027"))
        self.assertFalse(label_matches("", th))

    def test_a_label_is_compared_by_whole_components_not_as_a_substring(self):
        from th_sanity.versions import label_matches
        self.assertFalse(label_matches("v2.17-beta1", "v2.17-beta10+x"))               # beta1 is not beta10
        self.assertFalse(label_matches("v2.1", "v2.17-beta1+spring2027"))              # nor 2.1 a prefix of 2.17
        self.assertFalse(label_matches("v2.17", "v2.17-beta1+spring2027"))             # the final is not its beta
        self.assertFalse(label_matches("v2.17-beta1+summer2026", "v2.17-beta1+spring2027"))  # a given build must match
        self.assertTrue(label_matches("V2.17-BETA1+Spring2027", "v2.17-beta1+spring2027"))
        self.assertTrue(label_matches("v2.17-beta1", "v2.17-beta1"))                   # a TH without a build part


class BackendProbe(unittest.TestCase):
    def th(self, rc, out):
        th = FakeTh()
        th.handler = lambda a: (rc, out) if a[:2] == ["test-runner-status", "--json"] else (0, "")
        return th

    def test_any_runner_state_means_the_backend_is_up(self):
        from th_sanity.backend import probe
        for raw, want in (("TestRunnerState.IDLE", "idle"), ("running", "running"), ("TestRunnerState.LOADING", "loading")):
            self.assertEqual(probe(self.th(0, '{"state": "%s", "test_run_execution_id": null}' % raw)), (want, ""))

    def test_a_failure_reports_the_last_line_of_the_error(self):
        from th_sanity.backend import probe
        out = "Traceback (most recent call last):\n  File x\nth_cli.exceptions.ResponseHandlingException: All connection attempts failed\n"
        state, why = probe(self.th(1, out))
        self.assertIsNone(state)
        self.assertEqual(why, "th_cli.exceptions.ResponseHandlingException: All connection attempts failed")

    def test_an_answer_without_a_state_is_not_a_running_backend(self):
        from th_sanity.backend import probe
        for out in ("", "no json here", '{"detail": "bad gateway"}'):
            state, why = probe(self.th(0, out))
            self.assertIsNone(state, out)
            self.assertIn("without a test runner state", why)

    def test_a_backend_that_comes_up_during_the_wait_is_accepted(self):
        from th_sanity.backend import wait_for_backend
        answers = iter([(1, "down"), (1, "down"), (0, '{"state": "idle"}')])
        th = FakeTh()
        th.handler = lambda a: next(answers) if a[0] == "test-runner-status" else (0, "")
        clock = {"t": 0.0}
        notes = []
        state, _ = wait_for_backend(th, wait_s=30, interval=3, notify=notes.append,
                                    sleep=lambda s: clock.__setitem__("t", clock["t"] + s), clock=lambda: clock["t"])
        self.assertEqual(state, "idle")
        self.assertEqual(len(notes), 1)  # told once, not on every retry
        self.assertEqual(clock["t"], 6.0)

    def test_the_wait_ends_at_the_deadline_and_zero_means_a_single_probe(self):
        from th_sanity.backend import wait_for_backend
        th = self.th(1, "down")
        clock = {"t": 0.0}
        state, why = wait_for_backend(th, wait_s=10, interval=4, sleep=lambda s: clock.__setitem__("t", clock["t"] + s),
                                      clock=lambda: clock["t"])
        self.assertEqual((state, why, clock["t"]), (None, "down", 10.0))
        probes = lambda: sum(1 for c in th.calls if c[0] == "test-runner-status")
        before = probes()
        wait_for_backend(th, wait_s=0, sleep=lambda s: self.fail("must not sleep"))
        self.assertEqual(probes() - before, 1)


# `docker ps -a --format '{{.Names}}\t{{.Status}}\t{{.Label "com.docker.compose.service"}}'` on a healthy TH host
PS_UP = ("certification-tool-frontend-1\tUp 2 hours\tfrontend\n"
         "certification-tool-backend-1\tUp 2 hours (healthy)\tbackend\n"
         "certification-tool-db-1\tUp 2 hours\tdb\n"
         "certification-tool-proxy-1\tUp 2 hours\tproxy\n"
         "th-sdk\tExited (0) 3 days ago\t\n")


class DockerCheck(unittest.TestCase):
    def rows(self, text):
        from th_sanity.backend import parse_docker_ps
        return parse_docker_ps(text)

    def test_a_healthy_th_has_no_problems_and_unrelated_containers_are_ignored(self):
        from th_sanity.backend import check_services
        self.assertEqual(check_services(self.rows(PS_UP)), [])

    def test_the_frontend_is_not_required(self):
        from th_sanity.backend import check_services
        self.assertEqual(check_services(self.rows(PS_UP.replace("Up 2 hours\tfrontend", "Exited (0) 1 hour ago\tfrontend"))), [])

    def test_a_crashed_backend_is_named_with_its_exit_status(self):
        from th_sanity.backend import check_services
        problems = check_services(self.rows(PS_UP.replace("Up 2 hours (healthy)\tbackend", "Exited (1) 3 minutes ago\tbackend")))
        self.assertEqual(problems, ["backend: not running (certification-tool-backend-1: Exited (1) 3 minutes ago)"])

    def test_unhealthy_and_starting_are_problems_with_their_own_wording(self):
        from th_sanity.backend import check_services
        unhealthy = check_services(self.rows(PS_UP.replace("(healthy)", "(unhealthy)")))
        starting = check_services(self.rows(PS_UP.replace("(healthy)", "(health: starting)")))
        self.assertIn("backend: unhealthy", unhealthy[0])
        self.assertIn("backend: still starting", starting[0])

    def test_a_missing_container_and_several_problems_are_all_listed(self):
        from th_sanity.backend import check_services
        only_db = "certification-tool-db-1\tUp 1 hour\tdb\n"
        problems = check_services(self.rows(only_db))
        self.assertEqual([p.split(":")[0] for p in problems], ["proxy", "backend"])
        self.assertIn("no such container", problems[0])

    def test_containers_started_without_compose_are_found_by_name(self):
        from th_sanity.backend import check_services
        text = "myproject_proxy_1\tUp 1 hour\t\nmyproject_db_1\tUp 1 hour\t\nmyproject_backend_1\tUp 1 hour\t\n"
        self.assertEqual(check_services(self.rows(text)), [])

    def test_a_restarted_service_prefers_the_running_container_over_the_old_exited_one(self):
        from th_sanity.backend import check_services
        text = PS_UP + "old-backend-1\tExited (137) 9 days ago\tbackend\n"
        self.assertEqual(check_services(self.rows(text)), [])

    def test_none_running_tells_a_stopped_th_from_a_partly_broken_one(self):
        from th_sanity.backend import none_running
        self.assertTrue(none_running([]))
        self.assertTrue(none_running(self.rows("certification-tool-backend-1\tExited (0) 1 hour ago\tbackend\n")))
        self.assertTrue(none_running(self.rows("certification-tool-frontend-1\tUp 1 hour\tfrontend\n")))  # frontend is not required
        self.assertFalse(none_running(self.rows(PS_UP.replace("Up 2 hours (healthy)", "Exited (1) 1 minute ago"))))  # proxy and db are up

    def test_read_containers_reports_why_docker_is_unusable(self):
        from th_sanity.backend import read_containers
        import subprocess as sp
        ok = lambda *a, **k: sp.CompletedProcess(a[0], 0, PS_UP, "")
        self.assertEqual(len(read_containers(ok)[0]), 5)

        def missing(*a, **k):
            raise FileNotFoundError()
        self.assertEqual(read_containers(missing), (None, "docker is not installed or not on PATH"))
        denied = lambda *a, **k: sp.CompletedProcess(a[0], 1, "", "permission denied while trying to connect to the Docker daemon socket\n")
        rows, why = read_containers(denied)
        self.assertIsNone(rows)
        self.assertIn("permission denied", why)

        def slow(*a, **k):
            raise sp.TimeoutExpired("docker", 30)
        self.assertEqual(read_containers(slow), (None, "docker ps timed out"))

    def test_containers_that_come_up_during_the_wait_are_accepted(self):
        from th_sanity.backend import wait_for_containers
        answers = iter([(self.rows(PS_UP.replace("Up 2 hours (healthy)", "Up 5 seconds (health: starting)")), ""),
                        (self.rows(PS_UP.replace("Up 2 hours (healthy)", "Up 5 seconds (health: starting)")), ""),
                        (self.rows(PS_UP), "")])
        clock = {"t": 0.0}
        notes = []
        result = wait_for_containers(30, interval=3, notify=notes.append, reader=lambda: next(answers),
                                     sleep=lambda s: clock.__setitem__("t", clock["t"] + s), clock=lambda: clock["t"])
        self.assertTrue(result.usable)
        self.assertEqual(result.problems, [])
        self.assertEqual((len(notes), clock["t"]), (1, 6.0))

    def test_the_wait_gives_up_at_the_deadline_and_zero_means_one_look(self):
        from th_sanity.backend import wait_for_containers
        clock = {"t": 0.0}
        down = lambda: (self.rows("certification-tool-db-1\tUp 1 hour\tdb\n"), "")
        result = wait_for_containers(10, interval=4, reader=down, sleep=lambda s: clock.__setitem__("t", clock["t"] + s),
                                     clock=lambda: clock["t"])
        self.assertTrue(result.problems)
        self.assertEqual(clock["t"], 10.0)
        looks = []
        wait_for_containers(0, reader=lambda: (looks.append(1) or (self.rows(PS_UP), "")), sleep=lambda s: self.fail("must not sleep"))
        self.assertEqual(len(looks), 1)

    def test_unusable_docker_is_not_waited_for(self):
        from th_sanity.backend import wait_for_containers
        result = wait_for_containers(60, reader=lambda: (None, "docker is not installed or not on PATH"),
                                     sleep=lambda s: self.fail("must not sleep"))
        self.assertFalse(result.usable)


class ResultsVerdict(unittest.TestCase):
    def test_not_run_without_an_exclusion_is_no_go(self):
        r = Results()
        r.record("a", "suites", PASS)
        r.record("excluded-x", "coverage", NOT_RUN, "reason")
        self.assertTrue(r.is_go())
        r.record("b", "suites", NOT_RUN, "dry-run")
        self.assertFalse(r.is_go())

    def test_a_not_run_that_is_by_design_does_not_block_the_verdict(self):
        """custom-yaml-simulated-run is skipped on purpose; it made every run NO-GO with 0 failures."""
        r = Results()
        r.record("a", "suites", PASS)
        r.record("custom-x-run", "custom", NOT_RUN, "only loading is checked", by_design=True)
        self.assertTrue(r.is_go())
        self.assertEqual(r.attention(), ([], []))

    def test_any_failure_is_no_go(self):
        r = Results()
        r.record("a", "suites", PASS)
        r.record("b", "cli", FAIL, "boom\nwhy")
        self.assertFalse(r.is_go())
        self.assertEqual([s["id"] for s in r.attention()[0]], ["b"])

    def test_steps_are_grouped_into_categories_and_coverage_is_separate(self):
        r = Results()
        for sid, group in (("a", "suites"), ("b", "executions"), ("c", "cli"), ("d", "coverage"), ("e", "custom")):
            r.record(sid, group, PASS)
        cats = {c: [s["id"] for s in v] for c, v in r.by_category().items()}
        self.assertEqual(cats["CLI commands"], ["b", "c"])
        self.assertEqual(cats["Coverage gate"], ["d"])
        self.assertEqual(cats["Test suites"], ["a"])
        self.assertEqual(cats["Custom tests"], ["e"])


SIMULATED_TH = (
    'printf "CHIP Server Information:\\n- Node ID: 0x4b6a\\n- Manual Pairing Code: 34970112332\\n'
    '=====\\nPlease commission with the device using a controller:\\n  1: Pairing successful\\n  2: Pairing Failed\\n'
    'Please enter a number for an option above: "; read a; echo "COMMISSION_ANSWER=$a"; '
    'printf "=====\\nPlease decommission with the device using a controller:\\n  1: Decommission successful\\n'
    '  2: Decommission Failed\\nPlease enter a number for an option above: "; read b; echo "DECOMMISSION_ANSWER=$b"')
SIMULATED_RULES = [{"match": "Please commission", "choose": "(?i)^pairing successful$"},
                   {"match": "Please decommission", "choose": "(?i)^decommission successful$"}]
SIMULATED_ACTIONS = [
    {"match": "Please commission", "before": [["pairing", "code", "{node}", "@pairing_code"]],
     "after": [["onoff", "on", "{node}", "1"]]},
    {"match": "Please decommission", "before": [["pairing", "unpair", "{node}"]]}]


class FakeController:
    """Records what the driver asked the controller to do, and what the th-cli side had printed by then."""

    def __init__(self, fail_on=None):
        self.binary, self.fail_on, self.calls = "/apps/chip-tool", fail_on, []
        self.node_id = 1
        self.real = Controller("/apps/chip-tool", "/apps", 1)

    def expand(self, args, code):
        return self.real.expand(args, code)

    def run(self, args):
        self.calls.append(args)
        return (False, "boom") if args[:2] == self.fail_on else (True, "ok")


class SimulatedController(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.controller = FakeController()
        self.driver = PromptDriver(FakeTh(), Results(), type("D", (), {"log_path": None})(), self.controller)
        self.driver.abort_settle_s = 0

    def run_th(self, body=SIMULATED_TH, rules=SIMULATED_RULES, actions=SIMULATED_ACTIONS):
        path = os.path.join(self.tmp, "fake-th-cli.sh")
        with open(path, "w") as f:
            f.write(body)
        return self.driver.run(["bash", path], rules, 30, idle=10, actions=actions)

    def test_finds_the_pairing_code_in_the_th_output(self):
        out = "Node ID: 0x4b6a25a05d68df66\n- Manual Pairing Code: 34970112332\n"
        self.assertEqual(find_pairing_code(out), "34970112332")
        self.assertEqual(find_pairing_code("Manual Pairing Code: 1\nManual Pairing Code: 22"), "22")  # the latest
        self.assertIsNone(find_pairing_code("nothing here"))

    def test_commissions_with_the_printed_code_then_answers_then_sends_on_and_finally_unpairs(self):
        out, _, why = self.run_th()
        self.assertEqual(why, "")
        self.assertEqual(self.controller.calls, [["pairing", "code", "1", "34970112332"], ["onoff", "on", "1", "1"],
                                                 ["pairing", "unpair", "1"]])
        self.assertIn("COMMISSION_ANSWER=1", out)     # 'Pairing successful', not 'Pairing Failed'
        self.assertIn("DECOMMISSION_ANSWER=1", out)

    def test_a_failing_controller_command_stops_the_run_and_does_not_answer_the_prompt(self):
        self.controller.fail_on = ["pairing", "code"]
        out, _, why = self.run_th()
        self.assertTrue(why.startswith("CONTROLLER:"), why)
        self.assertIn("pairing code 1 34970112332", why)
        self.assertNotIn("COMMISSION_ANSWER", out)

    def test_missing_pairing_code_is_reported(self):
        _, _, why = self.run_th(body=SIMULATED_TH.replace("Manual Pairing Code", "Something Else"))
        self.assertIn("Manual Pairing Code was not found", why)

    def test_actions_without_a_controller_section_stop_the_run(self):
        self.driver.controller = None
        _, _, why = self.run_th()
        self.assertIn('no "controller" section', why)

    def test_prompts_without_an_action_are_answered_as_before(self):
        out, _, why = self.run_th(actions=None)
        self.assertEqual(why, "")
        self.assertEqual(self.controller.calls, [])
        self.assertIn("COMMISSION_ANSWER=1", out)


class LockFile(unittest.TestCase):
    def test_a_lock_file_that_cannot_be_opened_is_a_controlled_error_naming_the_file(self):
        from th_sanity.lock import LockError, acquire_lock
        with self.assertRaises(LockError) as cm:
            acquire_lock("/nonexistent-dir/th-sanity.lock")
        self.assertIn("/nonexistent-dir/th-sanity.lock", str(cm.exception))

    def test_the_lock_file_is_usable_by_every_operator_of_the_host(self):
        from th_sanity.lock import acquire_lock
        path = os.path.join(tempfile.mkdtemp(), "th-sanity.lock")
        old = os.umask(0o077)  # a restrictive umask must not narrow the mode
        try:
            fh = acquire_lock(path)
        finally:
            os.umask(old)
            fh.close()
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o666)


class AsciiFallback(unittest.TestCase):
    """With a non-UTF-8 stdout the harness prints +, x and - and plain ASCII everywhere else."""

    def test_the_live_status_line_is_cut_with_three_dots_when_unicode_is_unavailable(self):
        from th_sanity import console

        class AsciiStream(io.StringIO):
            def write(self, text):
                text.encode("ascii")  # what a real ASCII terminal does
                return super().write(text)
        stream = AsciiStream()
        live = console.LiveStatus(lambda: "x" * 500, stream=stream)
        with mock.patch.object(console, "UNICODE", False):
            live._draw()
        self.assertTrue(stream.getvalue().endswith("..."), stream.getvalue()[-10:])

    def test_the_summary_header_uses_an_ascii_separator_when_unicode_is_unavailable(self):
        from th_sanity import console, report
        s = make_session()
        s.record("a", "cli", PASS)
        out = io.StringIO()
        with mock.patch.object(console, "UNICODE", False), mock.patch("sys.stdout", out):
            report._print_summary(s, True, [], [])
        out.getvalue().encode("ascii")  # would raise UnicodeEncodeError
        self.assertIn("Summary  -  ", out.getvalue())


class ControllerBinary(unittest.TestCase):
    def test_check_says_what_is_wrong_with_the_path(self):
        d = tempfile.mkdtemp()
        self.assertIn("directory", Controller(d, d).check())
        self.assertIn("not found", Controller(os.path.join(d, "chip-tool"), d).check())
        path = os.path.join(d, "chip-tool")
        open(path, "w").close()
        self.assertIn("not executable", Controller(path, d).check())
        os.chmod(path, 0o755)
        self.assertIsNone(Controller(path, d).check())

    def test_expand_substitutes_node_and_requires_a_known_pairing_code(self):
        c = Controller("/x/chip-tool", "/x", node_id=7)
        self.assertEqual(c.expand(["pairing", "code", "{node}", "@pairing_code"], "123"), ["pairing", "code", "7", "123"])
        self.assertIsNone(c.expand(["pairing", "code", "{node}", "@pairing_code"], None))
        self.assertEqual(c.expand(["onoff", "on", "{node}", "1"], None), ["onoff", "on", "7", "1"])

    def test_every_command_and_its_output_is_logged_and_a_nonzero_exit_is_a_failure(self):
        d = tempfile.mkdtemp()
        done = type("R", (), {"returncode": 1, "stdout": "partial", "stderr": "error text"})()
        c = Controller("/x/chip-tool", d, runner=lambda *a, **k: done)
        c.log_path = os.path.join(d, "controller.log")
        ok, text = c.run(["pairing", "code", "1", "123"])
        self.assertFalse(ok)
        self.assertIn("error text", text)
        logged = open(c.log_path).read()
        self.assertIn("$ /x/chip-tool pairing code 1 123", logged)
        self.assertIn("exit code: 1", logged)


if __name__ == "__main__":
    unittest.main()
