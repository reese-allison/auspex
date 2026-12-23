"""The guards that decide pass or fail in a check suite, one by one, without starting TLC."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
import unittest
import unittest.mock
from collections.abc import Callable, Sequence
from pathlib import Path

from support import TINY_CFG, TINY_SPEC, Json, TempDirCase, make_tiny, tiny_manifest, write

import tlc_check as tc
from suite_approved import load_approved
from suite_audit import Audit, CheckResult, breaks, dangling, find_cites, requirement_ids
from suite_manifest import Check, Cites, Mutation, load_manifest, parse_check
from suite_report import file_digest, input_digests
from tla_cfg import assignments, cfg_constants, cfg_names, split_top
from tla_env import SetupError
from tlc_output import TIMEOUT, action_counts, classify, distinct_states, search_depth

CLEAN = "Model checking completed. No error has been found.\n5 states generated, 3 distinct states found\n"
BOUNDED = "Error: Invariant Bounded is violated.\n5 states generated, 3 distinct states found\n"
UNFAIR = "Error: Temporal properties were violated.\n5 states generated, 3 distinct states found\n"


def setting(key: str, value: object) -> Callable[[Json], object]:
    return lambda m: m.update({key: value})


def on_check(index: int, **fields: object) -> Callable[[Json], object]:
    return lambda m: m["checks"][index].update(fields)


class FakeRunner(tc.Runner):
    """Answers with a recorded exit code and log, and keeps the files TLC would have read."""

    seen: dict[str, str]

    def __init__(self, log_dir: Path, code: int, log: str, *, translates: bool = True) -> None:
        super().__init__("java", write(log_dir / "none.jar", ""), log_dir)
        for name, value in (("code", code), ("log", log), ("translates", translates), ("seen", {}),
                            ("translated", [])):
            object.__setattr__(self, name, value)

    code: int
    log: str
    translates: bool
    translated: list[str]

    def parse(self, spec: Path) -> str:
        return f"Parsing file {spec}\n"

    def translate(self, spec: Path) -> tuple[bool, str]:
        self.translated.append(spec.name)
        return self.translates, "pcal output"

    def model_check(self, folder: Path, check: Check, module: str, cfg: Path) -> tuple[int, str]:
        self.seen.update({f.name: f.read_text(encoding="utf-8") for f in folder.iterdir() if f.is_file()})
        self.seen["module"] = f"{module} {check.name} {cfg.name}"
        return self.code, self.log


# --------------------------------------------------------------------------- one check
class Judge(unittest.TestCase):
    def judge(self, check: Check, result: str, states: int | None = 10,
              names: Sequence[str] = ()) -> tuple[bool, str]:
        return tc.judge(check, result, states, list(names))

    def test_a_pass_where_a_pass_is_expected(self) -> None:
        self.assertEqual(self.judge(Check("m"), "pass"), (True, ""))

    def test_only_the_named_kind_of_failure_counts(self) -> None:
        for expect, result, want in (("safety", "safety", True), ("safety", "liveness", False),
                                     ("deadlock", "deadlock", True), ("deadlock", "safety", False),
                                     ("action", "liveness", True), ("action", "safety", False),
                                     ("violation", "assert", True), ("violation", "assumption", True)):
            with self.subTest(expect=expect, result=result):
                self.assertEqual(self.judge(Check("m", "mutant", expect), result)[0], want)

    def test_an_error_is_never_the_expected_failure(self) -> None:
        for result in ("eval_error", "parse_error", "config_error", "error", "timeout"):
            with self.subTest(result):
                ok, note = self.judge(Check("m", "mutant", "violation"), result)
                self.assertFalse(ok)
                self.assertIn("did not finish a real check", note)

    def test_an_unexpected_pass_says_what_it_means(self) -> None:
        self.assertIn("WITNESS NOT REACHED", self.judge(Check("w", "witness", "safety"), "pass")[1])
        self.assertIn("MUTANT SURVIVED", self.judge(Check("m", "mutant", "safety"), "pass")[1])
        self.assertEqual(self.judge(Check("m", "main", "safety"), "pass"), (False, ""))
        self.assertEqual(self.judge(Check("w", "witness", "safety"), "deadlock"), (False, ""))

    def test_expect_property_has_to_be_the_one_that_broke(self) -> None:
        w = Check("w", "witness", "safety", expect_property="W_Top")
        self.assertTrue(self.judge(w, "safety", names=["W_Top"])[0])
        self.assertEqual(self.judge(w, "safety", names=["TypeOK"]),
                         (False, "violated ['TypeOK'], expected W_Top"))
        self.assertFalse(self.judge(w, "safety")[0])
        anything = Check("w", "witness", "violation", expect_property="W_Top")
        self.assertEqual(self.judge(anything, "deadlock"), (False, "violated deadlock, expected W_Top"))

    def test_a_failure_without_a_name_proves_nothing(self) -> None:
        # run_check finds the name when TLC gives none, so one that is still missing counts as wrong.
        m = Check("m", "mutant", "liveness", expect_property="Live", targets=["Live"])
        self.assertTrue(self.judge(m, "liveness", names=["Live"])[0])
        self.assertFalse(self.judge(m, "liveness")[0])
        self.assertFalse(self.judge(m, "liveness", names=["Other"])[0])

    def test_a_pass_that_explored_nothing(self) -> None:
        self.assertIn("no initial state", self.judge(Check("m"), "pass", states=0)[1])
        self.assertEqual(tc.judge(Check("m"), "pass", 5, [], unexplored=2),
                         (False, "TLC stopped with 2 states left to explore, so nothing was shown"))
        self.assertTrue(tc.judge(Check("w", "witness", "safety"), "safety", 5, ["W"], unexplored=2)[0])

    def test_targets_have_to_include_what_broke(self) -> None:
        m = Check("m", "mutant", "violation", targets=["A", "B"])
        self.assertTrue(self.judge(m, "safety", names=["B"])[0])
        self.assertIn("targets says ['A', 'B']", self.judge(m, "safety", names=["C"])[1])
        self.assertIn("violated deadlock, but targets", self.judge(m, "deadlock")[1])
        # Only a mutant's targets are a claim about what catches it.
        self.assertTrue(self.judge(Check("w", "witness", "safety", targets=["A"]), "safety", names=["W"])[0])

    def test_wrong_failure_only_looks_at_violations(self) -> None:
        named = Check("m", "mutant", "violation", expect_property="A", targets=["A"])
        self.assertIsNone(tc.wrong_failure(named, "pass", []))

    def test_minimum_states(self) -> None:
        small = Check("m", min_distinct_states=10)
        self.assertTrue(self.judge(small, "pass", states=10)[0])
        self.assertFalse(self.judge(small, "pass", states=9)[0])
        self.assertFalse(self.judge(small, "pass", states=None)[0])


class RunCheck(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.spec = write(self.tmp / "spec dir" / "Tiny.tla", TINY_SPEC)
        write(self.tmp / "spec dir" / "MC.cfg", TINY_CFG)
        write(self.tmp / "spec dir" / "notes.md", "not for TLC")

    def test_the_mutation_and_the_cfg_reach_tlc_and_the_spec_stays(self) -> None:
        runner = FakeRunner(self.tmp, 12, BOUNDED)
        check = Check("m: 1/2", "mutant", "safety", cfg="MC.cfg", cfg_append=["CHECK_DEADLOCK FALSE"],
                      mutate=[Mutation("/\\ x < N", "/\\ x <= N")], index=7)
        r = tc.run_check(check, self.spec, runner)
        self.assertTrue(r.ok, r.note)
        self.assertEqual((r.result, r.exit_code, r.distinct_states), ("safety", 12, 3))
        self.assertEqual(r.violated, ["Bounded"])
        self.assertIn("/\\ x <= N", runner.seen["Tiny.tla"])
        self.assertTrue(runner.seen["_check.cfg"].endswith("PROPERTY ReachesTop\nCHECK_DEADLOCK FALSE\n"))
        self.assertEqual(r.cfg_text, runner.seen["_check.cfg"])
        self.assertNotIn("notes.md", runner.seen)
        self.assertEqual(self.spec.read_text(encoding="utf-8"), TINY_SPEC)
        self.assertEqual(Path(r.log_file).name, "07-m_1_2.log")
        self.assertEqual(Path(r.log_file).read_text(encoding="utf-8"), BOUNDED)

    def test_the_exit_code_beats_the_log(self) -> None:
        self.assertEqual(classify(0, BOUNDED), "pass")
        self.assertEqual(classify(75, CLEAN), "eval_error")
        self.assertEqual(classify(TIMEOUT, CLEAN), "timeout")
        r = tc.run_check(Check("m", cfg="MC.cfg"), self.spec, FakeRunner(self.tmp, 75, CLEAN))
        self.assertFalse(r.ok)

    def test_a_mutation_in_another_file(self) -> None:
        runner = FakeRunner(self.tmp, 12, BOUNDED)
        tc.run_check(Check("m", "mutant", "safety", cfg_text=TINY_CFG,
                           mutate=[Mutation("N = 2", "N = 3", "MC.cfg")]), self.spec, runner)
        self.assertIn("N = 3", runner.seen["MC.cfg"])

    def test_pluscal_is_translated_only_when_the_copy_changed(self) -> None:
        text = "---- MODULE Tiny ----\n(* --algorithm A\nbegin s: skip;\nend algorithm; *)\n====\n"
        write(self.spec, text)
        edit = Mutation("s: skip;", "s: await FALSE;")
        for check, times in ((Check("a", cfg="MC.cfg"), 0), (Check("b", cfg="MC.cfg", retranslate=True), 1),
                             (Check("c", "mutant", "safety", cfg="MC.cfg", mutate=[edit]), 1)):
            runner = FakeRunner(self.tmp, 0, CLEAN)
            tc.run_check(check, self.spec, runner)
            self.assertEqual(len(runner.translated), times, check.name)

    def test_a_mutant_that_does_not_translate_is_not_a_catch(self) -> None:
        write(self.spec, "---- MODULE Tiny ----\n(* --algorithm A\nbegin s: skip;\nend algorithm; *)\n====\n")
        check = Check("m", "mutant", "violation", cfg="MC.cfg", mutate=[Mutation("skip", "ski")])
        r = tc.run_check(check, self.spec, FakeRunner(self.tmp, 12, BOUNDED, translates=False))
        self.assertEqual((r.result, r.ok), ("translate_error", False))
        self.assertIn("pcal output", Path(r.log_file).read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- the manifest
class ManifestRules(TempDirCase):
    def load(self, change: Callable[[Json], object]) -> Json:
        """Load Tiny's manifest after `change`, and give back the checks by name."""
        manifest = tiny_manifest()
        change(manifest)
        loaded = load_manifest(make_tiny(self.tmp, manifest))
        return {"manifest": loaded, **{c.name: c for c in loaded.checks}}

    def refuses(self, change: Callable[[Json], object], needle: str) -> None:
        with self.assertRaises(SetupError) as e:
            self.load(change)
        self.assertIn(needle, str(e.exception))

    def test_a_witness_that_expects_a_pass_is_refused(self) -> None:
        self.refuses(lambda m: m["checks"][1].pop("expect"), "a witness has to fail")
        self.refuses(lambda m: m["checks"][1].update(expect="pass"), "a witness has to fail")

    def test_a_mutant_has_to_say_what_it_expects(self) -> None:
        self.refuses(lambda m: m["checks"][2].pop("expect"), "a mutant needs \"expect\"")
        self.load(lambda m: m["checks"][2].update(expect="pass"))  # written down, so allowed

    def test_only_a_mutant_changes_the_spec(self) -> None:
        edit = [{"old": "/\\ x = N", "new": "/\\ x >= N"}]
        self.refuses(lambda m: m["checks"][0].update(mutate=edit), "a main check runs the spec as written")
        self.refuses(lambda m: m["checks"][1].update(mutate=edit), "a witness check runs the spec as written")

    def test_a_waiver_needs_a_reason(self) -> None:
        for reason in ("", "  ", None, True):
            with self.subTest(reason):
                self.refuses(setting("waivers", {"witness": reason}), "needs a reason")

    def test_field_types(self) -> None:
        for key, value, needle in (("name", 5, "name must be a string"),
                                   ("min_distinct_states", "many", "must be a whole number"),
                                   ("min_distinct_states", True, "must be a whole number"),
                                   ("timeout", 1.5, "timeout must be a whole number of seconds"),
                                   ("targets", [1], "targets must be a list of strings"),
                                   ("targets", {"a": 1}, "targets must be a list of strings"),
                                   ("deadlock_off_reason", 1, "deadlock_off_reason must be a string")):
            with self.subTest(key=key, value=value):
                self.refuses(on_check(0, **{key: value}), needle)
        for edits in (["x"], [{"old": "a"}], [{"old": "a", "new": 1}], [{"old": "a", "new": "b", "file": 1}]):
            self.refuses(on_check(2, mutate=edits), "mutate must be a list of")
        self.refuses(on_check(2, mutate=[{"old": "a", "new": "b", "file": "checks.json"}]),
                     "mutation file not found")
        self.refuses(lambda m: m.update(purpose=[]), "\"purpose\" must be a JSON object")
        self.refuses(lambda m: m.update(cites={"requirements": 1}), "requirements must be a string")

    def test_the_check_bugs_are_planted_in(self) -> None:
        def second(m: Json) -> None:
            m["checks"].append({"name": "live", "kind": "main", "cfg": "MC.cfg"})
        manifest = tiny_manifest()
        second(manifest)
        for name, want in ((None, "main"), ("live", "live")):
            manifest["plant_bugs_in"] = name
            bugs = load_manifest(make_tiny(self.tmp, manifest)).bug_model()
            self.assertEqual(bugs.name if bugs else None, want)
        for name in ("witness top", "nothing"):
            self.refuses(setting("plant_bugs_in", name), "plant_bugs_in must be the name of a main check")

    def test_defaults_and_values(self) -> None:
        got = self.load(lambda m: m["checks"][0].update(timeout="60", min_distinct_states=2))
        self.assertEqual((got["main"].timeout, got["main"].min_distinct_states), (60, 2))
        self.assertEqual((got["mutant boundary"].timeout, got["mutant boundary"].index), (900, 3))
        self.assertEqual(parse_check({"cfg": "a", "timeout": 1}, 1).timeout, 1)
        for seconds in (0, -5, 3601):
            with self.assertRaisesRegex(SetupError, "from 1 to 3600"):
                parse_check({"cfg": "a", "timeout": seconds}, 1)

    def test_tlc_options_a_manifest_may_pass(self) -> None:
        for good in (["-simulate", "num=5", "-depth", "9"], ["-seed", "-3", "-fpmem", "0.5"],
                     ["-lncheck", "final"]):
            self.assertEqual(parse_check({"cfg": "a", "tlc_args": good}, 1).tlc_args, good)
        for bad in (["-simulate", "file=/x/y,num=3"], ["-simulate"], ["-dump", "x"], ["Other"],
                    ["-depth", "x"], ["-metadir", "/x"], ["-coverage", "1", "-workers", "2"]):
            with self.subTest(bad), self.assertRaisesRegex(SetupError, "Allowed are"):
                parse_check({"cfg": "a", "tlc_args": bad}, 1)

    def test_one_string_is_a_list_of_one(self) -> None:
        got = self.load(lambda m: (m["cites"].update(map={"Bounded": "REQ-1"}),
                                   m["purpose"].update(properties="Bounded")))["manifest"]
        self.assertEqual(got.cites.by_name, {"Bounded": ["REQ-1"]})
        self.assertEqual(got.purpose.properties, ["Bounded"])


# --------------------------------------------------------------------------- the suite rules
class SuiteRules(TempDirCase):
    def problems(self, change: Callable[[Json], object] = len, *, failed: Sequence[str] = (),
                 violated: dict[str, list[str]] | None = None, never_ran: Sequence[str] = ()) -> list[str]:
        manifest = tiny_manifest()
        change(manifest)
        m = load_manifest(make_tiny(self.tmp, manifest))
        return Audit(m, [CheckResult(
            c, "pass" if c.expect == "pass" else c.expect, c.name not in failed,
            violated=(violated or {}).get(c.name, c.targets),
            cfg_text="" if c.name in never_ran else c.cfg_text or TINY_CFG) for c in m.checks]).problems()

    def assertOnly(self, problems: list[str], needle: str) -> None:
        self.assertEqual(len(problems), 1, problems)
        self.assertIn(needle, problems[0])

    def test_a_mutant_that_expects_a_pass_is_no_evidence(self) -> None:
        def harmless(m: Json) -> None:
            for check in m["checks"][2:]:
                check.update(expect="pass")
        got = self.problems(harmless)
        self.assertEqual([p.split(":")[0] for p in got[:1]], ["no planted-bug mutant"])
        self.assertTrue(any("no caught mutant targets purpose property Bounded" in p for p in got), got)

    def test_a_passing_mutant_does_not_establish_the_claim(self) -> None:
        def only_a_mutant_passes(m: Json) -> None:
            m["checks"] = [{**m["checks"][2], "expect": "pass", "name": "harmless"}, *m["checks"][1:]]
        self.assertTrue(any("nothing establishes the real claim" in p
                            for p in self.problems(only_a_mutant_passes)))

    def test_a_mutant_only_covers_the_property_it_broke(self) -> None:
        def both(m: Json) -> None:
            m["checks"].pop(3)
            m["checks"][2]["targets"] = ["Bounded", "ReachesTop"]
        self.assertOnly(self.problems(both, violated={"mutant boundary": ["Bounded"]}),
                        "no caught mutant targets purpose property ReachesTop")
        self.assertEqual(self.problems(both), [])
        self.assertOnly(self.problems(violated={"mutant unfair": []}),
                        "no caught mutant targets purpose property ReachesTop")

    def test_breaks(self) -> None:
        m = Check("m", "mutant", "violation", targets=["A"])
        self.assertTrue(breaks(CheckResult(m, "safety", ok=True, violated=["A"]), "A"))
        self.assertFalse(breaks(CheckResult(m, "safety", ok=True, violated=["B"]), "B"))

    def test_a_main_check_that_expects_a_failure_is_no_claim(self) -> None:
        got = self.problems(on_check(0, expect="safety"))
        self.assertTrue(any("nothing establishes the real claim" in p for p in got), got)
        self.assertFalse(any("main check failed" in p
                             for p in self.problems(on_check(0, expect="safety"), failed=["main"])))

    def test_one_failed_main_is_reported_before_any_bounds(self) -> None:
        def two_mains(m: Json) -> None:
            m["checks"].append({"name": "bigger", "cfg_text": TINY_CFG.replace("N = 2", "N = 3")})
        self.assertEqual(self.problems(two_mains), [])
        got = self.problems(two_mains, failed=["main"])
        self.assertIn("main check failed (main)", got[0])
        self.assertNotIn("waive with", got[0])  # nothing switches this one off
        self.assertFalse(any("different constants" in p for p in got), got)

    def test_a_failed_main_establishes_nothing(self) -> None:
        got = self.problems(failed=["main"])
        self.assertTrue(any("nothing establishes the real claim" in p for p in got), got)

    def test_a_problem_names_the_waiver_that_switches_it_off(self) -> None:
        got = self.problems(lambda m: m["purpose"].update(properties=[]))
        self.assertTrue(got[0].endswith('(waive with "waivers": {"purpose_properties": "<reason>"})'))
        self.assertEqual(self.problems(lambda m: (
            m["purpose"].update(properties=[]), m.update(waivers={"purpose_properties": "see the ADR"}))), [])

    def test_no_main_check_at_all(self) -> None:
        got = self.problems(lambda m: m["checks"].pop(0))
        self.assertTrue(any("nothing establishes the real claim" in p for p in got), got)
        self.assertFalse(any("different constants" in p for p in got), got)

    def test_failed_main_hides_the_bounds_rule(self) -> None:
        def other_bounds(m: Json) -> None:
            m["checks"][1]["cfg_text"] = m["checks"][1]["cfg_text"].replace("N = 2", "N = 9")
        self.assertOnly(self.problems(other_bounds), "runs with different constants")
        got = self.problems(other_bounds, failed=["main"])
        self.assertFalse(any("different constants" in p for p in got), got)

    def test_a_check_that_never_ran_is_not_compared(self) -> None:
        self.assertFalse(any("different constants" in p for p in self.problems(
            failed=["mutant boundary"], never_ran=["mutant boundary"])))

    def test_empty_purpose_properties(self) -> None:
        self.assertOnly(self.problems(lambda m: m["purpose"].update(properties=[])),
                        "purpose lists no properties")

    def test_an_empty_waiver_key_waives_nothing(self) -> None:
        def deadlock_off(m: Json) -> None:
            m["checks"][0]["cfg_text"] = TINY_CFG + "CHECK_DEADLOCK false\n"
            m["waivers"] = {"": "everything"}
        self.assertOnly(self.problems(deadlock_off), "CHECK_DEADLOCK FALSE without")

    def test_property_with_a_constraint(self) -> None:
        got = self.problems(on_check(0, cfg_text=TINY_CFG + "CONSTRAINT Small\n"))
        self.assertIn("PROPERTY combined with SYMMETRY/CONSTRAINT", got[-2])
        self.assertIn("'main' uses CONSTRAINT Small, which leaves states out", got[-1])
        self.assertIn('"narrowed:main"', got[-1])
        # Safety only: a constraint is fine.
        safety = "SPECIFICATION Spec\nCONSTANT N = 2\nINVARIANT W_Top\nCONSTRAINT Small\n"
        self.assertEqual(self.problems(lambda m: m["checks"][1].update(cfg_text=safety)), [])

    def test_type_invariants_need_no_cite(self) -> None:
        self.assertEqual(self.problems(
            lambda m: m["checks"][0].update(cfg_text=TINY_CFG + "INVARIANT TypeOK\n")), [])

    def test_cites_without_a_requirements_folder(self) -> None:
        self.assertEqual(self.problems(lambda m: m["cites"].pop("requirements")), [])

    def test_cites_are_off_without_the_section(self) -> None:
        self.assertEqual(self.problems(
            lambda m: (m.pop("cites"), m["checks"][0].update(cfg_text=TINY_CFG + "INVARIANT Ghost\n"))), [])


class Cite(TempDirCase):
    def test_dangling(self) -> None:
        write(self.tmp / "sub" / "req-1.md", "")
        write(self.tmp / "raw" / "talk.md", "")
        conf, pages = Cites(self.tmp / "sub"), requirement_ids(self.tmp / "sub")
        self.assertEqual(pages, {"REQ-1"})
        self.assertIsNone(dangling("req-1", conf, pages))
        self.assertIn("has no page", dangling("REQ-2", conf, pages) or "")
        self.assertIsNone(dangling("REQ-2", conf, None))
        self.assertIsNone(dangling("raw/talk.md", conf, pages))
        self.assertIn("doesn't exist", dangling("raw/gone.md", conf, pages) or "")
        self.assertIsNone(dangling("raw/gone.md", Cites(), None))
        self.assertIsNone(dangling("https://example.invalid/a", conf, pages))
        self.assertIsNone(dangling("the-kickoff-call", conf, pages))  # free text: nothing to look up
        self.assertIsNone(requirement_ids(None))
        self.assertIsNone(requirement_ids(self.tmp / "nowhere"))

    def test_the_body_ends_at_a_blank_line_and_the_name_is_whole(self) -> None:
        spec = "A ==\n  /\\ TRUE\n\n\\* @cite REQ-9\nAB == TRUE\nlong text\n\\* @cite REQ-1\n\nA2(x) == x\n"
        self.assertEqual(find_cites(spec, "A"), [])
        self.assertEqual(find_cites(spec, "AB"), ["REQ-9", "REQ-1"])
        self.assertEqual(find_cites("A == TRUE \\* @cite REQ-2\n\n\\* @cite REQ-1", "A"), ["REQ-2"])


class CfgText(unittest.TestCase):
    def test_strings_keep_their_spaces(self) -> None:
        self.assertNotEqual(cfg_constants('CONSTANT S = "a b"'), cfg_constants('CONSTANT S = "ab"'))
        self.assertEqual(cfg_constants('CONSTANT S = {"x, y", "z"}'),
                         cfg_constants('CONSTANT S = {"z", "x, y"}'))

    def test_assignments(self) -> None:
        self.assertEqual(assignments(["N", "=", "2", "Op", "<-", "[", "M", "]", "MCOp", "K", "=", "K"]),
                         [("N", "=", ["2"]), ("Op", "<-", ["[", "M", "]", "MCOp"]), ("K", "=", ["K"])])
        self.assertEqual(assignments(["R", "=", "[", "a", "=", "1", "]"]),
                         [("R", "=", ["[", "a", "=", "1", "]"])])
        self.assertEqual(cfg_names({"INVARIANT": ["A", "=", "B!C", "D"]}, "INVARIANT"), ["A", "D"])
        self.assertEqual(assignments([]), [])
        self.assertEqual(assignments(["stray"]), [])

    def test_split_top_with_strings(self) -> None:
        self.assertEqual(split_top('"a,b", (c, d), e', ","), ['"a,b"', "(c, d)", "e"])
        self.assertEqual(split_top('"q\\",r", s', ","), ['"q\\",r"', "s"])
        self.assertEqual(split_top("a :> <<1, 2>> @@ b :> 3", "@@"), ["a :> <<1, 2>>", "b :> 3"])

    def test_counts_take_the_last_line(self) -> None:
        log = "1 distinct states found\n1,234 distinct states found\n"
        self.assertEqual(distinct_states(log), 1234)
        self.assertIsNone(distinct_states(""))
        self.assertIsNone(search_depth(""))


class Commands(TempDirCase):
    """The commands with TLC replaced, for what they print and the code they exit with."""

    def setUp(self) -> None:
        super().setUp()
        patcher = unittest.mock.patch("sys.stdout", new_callable=io.StringIO)
        self.stdout = patcher.start()
        self.addCleanup(patcher.stop)

    def main(self, runner: FakeRunner, *args: str | Path) -> int:
        with unittest.mock.patch.object(tc, "make_runner", return_value=runner), \
                unittest.mock.patch("sys.argv", ["tlc_check.py", *map(str, args)]):
            return tc.main()

    def test_one_failed_check_or_one_problem_fails_the_suite(self) -> None:
        def report(results: list[CheckResult], problems: list[str]) -> bool:
            return tc.print_report(self.tmp / "S.tla", results, problems, {}, self.tmp)
        good, bad = CheckResult(Check("a"), "pass", ok=True), CheckResult(Check("b"), "safety", ok=False)
        self.assertTrue(report([good], []))
        self.assertTrue(self.stdout.getvalue().splitlines()[-1].startswith("SUITE PASSED"))
        self.assertFalse(report([good, bad], []))
        self.assertTrue(self.stdout.getvalue().splitlines()[-1].startswith("SUITE FAILED"))
        self.assertFalse(report([good], ["a problem"]))

    def test_the_report_shows_what_is_there_and_nothing_else(self) -> None:
        action = Check("step back", "mutant", "action")
        tc.print_report(self.tmp / "S.tla", [
            CheckResult(Check("a"), "pass", ok=True, distinct_states=7, log_file="a.log"),
            CheckResult(action, "action", ok=False, note="why", violated=["Up"], log_file="b.log"),
        ], [], {"witness": "none needed"}, self.tmp)
        self.assertEqual(self.stdout.getvalue().splitlines()[2:10], [
            "[OK  ] a           kind=main     expect=pass      got=pass         7 states",
            "[FAIL] step back   kind=mutant   expect=action    got=action       ",
            "        violated: Up", "        -> why", "        log: b.log",
            "", "Waivers (report these to the user):", "  - witness: none needed"])
        self.assertNotIn("Audit problems", self.stdout.getvalue())
        for check, result in ((Check("a", "mutant", "liveness"), "liveness"), (action, "safety")):
            self.stdout.truncate(0)
            tc.print_report(self.tmp / "S.tla", [CheckResult(check, result, ok=True)], [], {}, self.tmp)
            self.assertIn(f"got={result} ", self.stdout.getvalue())

    def test_suite_command(self) -> None:
        waived = ("witness", "mutant", "purpose_mutant:Bounded", "purpose_mutant:ReachesTop")
        manifest = make_tiny(self.tmp, {**tiny_manifest(), "checks": [{"name": "main", "cfg": "MC.cfg"}],
                                        "waivers": dict.fromkeys(waived, "tested elsewhere")})
        out = self.tmp / "out.json"
        self.assertEqual(self.main(FakeRunner(self.tmp, 0, CLEAN), "suite", manifest, "--json", out), 0)
        self.assertTrue(json.loads(out.read_text(encoding="utf-8"))["ok"])
        self.assertEqual(self.main(FakeRunner(self.tmp, 12, BOUNDED), "suite", manifest, "--json", out), 1)
        self.assertFalse(json.loads(out.read_text(encoding="utf-8"))["ok"])
        self.assertEqual(self.main(FakeRunner(self.tmp, 0, CLEAN), "suite", manifest), 0)

    def test_what_needs_no_tlc_is_refused_before_it_runs(self) -> None:
        m = tiny_manifest()
        m["checks"] = m["checks"][:1]
        m["waivers"] = {"witness": "later"}
        with unittest.mock.patch.object(FakeRunner, "model_check", side_effect=AssertionError("TLC ran")):
            code = self.main(FakeRunner(self.tmp, 0, CLEAN), "suite", make_tiny(self.tmp, m), "--strict")
        said = self.stdout.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("... waiver 'witness' isn't approved (later): the suite fails until", said)
        self.assertIn("no planted bug breaks Bounded", said)
        self.assertNotIn("no reachability witness", said)  # a waiver was asked for
        self.assertIn("No check was run", said)

    def test_a_suite_that_was_stopped_goes_on(self) -> None:
        manifest, answers = make_tiny(self.tmp), [(0, CLEAN), (12, "Error: Invariant W_Top is violated.\n")]
        args = ("suite", manifest, "--evidence", self.tmp / "evidence", "--resume")
        stopped = [*answers, KeyboardInterrupt]
        with unittest.mock.patch.object(FakeRunner, "model_check", side_effect=stopped), \
                self.assertRaises(KeyboardInterrupt):
            self.main(FakeRunner(self.tmp / "evidence", 0, ""), *args)
        self.stdout.truncate(0)
        rest = [(12, BOUNDED), (13, UNFAIR)]
        with unittest.mock.patch.object(FakeRunner, "model_check", side_effect=rest):
            self.assertEqual(self.main(FakeRunner(self.tmp / "evidence", 0, ""), *args), 0)
        self.assertEqual(self.stdout.getvalue().count("the last run has its verdict"), 2)
        for change in ("log", "spec"):  # neither a verdict without its log counts, nor one of another spec
            if change == "log":
                write(next((self.tmp / "evidence").glob("01-*.log")), CLEAN + "more\n")
            else:
                write(self.tmp / "Tiny.tla", TINY_SPEC.replace("x' = 0", "x' = 1"))
            self.stdout.truncate(0)
            again = [(0, CLEAN)] if change == "log" else [*answers, *rest]
            with unittest.mock.patch.object(FakeRunner, "model_check", side_effect=again) as ran:
                self.assertEqual(self.main(FakeRunner(self.tmp / "evidence", 0, ""), *args), 0)
            self.assertEqual(ran.call_count, len(again))

    def test_a_file_that_changes_during_a_check_and_is_put_back(self) -> None:
        manifest = load_manifest(make_tiny(self.tmp))
        runner, spec = FakeRunner(self.tmp, 0, CLEAN), self.tmp / "Tiny.tla"
        now = iter([TINY_SPEC + "changed", TINY_SPEC, TINY_SPEC, TINY_SPEC])

        def model_check(*_: object) -> tuple[int, str]:
            write(spec, next(now).replace("====\nchanged", "\\* changed\n===="))
            return 0, CLEAN
        with unittest.mock.patch.object(FakeRunner, "model_check", side_effect=model_check):
            _, changed = tc.run_checks(manifest, runner, input_digests(manifest))
        self.assertEqual(changed, ["main"])

    def test_run_command(self) -> None:
        make_tiny(self.tmp)
        spec = self.tmp / "Tiny.tla"
        write(self.tmp / "Tiny.cfg", TINY_CFG)
        self.assertEqual(self.main(FakeRunner(self.tmp, 0, CLEAN), "run", spec), 0)
        self.assertIn("a single passing run is not evidence", self.stdout.getvalue())
        self.stdout.truncate(0)
        self.assertEqual(self.main(FakeRunner(self.tmp, 12, BOUNDED), "run", spec, "--expect", "safety",
                                   "--cfg", "MC.cfg"), 0)
        self.assertNotIn("a single passing run", self.stdout.getvalue())
        self.assertIn("Tiny (MC.cfg)", self.stdout.getvalue())
        self.assertEqual(self.main(FakeRunner(self.tmp, 0, CLEAN), "run", spec, "--expect", "safety"), 1)
        self.assertEqual(self.main(FakeRunner(self.tmp, 12, BOUNDED), "run", spec), 1)
        self.assertNotIn("a single passing run", self.stdout.getvalue())

    def runner(self, spec_text: str, **changes: object) -> tc.Runner:
        spec = write(self.tmp / "S.tla", spec_text)
        a = argparse.Namespace(**{"jar": None, "log_dir": None, "workers": "2", "java_opt": None,
                                  "no_translate": False, "allow_host_access": False, **changes})
        with unittest.mock.patch.object(tc, "find_java", return_value="java"), \
                unittest.mock.patch.object(tc.Runner, "parse", return_value=""), \
                contextlib.redirect_stderr(io.StringIO()):
            return tc.make_runner(a, spec, str(write(self.tmp / "from manifest.jar", "")), ["-Xmx1g"])

    def test_make_runner(self) -> None:
        plain, pluscal = "---- MODULE S ----\n====\n", "(* --algorithm A *)\n"
        r = self.runner(plain)
        self.assertEqual((r.jar.name, r.java_opts, r.workers), ("from manifest.jar", ["-Xmx1g"], "2"))
        self.assertEqual(r.log_dir.parent, self.tmp / ".tlc-runs")
        other = str(write(self.tmp / "given.jar", ""))
        r = self.runner(plain, jar=other, java_opt=["-Xmx2g"], log_dir=str(self.tmp / "logs"))
        self.assertEqual((r.jar.name, r.java_opts, r.log_dir), ("given.jar", ["-Xmx2g"], self.tmp / "logs"))
        with unittest.mock.patch.object(tc.Runner, "translate", return_value=(True, "")) as translate:
            self.runner(plain)
            self.runner(pluscal, no_translate=True)
            translate.assert_not_called()
            self.runner(pluscal)
            translate.assert_called_once_with(self.tmp / "S.tla")
        with unittest.mock.patch.object(tc.Runner, "translate", return_value=(False, "bad")), \
                self.assertRaises(SetupError):
            self.runner(pluscal)

    def test_json_report_shape(self) -> None:
        for targets in ([], ["A"], ["A", "B"]):  # always a list, so that a reader needs one case
            got = CheckResult(Check("a", targets=targets), "pass", ok=True).as_json()
            self.assertEqual(got["targets"], targets)
            json.dumps(got)

    def test_src_lines_dont_count_unless_they_end_a_comment(self) -> None:
        def digest(text: str) -> str:
            return file_digest(write(self.tmp / "S.tla", text))
        plain = "A == 1\n(* old\nB == 2 *)\n"
        self.assertEqual(digest(plain), digest("A == 1\n\\* src: a.py:1\n(* old\nB == 2 *)\n"))
        self.assertNotEqual(digest(plain), digest("A == 1\n(* old\n\\* src: *)\nB == 2 *)\n"))

    def test_approved_digests_of_another_reader(self) -> None:
        path = write(self.tmp / "approved.json", '{"format": 1, "reader": 1}')
        self.assertEqual(load_approved(path), {"format": 1, "reader": 1})
        write(path, '{"format": 1, "reader": 2}')
        with self.assertRaisesRegex(SetupError, "says nothing about the spec"):
            load_approved(path)

    def test_logs_dont_name_the_machine(self) -> None:
        log = ("Running breadth-first search Model-Checking with fp 6 and seed -3 with 4 workers on 4 cores "
               "with 35MB heap and 64MB offheap memory [pid: 12] (Linux 6.1 amd64, X 21 64bit).\nDone\n")
        path = tc.save_log(Check("a"), log, FakeRunner(self.tmp, 0, ""), self.tmp)
        self.assertEqual(Path(path).read_text(encoding="utf-8"),
                         "Running breadth-first search Model-Checking with fp 6 and seed -3\nDone\n")

    def test_logs_keep_what_somebody_reads(self) -> None:
        table = ("The coverage statistics at {} (see https://example.org)\n"
                 "<x line 1, col 1 to line 1, col 2 of module S>: 2\n"
                 "<Inc line 8, col 1 to line 8, col 3 of module S>: 1:2\n"
                 "  line 9, col 8 to line 9, col 19 of module S: 3601\n"
                 "  ||line 9, col 8 to line 9, col 15 of module S: 2980:4\nEnd of statistics.\n")
        log = f"Starting...\n{table.format('10:01')}Progress(3)\n{table.format('10:02')}Finished\n"
        path = tc.save_log(Check("a"), log, FakeRunner(self.tmp, 0, ""), self.tmp)
        got = Path(path).read_text(encoding="utf-8")
        self.assertEqual(got.splitlines(), [
            "Starting...", "Progress(3)", "The coverage statistics at 10:02 (see https://example.org)",
            "<x line 1, col 1 to line 1, col 2 of module S>: 2",
            "<Inc line 8, col 1 to line 8, col 3 of module S>: 1:2", "End of statistics.", "Finished"])
        self.assertEqual(action_counts(got), {"Inc": 2})

    def test_warnings_for_a_single_run(self) -> None:
        self.assertEqual(tc.cfg_warnings(TINY_CFG), [])
        got = tc.cfg_warnings("SPECIFICATION Spec\nINVARIANT TypeOK\nCHECK_DEADLOCK FALSE\n")
        self.assertEqual(len(got), 3, got)

    def test_a_timeout_keeps_what_was_printed(self) -> None:
        sleeps = "import time; print('so far', flush=True); time.sleep(60)"
        with unittest.mock.patch.object(tc, "MINUTE", 1):
            code, out = tc.run_limited([sys.executable, "-c", sleeps], self.tmp, 3)
        self.assertEqual((code, classify(code, out)), (TIMEOUT, "timeout"))
        self.assertIn("so far\n\n[tlc_check] TIMEOUT after 3s", out.replace("\r", ""))
        self.assertIn("... still running after 1 min\n", self.stdout.getvalue())

    def test_a_run_that_prints_without_end_is_stopped(self) -> None:
        with unittest.mock.patch.object(tc, "MAX_OUTPUT", 1000):
            code, out = tc.run_limited([sys.executable, "-c", "while True: print('x' * 99)"], self.tmp, 60)
        self.assertEqual((code, classify(code, out)), (TIMEOUT, "timeout"))
        self.assertLess(len(out), 1100)
        self.assertIn("STOPPED after 1000 bytes", out)
        self.assertEqual(tc.run_limited([sys.executable, "-c", "print(1); exit(3)"], self.tmp, 60)[0], 3)

    def test_translation_judged_by_exit_code(self) -> None:
        runner = tc.Runner("java", self.tmp / "j.jar", self.tmp)
        for code, out, want in ((0, "New file ErrorFlow.tla written.", True), (1, "", False),
                                (0, "Unrecoverable error: x", False)):
            with unittest.mock.patch.object(tc.Runner, "java_run", return_value=(code, out)):
                self.assertEqual(runner.translate(self.tmp / "S.tla")[0], want)


if __name__ == "__main__":
    unittest.main()
