"""scripts/check.py and scripts/verify_assets.py: the checks themselves can fail."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import support
from support import TempDirCase, run, write

import check
import verify_assets
from tla_env import SetupError

CHECK = support.ROOT / "scripts" / "check.py"
GOOD, BAD = check.Result(ok=True, output="fine"), check.Result(ok=False, output="it broke")


class Quiet(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.stdout = self.capture("sys.stdout")
        self.stderr = self.capture("sys.stderr")

    def capture(self, stream: str) -> io.StringIO:
        patcher = mock.patch(stream, new_callable=io.StringIO)
        self.addCleanup(patcher.stop)
        return patcher.start()


class Steps(Quiet):
    def steps(self, **results: check.Result | Exception) -> int:
        def step(result: check.Result | Exception) -> check.Result:
            if isinstance(result, Exception):
                raise result
            return result
        table = {name: (name, lambda r=result: step(r)) for name, result in results.items()}
        with mock.patch.dict(check.STEPS, table, clear=True):
            return check.run_steps(list(results))

    def test_every_step_runs_and_one_failure_fails_the_run(self) -> None:
        self.assertEqual(self.steps(a=GOOD, b=GOOD), 0)
        self.assertEqual(self.steps(a=GOOD, b=BAD, c=GOOD), 1)
        self.assertIn("[ok  ] c", self.stdout.getvalue())
        self.assertIn("it broke", self.stdout.getvalue())
        self.assertIn("FAILED: b", self.stdout.getvalue())
        self.assertNotIn("fine", self.stdout.getvalue())

    def test_a_missing_tool_is_a_setup_error_not_a_pass(self) -> None:
        self.assertEqual(self.steps(a=SetupError("ruff isn't installed"), b=GOOD), 2)
        self.assertIn("ruff isn't installed", self.stderr.getvalue())

    def test_tiers_and_list(self) -> None:
        for tier, steps in check.TIERS.items():
            self.assertLessEqual(set(steps), set(check.STEPS), tier)
        self.assertEqual(check.main(["--list"]), 0)
        self.assertIn("coverage", self.stdout.getvalue())
        with mock.patch.object(check, "run_steps", return_value=0) as chosen:
            check.main([])
            check.main(["full"])
            check.main(["--only", "lint", "types"])
        self.assertEqual([c.args[0] for c in chosen.call_args_list],
                         [check.TIERS["fast"], check.TIERS["full"], ["lint", "types"]])

    def test_bad_arguments(self) -> None:
        self.assertExit(run(CHECK, "everything"), 2)


class Rules(Quiet):
    def in_folder(self, name: str, text: str) -> None:
        write(self.tmp / name, text)
        for target, value in (("ROOT", self.tmp), ("CODE", (self.tmp,)), ("TESTS", self.tmp / "none")):
            patcher = mock.patch.object(check, target, value)
            self.addCleanup(patcher.stop)
            patcher.start()

    def test_suppressions_are_found_in_comments_only(self) -> None:
        self.in_folder("a.py", 'x = "# noqa"\ny = 1  # NOQA: E501\nz = 2  # type: ignore[misc]\n# plain\n')
        r = check.suppressions()
        self.assertFalse(r.ok)
        self.assertEqual([line.split(": ")[0] for line in r.output.splitlines()], ["a.py:2", "a.py:3"])
        self.in_folder("a.py", 'x = "# noqa"\n')
        self.assertTrue(check.suppressions().ok)

    def test_python39_refuses_newer_grammar(self) -> None:
        self.in_folder("a.py", "match 1:\n    case 1:\n        pass\n")
        with mock.patch.object(check, "vermin", return_value=GOOD):
            r = check.python39()
            self.assertFalse(r.ok)
            self.assertIn("a.py", r.output)
            self.in_folder("a.py", "x = 1\n")
            self.assertTrue(check.python39().ok)
        with mock.patch.object(check, "vermin", return_value=BAD):
            self.assertFalse(check.python39().ok)

    def test_coverage_floor_is_for_each_file(self) -> None:
        report = {"files": {"a.py": {"summary": {"percent_covered": 100.0}},
                            "b.py": {"summary": {"percent_covered": 89.9}},
                            "c.py": {"summary": {"percent_covered": 90.0}}}}
        self.assertEqual(check.below_floor(report), ["b.py: 89.9% covered, the floor is 90%"])

    def test_missing_tools(self) -> None:
        for name, call in (("ruff", check.lint), ("vermin", lambda: check.vermin("x"))):
            gone = check.Result(ok=False, output=f"No module named {name}\nNo module named '{name}'")
            with mock.patch.object(check, "run", return_value=gone), self.assertRaises(SetupError) as e:
                call()
            self.assertIn("--require-hashes", str(e.exception))

    def test_one_failure_among_several_commands_fails_the_step(self) -> None:
        with mock.patch.object(check, "tool", side_effect=[GOOD, BAD, GOOD]):
            self.assertEqual(check.types(), check.Result(ok=False, output="it broke"))
        with mock.patch.object(check, "tool", side_effect=[GOOD, GOOD, GOOD]):
            self.assertTrue(check.types().ok)

    def test_run_reports_the_exit_code_and_both_streams(self) -> None:
        r = check.run([sys.executable, "-c", "import sys; print('a'); sys.exit('b')"])
        self.assertEqual((r.ok, sorted(r.output.split())), (False, ["a", "b"]))


class WithoutTlc(Quiet):
    def setUp(self) -> None:
        super().setUp()
        patched = mock.patch.object(check, "need_yaml")  # the compat tier runs these with nothing installed
        patched.start()
        self.addCleanup(patched.stop)

    def test_the_full_tier_does_not_pass_without_tlc(self) -> None:
        with mock.patch.dict(os.environ, {"AUSPEX_TOOLS": str(self.tmp)}), \
                mock.patch.object(check, "find_java", return_value=None):
            for step in (check.tests, check.assets, check.coverage):
                with self.assertRaises(SetupError) as e:
                    step()
                self.assertIn("Java 11+, tla2tools.jar, CommunityModules-deps.jar", str(e.exception))

    def test_unit_hides_the_tools(self) -> None:
        with mock.patch.object(check, "run", return_value=GOOD) as ran:
            check.unit()
        self.assertNotEqual(ran.call_args.args[1]["AUSPEX_TOOLS"], os.environ.get("AUSPEX_TOOLS"))


class CoverageStep(Quiet):
    def coverage(self, percent: float, *, combined: check.Result = GOOD) -> check.Result:
        def tool(module: str, *args: str | Path, env: dict[str, str]) -> check.Result:
            self.assertEqual(module, "coverage")
            self.assertIn("COVERAGE_FILE", env)
            if args[0] == "json":
                report = {"files": {"a.py": {"summary": {"percent_covered": percent}}}}
                write(Path(args[-1]), json.dumps(report))
            return combined if args[0] == "combine" else GOOD
        with mock.patch.object(check, "need_tlc"), mock.patch.object(check, "need_yaml"), \
                mock.patch.object(check, "tool", tool), \
                mock.patch.object(check, "run", return_value=GOOD) as ran:
            result = check.coverage()
        self.assertEqual(len(ran.call_args_list), len(check.test_files()) + 1)  # and the asset check
        self.assertTrue(all("COVERAGE_FILE" in call.args[1] for call in ran.call_args_list))
        return result

    def test_floor(self) -> None:
        self.assertTrue(self.coverage(95).ok)
        low = self.coverage(50)
        self.assertFalse(low.ok)
        self.assertIn("a.py: 50.0% covered", low.output)
        self.assertFalse(self.coverage(95, combined=BAD).ok)

    def test_failed_tests_stop_it(self) -> None:
        with mock.patch.object(check, "need_tlc"), mock.patch.object(check, "need_yaml"), \
                mock.patch.object(check, "tool", return_value=GOOD), \
                mock.patch.object(check, "run", side_effect=[GOOD, BAD, *[GOOD] * 20]):
            self.assertFalse(check.coverage().ok)

    def test_every_test_file_is_run_once(self) -> None:
        names = [str(cmd[-1]) for cmd in check.test_files()]
        self.assertEqual(sorted(names), sorted(p.name for p in check.TESTS.glob("test_*.py")))
        self.assertEqual(set(names[:3]), set(check.SLOW_TESTS))

    def test_no_yaml_reader(self) -> None:
        with mock.patch("importlib.util.find_spec", return_value=None), self.assertRaises(SetupError) as e:
            check.unit()
        self.assertIn("pyyaml isn't installed", str(e.exception))


class Assets(Quiet):
    def test_a_model_has_to_end_with_its_own_exit_code(self) -> None:
        bug = verify_assets.ModelCheck("g", self.tmp, "Lost", "MC_bug", 12)
        for code, want in ((12, True), (0, False), (13, False)):
            with mock.patch.object(subprocess, "run", return_value=mock.Mock(returncode=code)):
                ok, line = verify_assets.run_model(bug, self.tmp)
            self.assertIs(ok, want)
            self.assertEqual("(want 12)" in line, not want)

    def test_a_script_has_to_print_what_it_should(self) -> None:
        c = verify_assets.ScriptCheck("g", "n", Path("mutate.py"), [], prints=["6 caught"], lacks=["stale"])
        for code, printed, want in ((0, "6 caught, 0 survived", True), (0, "5 caught", False),
                                    (1, "6 caught", False), (0, "6 caught, stale", False)):
            result = mock.Mock(returncode=code, stdout=printed)
            with mock.patch.object(subprocess, "run", return_value=result):
                self.assertIs(verify_assets.run_script(c)[0], want)

    def test_one_failure_fails_the_run(self) -> None:
        for good, want in ((True, 0), (False, 1)):
            with mock.patch.object(verify_assets, "run_model", return_value=(True, "model")), \
                    mock.patch.object(verify_assets, "run_script", return_value=(good, "script")):
                self.assertEqual(verify_assets.main(), want)
        self.assertIn("== 34 checks, all passed", self.stdout.getvalue())
        self.assertIn("== 34 checks, 7 FAILED", self.stdout.getvalue())

    def test_every_pattern_has_its_three_configs(self) -> None:
        folders = {p.name for p in verify_assets.PATTERNS.iterdir() if p.is_dir()}
        checks = verify_assets.pattern_checks()
        self.assertEqual({c.module for c in checks}, folders)
        for c in checks:
            self.assertTrue((c.folder / f"{c.cfg}.cfg").is_file(), c)
            self.assertEqual(c.want == 0, c.cfg == "MC")


if __name__ == "__main__":
    unittest.main()
