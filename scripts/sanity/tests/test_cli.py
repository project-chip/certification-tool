import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import fakes  # noqa: F401  (sets sys.path)
from test_core import VERSION_OUTPUT
from th_sanity import cli
from th_sanity.backend import Containers
from th_sanity.dut import DutError, DutManager
from th_sanity.thcli import ThCli

NAME = "fake-dut-for-sanity-cli-tests"


class StartupSafety(unittest.TestCase):
    """What happens at startup when a DUT app is already running, and the other start-up gates."""
    RUNNING = [(4242, "/home/u/apps/chip-all-clusters-app --wifi")]

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.manifest = os.path.join(self.tmp, "manifest.json")
        with open(self.manifest, "w") as f:
            json.dump({"dut_profiles": {"d": {"binary": NAME, "wipe": ""}}, "apps_dir": self.tmp, "suites": []}, f)
        self.out = os.path.join(self.tmp, "out")
        # main() takes a real per-host lock; several calls in one process would collide with each other
        for target, value in (("acquire_lock", mock.Mock()), ("wait_for_containers", Containers(usable=True))):
            patcher = mock.patch.object(cli, target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def main(self, *args, running=None, after=None):
        """Run cli.main with the process list scripted: `running` at startup, `after` once it was asked to stop."""
        calls = {"n": 0}

        def find_running(_self):
            calls["n"] += 1
            return running if calls["n"] == 1 else (after if after is not None else [])
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), \
                mock.patch.object(cli, "PHASES", []), mock.patch.object(cli.preclean, "preclean"), \
                mock.patch.object(DutManager, "find_running", find_running), \
                mock.patch.object(DutManager, "stop") as stop, \
                mock.patch.object(ThCli, "run", return_value=(0, VERSION_OUTPUT)):
            code = cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--version-label", "v2.16-beta3", "--color", "never", *args])
        self.stop = stop
        return code, out.getvalue(), err.getvalue()

    def test_refuses_to_start_and_stops_nothing(self):
        code, _, err = self.main("--yes", running=self.RUNNING)
        self.assertEqual(code, 2)
        self.stop.assert_not_called()
        self.assertIn("pid 4242", err)
        self.assertIn("--kill-existing", err)
        self.assertIn("Nothing was changed", err)
        self.assertFalse(os.path.exists(self.out))

    def test_kill_existing_stops_it_and_records_which_process(self):
        code, _, _ = self.main("--yes", "--kill-existing", running=self.RUNNING)
        self.assertEqual(code, 0)
        self.stop.assert_called()
        report = json.load(open(os.path.join(self.out, os.listdir(self.out)[0], "report.json")))
        step = next(s for s in report["steps"] if s["id"] == "stop-existing-dut")
        self.assertEqual(step["status"], "PASS")
        self.assertIn("pid 4242", step["detail"])

    def test_kill_existing_that_does_not_work_is_a_failed_step(self):
        code, _, _ = self.main("--yes", "--kill-existing", running=self.RUNNING, after=self.RUNNING)
        self.assertEqual(code, 1)
        report = json.load(open(os.path.join(self.out, os.listdir(self.out)[0], "report.json")))
        self.assertEqual(next(s for s in report["steps"] if s["id"] == "stop-existing-dut")["status"], "FAIL")

    def test_nothing_running_starts_normally_without_kill_existing(self):
        code, _, _ = self.main("--yes", running=[])
        self.assertEqual(code, 0)

    def run_main(self, version_text, *args):
        """cli.main with `th-cli --version` returning version_text and no phases, so only the start-up logic runs."""
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), \
                mock.patch.object(cli, "PHASES", []), mock.patch.object(cli.preclean, "preclean"), \
                mock.patch.object(DutManager, "find_running", return_value=[]), \
                mock.patch.object(ThCli, "run", return_value=(0, version_text)):
            code = cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes", "--color", "never", *args])
        report = json.load(open(os.path.join(self.out, sorted(os.listdir(self.out))[-1], "report.json")))
        return code, out.getvalue(), report

    def test_a_label_that_does_not_match_the_th_under_test_fails_the_run(self):
        from test_core import VERSION_OUTPUT
        code, out, report = self.run_main(VERSION_OUTPUT, "--version-label", "v2.17-beta1")
        self.assertEqual(code, 1)
        step = next(s for s in report["steps"] if s["id"] == "th-version-matches-label")
        self.assertEqual(step["status"], "FAIL")
        self.assertIn("v2.17-beta1", step["detail"])
        self.assertIn("v2.16-beta3+winter2026", step["detail"])
        self.assertEqual(report["th_versions"]["th"], "v2.16-beta3+winter2026")
        self.assertIn("TH under test: v2.16-beta3+winter2026 (sha 4606147-local, SDK 5741ad7)", out)

    def test_a_matching_label_or_no_label_is_fine_and_the_real_version_is_in_the_report(self):
        from test_core import VERSION_OUTPUT
        code, _, report = self.run_main(VERSION_OUTPUT, "--version-label", "v2.16-beta3")
        self.assertEqual(code, 0)
        self.assertFalse(any(s["id"] == "th-version-matches-label" for s in report["steps"]))
        code, _, report = self.run_main(VERSION_OUTPUT)
        self.assertEqual((code, report["version"]), (0, "v2.16-beta3+winter2026"))

    def test_an_unreadable_th_version_fails_the_run_because_the_label_cannot_be_verified(self):
        code, _, report = self.run_main("", "--version-label", "v2.17-beta1")
        self.assertEqual(code, 1)
        self.assertEqual(report["th_versions"], {})
        step = next(s for s in report["steps"] if s["id"] == "th-version-readable")
        self.assertEqual(step["status"], "FAIL")
        self.assertIn("v2.17-beta1", step["detail"])

    def test_a_failing_version_command_fails_the_run_even_without_a_label(self):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()), \
                mock.patch.object(cli, "PHASES", []), mock.patch.object(cli.preclean, "preclean"), \
                mock.patch.object(DutManager, "find_running", return_value=[]), \
                mock.patch.object(ThCli, "run", return_value=(1, "connection refused")):
            code = cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes", "--color", "never"])
        report = json.load(open(os.path.join(self.out, sorted(os.listdir(self.out))[-1], "report.json")))
        self.assertEqual(code, 1)
        self.assertIn("failed (rc=1)", next(s for s in report["steps"] if s["id"] == "th-version-readable")["detail"])

    def test_a_phase_that_crashes_still_writes_the_report_with_a_failure(self):
        def crash(_s):
            raise PermissionError("[Errno 13] Permission denied: '/custom/Test_TC_X.yaml'")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                mock.patch.object(cli, "PHASES", [("cli", "CLI commands", crash)]), mock.patch.object(cli.preclean, "preclean"), \
                mock.patch.object(cli.preclean, "final_cleanup") as cleanup, \
                mock.patch.object(DutManager, "find_running", return_value=[]), \
                mock.patch.object(ThCli, "run", return_value=(0, VERSION_OUTPUT)):
            code = cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes", "--color", "never"])
        report = json.load(open(os.path.join(self.out, sorted(os.listdir(self.out))[-1], "report.json")))
        step = next(s for s in report["steps"] if s["id"] == "harness-exception")
        self.assertEqual((code, step["status"]), (1, "FAIL"))
        self.assertIn("PermissionError", step["detail"])
        cleanup.assert_called_once()  # and the cleanup still ran

    def test_a_cleanup_that_crashes_does_not_cost_the_report(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                mock.patch.object(cli, "PHASES", []), mock.patch.object(cli.preclean, "preclean"), \
                mock.patch.object(cli.preclean, "final_cleanup", side_effect=OSError("disk gone")), \
                mock.patch.object(DutManager, "find_running", return_value=[]), \
                mock.patch.object(ThCli, "run", return_value=(0, VERSION_OUTPUT)):
            code = cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes", "--color", "never"])
        report = json.load(open(os.path.join(self.out, sorted(os.listdir(self.out))[-1], "report.json")))
        self.assertEqual(code, 1)
        self.assertIn("cleanup-failed", [s["id"] for s in report["steps"]])

    def test_a_busy_test_engine_is_refused_so_the_final_cleanup_cannot_cancel_someone_elses_test(self):
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err), \
                mock.patch.object(cli, "PHASES", []), mock.patch.object(cli.preclean, "preclean"), \
                mock.patch.object(cli.preclean, "final_cleanup") as cleanup, \
                mock.patch.object(DutManager, "find_running", return_value=[]), \
                mock.patch.object(ThCli, "runner_state", return_value="running"):
            code = cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes", "--color", "never"])
        self.assertEqual(code, 2)
        self.assertIn("not idle (state: running)", err.getvalue())
        cleanup.assert_not_called()

    def test_a_dry_run_does_not_care_whether_the_engine_is_busy(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                mock.patch.object(cli, "PHASES", []), mock.patch.object(cli.preclean, "preclean"), \
                mock.patch.object(DutManager, "find_running", return_value=[]), \
                mock.patch.object(ThCli, "run", return_value=(0, VERSION_OUTPUT)), \
                mock.patch.object(ThCli, "runner_state", return_value="running"):
            code = cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--dry-run", "--color", "never"])
        self.assertEqual(code, 0)

    def test_a_lock_file_that_cannot_be_opened_is_a_clean_refusal(self):
        from th_sanity.lock import LockError
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()), \
                mock.patch.object(cli, "acquire_lock", side_effect=LockError("cannot open the lock file /tmp/th-sanity.lock")), \
                mock.patch.object(DutManager, "find_running", return_value=[]):
            code = cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes"])
        self.assertEqual(code, 2)
        self.assertIn("cannot open the lock file", err.getvalue())

    def test_only_rejects_unknown_ids_and_lists_the_valid_ones(self):
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes", "--only", "nope"])
        self.assertEqual(code, 2)
        self.assertIn("nope", err.getvalue())

    def test_only_runs_the_focused_phase_creates_a_project_and_is_marked_not_a_release_verdict(self):
        seen = {}
        with open(self.manifest) as f:
            m = json.load(f)
        m["suites"] = [{"id": "a", "suite": "S", "test": "T"}, {"id": "b", "suite": "S", "test": "T", "depends_on": "a"},
                       {"id": "c", "suite": "S", "test": "T"}]
        json.dump(m, open(self.manifest, "w"))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                mock.patch.object(cli.preclean, "preclean"), mock.patch.object(DutManager, "find_running", return_value=[]), \
                mock.patch.object(ThCli, "run", return_value=(0, VERSION_OUTPUT)), \
                mock.patch.object(cli.cli_commands, "create_project",
                                  side_effect=lambda s: (seen.setdefault("project", True), setattr(s, "project_id", 1))), \
                mock.patch.object(cli.suites, "run", side_effect=lambda s: seen.setdefault("only", set(s.only))):
            cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes", "--only", "b", "--color", "never"])
        self.assertEqual(seen["only"], {"a", "b"})  # b depends on a; c is not run
        self.assertTrue(seen["project"])
        report = json.load(open(os.path.join(self.out, sorted(os.listdir(self.out))[-1], "report.json")))
        self.assertEqual(report["focused"], ["a", "b"])
        self.assertIn("NOT a release verdict", open(os.path.join(self.out, sorted(os.listdir(self.out))[-1], "report.md")).read())

    def test_only_accepts_a_test_id_or_a_suite_name_and_is_case_insensitive(self):
        entries = [{"id": "a", "suite": "Old Suite", "test": "TC_X_1"}, {"id": "b", "suite": "Old Suite", "test": "TC_X_1",
                                                                       "depends_on": "a"},
                   {"id": "c", "suite": "Other", "test": "TC_Y_2"}]
        self.assertEqual(cli.resolve_only(entries, ["tc_y_2"]), ({"c"}, []))
        self.assertEqual(cli.resolve_only(entries, ["OLD SUITE"]), ({"a", "b"}, []))   # a suite name selects its entries
        self.assertEqual(cli.resolve_only(entries, ["b"]), ({"a", "b"}, []))            # the dependency is added
        self.assertEqual(cli.resolve_only(entries, ["c", "nope"]), ({"c"}, ["nope"]))

    def test_phase_names_are_validated_and_run_in_execution_order(self):
        self.assertEqual(cli.resolve_phases(["custom", "cli"]), (["cli", "custom"], []))
        self.assertEqual(cli.resolve_phases(["cli", "bogus"]), (["cli"], ["bogus"]))

    def test_list_prints_what_only_and_phase_accept_without_asking_the_backend(self):
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(cli, "wait_for_containers", side_effect=AssertionError("backend asked")):
            code = cli.main(["--manifest", self.manifest, "--list"])
        self.assertEqual(code, 0)
        self.assertIn("--phase takes: cli, coverage, suites, custom, executions", out.getvalue())

    def test_phase_runs_only_the_chosen_phases_and_the_report_says_so(self):
        ran = []
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                mock.patch.object(cli.preclean, "preclean"), mock.patch.object(DutManager, "find_running", return_value=[]), \
                mock.patch.object(ThCli, "run", return_value=(0, VERSION_OUTPUT)), \
                mock.patch.object(cli.cli_commands, "run", side_effect=lambda s: ran.append("cli")), \
                mock.patch.object(cli.custom, "run", side_effect=lambda s: ran.append("custom")), \
                mock.patch.object(cli.suites, "run", side_effect=lambda s: ran.append("suites")):
            cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes", "--phase", "custom,cli", "--color", "never"])
        self.assertEqual(ran, ["cli", "custom"])
        run_dir = os.path.join(self.out, sorted(os.listdir(self.out))[-1])
        self.assertEqual(json.load(open(os.path.join(run_dir, "report.json")))["phases"], ["cli", "custom"])
        self.assertIn("--phase cli, custom", open(os.path.join(run_dir, "report.md")).read())

    def test_phase_executions_without_suites_is_refused(self):
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes", "--phase", "executions"])
        self.assertEqual(code, 2)
        self.assertIn("needs 'suites'", err.getvalue())

    def test_a_focused_run_does_nothing_when_the_project_cannot_be_created(self):
        ran = []
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                mock.patch.object(cli.preclean, "preclean"), mock.patch.object(DutManager, "find_running", return_value=[]), \
                mock.patch.object(ThCli, "run", return_value=(0, VERSION_OUTPUT)), \
                mock.patch.object(cli.cli_commands, "create_project"), \
                mock.patch.object(cli.suites, "run", side_effect=lambda s: ran.append(1)):
            cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes", "--only", "a", "--color", "never"])
        self.assertEqual(ran, [])

    def test_a_second_run_is_refused_while_another_holds_the_lock(self):
        from th_sanity.lock import LockHeld
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()), \
                mock.patch.object(cli, "acquire_lock", side_effect=LockHeld("another sanity run is in progress (pid 99)")), \
                mock.patch.object(DutManager, "find_running", return_value=[]):
            code = cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes"])
        self.assertEqual(code, 2)
        self.assertIn("pid 99", err.getvalue())
        self.assertIn("Nothing was changed", err.getvalue())
        self.assertFalse(os.path.exists(self.out))

    def test_dry_run_and_list_suites_do_not_need_the_lock(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                mock.patch.object(cli, "acquire_lock", side_effect=AssertionError("lock must not be taken")), \
                mock.patch.object(cli, "PHASES", []), mock.patch.object(cli.preclean, "preclean"), \
                mock.patch.object(ThCli, "run", return_value=(0, VERSION_OUTPUT)):
            self.assertEqual(cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--dry-run"]), 0)

    def test_keep_project_flag_reaches_the_cleanup(self):
        seen = {}
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                mock.patch.object(cli, "acquire_lock"), mock.patch.object(cli, "PHASES", []), \
                mock.patch.object(cli.preclean, "preclean"), mock.patch.object(DutManager, "find_running", return_value=[]), \
                mock.patch.object(cli.preclean, "final_cleanup", side_effect=lambda s, keep: seen.setdefault("keep", keep)), \
                mock.patch.object(ThCli, "run", return_value=(0, VERSION_OUTPUT)):
            cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes"])
            cli.main(["--manifest", self.manifest, "--out-dir", self.out + "2", "--yes", "--keep-project", "always"])
        self.assertEqual(seen["keep"], "auto")  # first call wins in setdefault: the default is auto

    def test_dry_run_neither_refuses_nor_stops(self):
        code, _, _ = self.main("--dry-run", running=self.RUNNING)
        self.assertEqual(code, 0)
        self.stop.assert_not_called()

    def test_an_unreadable_process_list_refuses_to_start(self):
        def boom(_self):
            raise DutError("cannot list running processes with `ps`: nope")
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()), mock.patch.object(DutManager, "find_running", boom):
            code = cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes", "--color", "never"])
        self.assertEqual(code, 2)
        self.assertIn("Cannot tell whether a DUT app is already running", err.getvalue())

    def test_confirmation_screen_names_the_apps_that_will_be_stopped(self):
        out = io.StringIO()
        with redirect_stdout(out), mock.patch("builtins.input", return_value=""):
            ok = cli.confirm_start([(4242, "/home/u/apps/chip-all-clusters-app --wifi")])
        text = out.getvalue()
        self.assertTrue(ok)
        self.assertIn("pid 4242: /home/u/apps/chip-all-clusters-app --wifi", text)
        self.assertIn("will be stopped", text)

    def test_confirmation_screen_when_nothing_is_running(self):
        out = io.StringIO()
        with redirect_stdout(out), mock.patch("builtins.input", return_value=""):
            cli.confirm_start([])
        self.assertIn("No DUT app is running", out.getvalue())

    def test_confirmation_answers(self):
        for answer, expected in (("", True), ("y", True), ("n", False), ("no", False), ("garbage", False)):
            with redirect_stdout(io.StringIO()), mock.patch("builtins.input", return_value=answer):
                self.assertEqual(cli.confirm_start([]), expected, answer)
        for exc in (EOFError, KeyboardInterrupt):
            with redirect_stdout(io.StringIO()), mock.patch("builtins.input", side_effect=exc):
                self.assertFalse(cli.confirm_start([]))

    def test_without_a_terminal_and_without_yes_it_refuses(self):
        with mock.patch("sys.stdin") as stdin:
            stdin.isatty.return_value = False
            code, _, err = self.main(running=[])
        self.assertEqual(code, 2)
        self.assertIn("--yes", err)


class BackendDown(unittest.TestCase):
    """The TH containers are checked with `docker ps` before anything else: one refusal that names the container."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.manifest = os.path.join(self.tmp, "manifest.json")
        json.dump({"dut_profiles": {"d": {"binary": NAME, "wipe": ""}}, "apps_dir": self.tmp, "suites": []},
                  open(self.manifest, "w"))
        self.out = os.path.join(self.tmp, "out")
        self.th_calls = []

    def main(self, *args, containers=None, api=(1, "Error: All connection attempts failed")):
        def run(_self, argv, timeout=120, env=None):
            self.th_calls.append(list(argv))
            return api if argv[:2] == ["test-runner-status", "--json"] else (0, "")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch.object(ThCli, "run", run), \
                mock.patch.object(cli, "wait_for_containers", return_value=containers), \
                mock.patch.object(cli, "acquire_lock", side_effect=AssertionError("must not get that far")), \
                mock.patch.object(DutManager, "find_running", side_effect=AssertionError("must not get that far")):
            code = cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes", "--color", "never", *args])
        return code, out.getvalue(), err.getvalue()

    def test_when_nothing_is_started_the_refusal_is_exactly_two_lines(self):
        nothing = Containers(usable=True, rows=[], problems=["proxy: no such container (was the TH started? ./scripts/start.sh)",
                                                          "db: no such container (was the TH started? ./scripts/start.sh)",
                                                          "backend: no such container (was the TH started? ./scripts/start.sh)"])
        code, out, err = self.main(containers=nothing)
        self.assertEqual(code, 2)
        self.assertEqual(err.splitlines(), [" The TH is not running, so nothing was started.", " Start it with ./scripts/start.sh"])
        self.assertFalse(os.path.exists(self.out))
        self.assertEqual(self.th_calls, [])  # th-cli is not even run: the containers decide

    def test_stopped_containers_count_as_nothing_started_too(self):
        stopped = [{"name": f"certification-tool-{s}-1", "status": "Exited (0) 2 hours ago", "service": s} for s in ("proxy", "db", "backend")]
        code, _, err = self.main(containers=Containers(usable=True, rows=stopped, problems=["backend: not running (...)"]))
        self.assertEqual(code, 2)
        self.assertEqual(len(err.splitlines()), 2)

    def test_when_only_some_containers_are_down_the_refusal_names_them_between_the_two_lines(self):
        rows = [{"name": "certification-tool-proxy-1", "status": "Up 2 hours", "service": "proxy"},
                {"name": "certification-tool-db-1", "status": "Up 2 hours", "service": "db"},
                {"name": "certification-tool-backend-1", "status": "Exited (1) 3 minutes ago", "service": "backend"}]
        problem = "backend: not running (certification-tool-backend-1: Exited (1) 3 minutes ago)"
        code, _, err = self.main(containers=Containers(usable=True, rows=rows, problems=[problem]))
        self.assertEqual(code, 2)
        self.assertEqual(err.splitlines(), [" The TH is not running, so nothing was started.", f"   - {problem}",
                                            " Start it with ./scripts/start.sh"])

    def test_dry_run_and_list_suites_are_refused_the_same_way(self):
        for flag in ("--dry-run", "--list-suites"):
            code, _, err = self.main(flag, containers=Containers(usable=True, rows=[], problems=["proxy: no such container"]))
            self.assertEqual(code, 2, flag)
            self.assertIn("The TH is not running, so nothing was started.", err, flag)

    def test_when_docker_cannot_be_queried_the_api_is_asked_once_and_the_user_is_told(self):
        unusable = Containers(usable=False, detail="permission denied while trying to connect to the Docker daemon socket")
        code, out, err = self.main(containers=unusable)  # the API does not answer either
        self.assertEqual(code, 2)
        self.assertIn("Cannot check the containers with `docker ps` (permission denied", out)
        self.assertIn("The TH backend is not reachable", err)
        self.assertIn("All connection attempts failed", err)
        self.assertEqual([c[0] for c in self.th_calls], ["test-runner-status"])

    def test_the_wait_option_is_forwarded_to_the_container_check(self):
        seen = {}
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                mock.patch.object(cli, "wait_for_containers",
                                  side_effect=lambda wait_s, notify=None: seen.update(wait=wait_s) or Containers(usable=True, problems=["x"])):
            cli.main(["--manifest", self.manifest, "--out-dir", self.out, "--yes", "--wait-backend", "90"])
        self.assertEqual(seen["wait"], 90)


class StopsWhenTheApiDoesNotAnswer(unittest.TestCase):
    """Containers up, API silent: test-runner-status is the failing test, and the run stops there."""

    def test_the_run_stops_after_phase_one_and_says_what_was_not_run(self):
        from th_sanity.phases import cli_commands
        from th_sanity.session import StopRun
        import fakes
        th = fakes.FakeTh()
        th.handler = lambda a: (1, "Error: All connection attempts failed") if a[0] == "test-runner-status" else (0, "ok")
        s = fakes.make_session(th=th)
        with self.assertRaises(StopRun) as cm, redirect_stdout(io.StringIO()):
            cli_commands.run(s)
        self.assertIn("test-runner-status", str(cm.exception))
        ids = [x["id"] for x in s.results.steps]
        self.assertEqual(ids, ["version", "test-runner-status", "doctor"])  # nothing after it ran
        self.assertEqual(s.results.steps[1]["status"], "FAIL")

    def test_main_records_the_remaining_steps_as_not_run_and_still_writes_the_report(self):
        tmp = tempfile.mkdtemp()
        manifest = os.path.join(tmp, "m.json")
        json.dump({"dut_profiles": {}, "suites": []}, open(manifest, "w"))

        def stop(s):
            from th_sanity.session import StopRun
            raise StopRun("the backend does not answer")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                mock.patch.object(cli, "PHASES", [("cli", "CLI commands", stop)]), mock.patch.object(cli.preclean, "preclean"), \
                mock.patch.object(cli, "acquire_lock"), mock.patch.object(cli, "wait_for_containers", return_value=Containers(usable=True)), \
                mock.patch.object(DutManager, "find_running", return_value=[]), mock.patch.object(ThCli, "run", return_value=(0, VERSION_OUTPUT)):
            code = cli.main(["--manifest", manifest, "--out-dir", os.path.join(tmp, "o"), "--yes", "--color", "never", "--live", "never"])
        self.assertEqual(code, 1)
        report = json.load(open(os.path.join(tmp, "o", sorted(os.listdir(os.path.join(tmp, "o")))[-1], "report.json")))
        step = next(x for x in report["steps"] if x["id"] == "remaining-steps-not-run")
        self.assertEqual(step["status"], "NOT_RUN")
        self.assertIn("the backend does not answer", step["detail"])


if __name__ == "__main__":
    unittest.main()
