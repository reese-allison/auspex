"""tlc_check.py: cfg parsing, the suite audit, manifest errors and suite verdicts."""
from __future__ import annotations

import json
import subprocess
import unittest
from collections.abc import Mapping, Sequence

import support
from support import TINY_CFG, TINY_SPEC, Json, TempDirCase, make_tiny, needs_tlc, run, tiny_manifest, write

import suite_audit
import suite_manifest
import tlc_check as tc
from suite_audit import Audit, CheckResult
from suite_manifest import Check
from tla_cfg import cfg_constants, cfg_names, parse_cfg, split_top
from tla_env import SetupError
from tlc_output import classify, violated_names

SUITE = support.TLA_SCRIPTS / "tlc_check.py"


# --------------------------------------------------------------------------- pure helpers
class ParseCfg(unittest.TestCase):
    def test_keywords_comments_and_plurals(self) -> None:
        s = parse_cfg("SPECIFICATION Spec\n\\* INVARIANT Hidden\n(* PROPERTY Gone *)\n"
                         "INVARIANTS A B\nPROPERTIES L\nCONSTANTS N = 3\nCHECK_DEADLOCK FALSE\n")
        self.assertEqual(cfg_names(s, "INVARIANT"), ["A", "B"])
        self.assertEqual(cfg_names(s, "PROPERTY"), ["L"])
        self.assertEqual(s["CHECK_DEADLOCK"], ["FALSE"])
        self.assertNotIn("Hidden", s.get("INVARIANT", []))

    def test_empty(self) -> None:
        self.assertEqual(parse_cfg(""), {})


class CfgConstants(unittest.TestCase):
    def test_set_order_does_not_matter(self) -> None:
        a = cfg_constants("CONSTANTS\n  Procs = {p1, p2}\n  N = 3\n")
        b = cfg_constants("CONSTANTS N = 3 Procs = {p2,p1}\n")
        self.assertEqual(a, b)

    def test_different_values_differ(self) -> None:
        self.assertNotEqual(cfg_constants("CONSTANT N = 2"), cfg_constants("CONSTANT N = 3"))

    def test_missing_constant_differs(self) -> None:
        self.assertNotEqual(cfg_constants("CONSTANTS N = 2 M = 1"), cfg_constants("CONSTANT N = 2"))

    def test_tuples_inside_sets_are_kept_whole(self) -> None:
        a = cfg_constants("CONSTANT S = {<<1, 2>>, <<3, 4>>}")
        self.assertEqual(a, cfg_constants("CONSTANT S = {<<3, 4>>, <<1, 2>>}"))
        self.assertNotEqual(a, cfg_constants("CONSTANT S = {<<1, 4>>, <<3, 2>>}"))

    def test_records_inside_sets(self) -> None:
        a = cfg_constants("CONSTANT S = {[a |-> 1, b |-> 2], [a |-> 3, b |-> 4]}")
        self.assertEqual(a, cfg_constants("CONSTANT S = {[a |-> 3, b |-> 4], [a |-> 1, b |-> 2]}"))

    def test_model_values_and_substitution(self) -> None:
        got = cfg_constants("CONSTANTS None = None\n  Max <- MaxDef\n")
        self.assertEqual(got, frozenset({"None=None", "Max<-MaxDef"}))


class SplitTopLevel(unittest.TestCase):
    def test_cases(self) -> None:
        self.assertEqual(split_top("a,b", ","), ["a", "b"])
        self.assertEqual(split_top("<<1,2>>,{3,4}", ","), ["<<1,2>>", "{3,4}"])
        self.assertEqual(split_top("", ","), [""])


class FindCites(unittest.TestCase):
    SPEC = (
        "\\* @cite REQ-1\n"
        "Above == TRUE\n"
        "\n"
        "OnLine == TRUE \\* @cite REQ-2, ADR-3\n"
        "\n"
        "InBody ==\n"
        "    /\\ TRUE  \\* @cite raw/notes.md\n"
        "\n"
        "Bare == TRUE\n"
        "\n"
        "(* @cite REQ-9 *)\n"
        "Block(a) == a\n"
    )

    def test_positions(self) -> None:
        self.assertEqual(suite_audit.find_cites(self.SPEC, "Above"), ["REQ-1"])
        self.assertEqual(suite_audit.find_cites(self.SPEC, "OnLine"), ["REQ-2", "ADR-3"])
        self.assertEqual(suite_audit.find_cites(self.SPEC, "InBody"), ["raw/notes.md"])
        self.assertEqual(suite_audit.find_cites(self.SPEC, "Block"), ["REQ-9"])

    def test_none_and_undefined(self) -> None:
        self.assertEqual(suite_audit.find_cites(self.SPEC, "Bare"), [])
        self.assertIsNone(suite_audit.find_cites(self.SPEC, "Missing"))


class Classify(unittest.TestCase):
    def test_exit_codes(self) -> None:
        for code, want in ((0, "pass"), (10, "assumption"), (11, "deadlock"), (12, "safety"),
                           (13, "liveness"), (14, "assert"), (75, "eval_error"), (150, "parse_error"),
                           (151, "config_error"), (-1, "timeout")):
            self.assertEqual(classify(code, ""), want, code)

    def test_unknown_code_falls_back_to_text(self) -> None:
        self.assertEqual(classify(255, "Model checking completed. No error has been found."), "pass")
        self.assertEqual(classify(1, "Error: Invariant Inv is violated."), "safety")
        self.assertEqual(classify(1, "***Parse Error***"), "parse_error")
        self.assertEqual(classify(255, "something odd"), "error")

    def test_violated_names(self) -> None:
        self.assertEqual(violated_names("Error: Invariant Safe is violated."), ["Safe"])
        self.assertEqual(violated_names("Error: Temporal property Live was violated."), ["Live"])
        self.assertEqual(violated_names("Error: Temporal properties A and B were violated."), ["A", "B"])
        self.assertEqual(violated_names("Error: Action property Up is violated."), ["Up"])

    def test_expectation(self) -> None:
        self.assertTrue(tc.expectation_met("violation", "deadlock"))
        self.assertFalse(tc.expectation_met("violation", "eval_error"))
        self.assertFalse(tc.expectation_met("safety", "liveness"))
        self.assertTrue(tc.expectation_met("pass", "pass"))


class CheckValidation(unittest.TestCase):
    def test_good(self) -> None:
        c = suite_manifest.parse_check({"cfg": "MC.cfg", "cfg_append": "INVARIANT X"}, 3)
        self.assertEqual((c.name, c.kind, c.expect), ("check-3", "main", "pass"))
        self.assertEqual(c.cfg_append, ["INVARIANT X"])

    def test_errors(self) -> None:
        cases = [
            ("not an object", ["cfg"], "must be a JSON object"),
            ("no cfg", {"name": "x"}, "needs 'cfg' or 'cfg_text'"),
            ("bad expect", {"cfg": "a", "expect": "fail"}, "expect must be one of"),
            ("bad kind", {"cfg": "a", "kind": "witnes"}, "kind must be one of"),
            ("mutate no old", {"cfg": "a", "mutate": [{"new": "x"}]}, "mutate must be a list"),
            ("mutate not list", {"cfg": "a", "mutate": {"old": "a", "new": "b"}}, "mutate must be a list"),
            ("deadlock flag", {"cfg": "a", "tlc_args": ["-deadlock"]}, "CHECK_DEADLOCK FALSE"),
            ("tlc_args numbers", {"cfg": "a", "tlc_args": [1]}, "tlc_args must be a list of strings"),
            ("timeout text", {"cfg": "a", "timeout": "soon"}, "timeout must be a whole number"),
        ]
        for label, d, needle in cases:
            with self.subTest(label):
                with self.assertRaises(SetupError) as e:
                    suite_manifest.parse_check(d, 1)
                self.assertIn(needle, str(e.exception))


class RunCheckSetupError(TempDirCase):
    def test_mutation_text_not_unique_is_reported_without_running_tlc(self) -> None:
        spec = write(self.tmp / "Tiny.tla", TINY_SPEC)
        write(self.tmp / "MC.cfg", TINY_CFG)
        fake_jar = write(self.tmp / "fake.jar", "")
        for old, n in (("x'", 2), ("not in the spec", 0)):
            c = Check("m", "mutant", "violation", cfg="MC.cfg", mutate=[suite_manifest.Mutation(old, "y")])
            r = tc.run_check(c, spec, tc.Runner("java", fake_jar, self.tmp))
            self.assertEqual(r.result, "setup_error")
            self.assertFalse(r.ok)
            self.assertIn(f"occurs {n} times", r.note)


# --------------------------------------------------------------------------- audit
class AuditCase(TempDirCase):
    """Audits Tiny's suite as if every check had gone as expected, unless told otherwise."""

    def setUp(self) -> None:
        super().setUp()
        make_tiny(self.tmp)
        self.manifest = tiny_manifest()

    def audit(self, *, failed: Sequence[str] = (),
              violated: Mapping[str, Sequence[str]] | None = None) -> list[str]:
        manifest = suite_manifest.load_manifest(
            write(self.tmp / "checks.json", json.dumps(self.manifest)))
        return Audit(manifest, [
            CheckResult(c, "pass" if c.expect == "pass" else c.expect, c.name not in failed,
                        violated=(violated or {}).get(c.name, c.targets),
                        cfg_text=suite_manifest.effective_cfg(c, self.tmp))
            for c in manifest.checks]).problems()


class AuditRules(AuditCase):
    def test_clean_suite_has_no_problems(self) -> None:
        self.assertEqual(self.audit(), [])

    def test_no_witness_and_waiver(self) -> None:
        self.manifest["checks"] = [c for c in self.manifest["checks"] if c["kind"] != "witness"]
        self.assertTrue(any("no reachability witness" in p for p in self.audit()))
        self.manifest["waivers"] = {"witness": "the model has no hard case"}
        self.assertEqual(self.audit(), [])

    def test_mismatched_bounds(self) -> None:
        self.manifest["checks"][1]["cfg_text"] = "SPECIFICATION Spec\nCONSTANT N = 3\nINVARIANT W_Top\n"
        probs = self.audit()
        self.assertEqual(len(probs), 1)
        self.assertIn("'witness top' runs with different constants", probs[0])
        self.manifest["waivers"] = {"same_bounds:witness top": "bigger model on purpose"}
        self.assertEqual(self.audit(), [])

    def test_same_bounds_ignores_set_order_and_spacing(self) -> None:
        write(self.tmp / "MC.cfg", "SPECIFICATION Spec\nCONSTANTS\n  N =   2\nINVARIANT Bounded\n"
                                   "PROPERTY ReachesTop\n")
        self.assertEqual(self.audit(), [])

    def test_uncaught_purpose_mutant(self) -> None:
        probs = self.audit(failed=["mutant boundary"])
        self.assertTrue(any("no caught mutant targets purpose property Bounded" in p for p in probs), probs)

    def test_targets_may_be_a_list(self) -> None:
        self.manifest["checks"][3]["targets"] = ["ReachesTop", "Other"]
        self.assertEqual(self.audit(), [])

    def test_no_property_in_passing_main(self) -> None:
        write(self.tmp / "MC.cfg", "SPECIFICATION Spec\nCONSTANT N = 2\nINVARIANT Bounded\n")
        probs = self.audit()
        self.assertTrue(any("no passing check includes a PROPERTY" in p for p in probs))
        self.assertTrue(any("purpose property ReachesTop isn't checked" in p for p in probs))

    def test_no_purpose(self) -> None:
        del self.manifest["purpose"]
        self.assertTrue(any("no purpose statement" in p for p in self.audit()))

    def test_deadlock_off_needs_reason(self) -> None:
        self.manifest["checks"][0]["cfg_append"] = ["CHECK_DEADLOCK FALSE"]
        self.assertTrue(any("CHECK_DEADLOCK FALSE without 'deadlock_off_reason'" in p for p in self.audit()))
        self.manifest["checks"][0]["deadlock_off_reason"] = "it terminates"
        self.assertEqual(self.audit(), [])

    def test_property_with_symmetry(self) -> None:
        self.manifest["checks"][0]["cfg_append"] = ["SYMMETRY Perms"]
        self.assertTrue(any("PROPERTY combined with SYMMETRY" in p for p in self.audit()))

    def test_cite_without_requirement_page(self) -> None:
        (self.tmp / "req" / "REQ-2.md").unlink()
        probs = self.audit()
        self.assertEqual(len(probs), 1, probs)
        self.assertIn("ReachesTop cites REQ-2, which has no page in", probs[0])

    def test_requirements_is_not_a_folder(self) -> None:
        self.manifest["cites"]["requirements"] = "nowhere"
        self.assertTrue(any("isn't a folder" in p for p in self.audit()))

    def test_property_without_cite(self) -> None:
        spec = (self.tmp / "Tiny.tla").read_text(encoding="utf-8").replace("\\* @cite REQ-1\n", "")
        write(self.tmp / "Tiny.tla", spec)
        self.assertTrue(any("Bounded has no @cite" in p for p in self.audit()))

    def test_cite_map_and_path_cites(self) -> None:
        spec = (self.tmp / "Tiny.tla").read_text(encoding="utf-8")
        write(self.tmp / "Tiny.tla", spec.replace("\\* @cite REQ-1\n", "\\* @cite raw/talk.md\n"))
        probs = self.audit()
        self.assertTrue(any("cites raw/talk.md, which doesn't exist" in p for p in probs), probs)
        write(self.tmp / "raw" / "talk.md", "notes")
        self.assertEqual(self.audit(), [])

    def test_checked_name_not_in_spec_needs_map(self) -> None:
        self.manifest["checks"][0]["cfg_append"] = ["INVARIANT Ghost"]
        self.assertTrue(any("Ghost is checked but not defined" in p for p in self.audit()))
        self.manifest["cites"]["map"] = {"Ghost": ["REQ-1"]}
        self.assertEqual(self.audit(), [])


# --------------------------------------------------------------------------- command line, no TLC
class ManifestErrors(TempDirCase):
    """Every bad manifest stops with exit 2 and a message, before any TLC run."""

    def setUp(self) -> None:
        super().setUp()
        write(self.tmp / "Tiny.tla", TINY_SPEC)
        write(self.tmp / "MC.cfg", TINY_CFG)
        write(self.tmp / "tla2tools.jar", "")  # a stand-in: nothing here should start Java

    def suite(self, manifest_text: str | None, name: str = "checks.json") -> subprocess.CompletedProcess[str]:
        path = self.tmp / name
        if manifest_text is not None:
            write(path, manifest_text)
        r = run(SUITE, "suite", path, "--log-dir", self.tmp / "logs")
        self.assertNoTraceback(r)
        return r

    def assertStops(self, manifest_text: object, needle: str) -> None:
        r = self.suite(manifest_text if isinstance(manifest_text, (str, type(None)))
                       else json.dumps(manifest_text))
        self.assertExit(r, 2)
        self.assertIn(needle, r.stderr)

    def test_missing_file(self) -> None:
        self.assertStops(None, "manifest not found")

    def test_not_json(self) -> None:
        self.assertStops("{ not json", "is not valid JSON")

    def test_not_an_object(self) -> None:
        self.assertStops([], "must hold a JSON object")

    def test_no_spec(self) -> None:
        self.assertStops({"checks": []}, "needs \"spec\"")

    def test_spec_missing(self) -> None:
        self.assertStops({"spec": "Gone.tla", "checks": []}, "spec not found")

    def test_checks_not_a_list(self) -> None:
        self.assertStops({"spec": "Tiny.tla", "checks": {"a": 1}}, "\"checks\" must be a list")

    def test_no_checks(self) -> None:
        self.assertStops({"spec": "Tiny.tla", "checks": []}, "manifest has no checks")

    def test_waivers_not_an_object(self) -> None:
        self.assertStops({"spec": "Tiny.tla", "waivers": ["witness"], "checks": []}, "\"waivers\" must be")

    def test_cfg_file_missing(self) -> None:
        self.assertStops({"spec": "Tiny.tla", "checks": [{"name": "a", "cfg": "Nope.cfg"}]},
                         "check 'a': cfg not found")

    def test_mutation_file_missing(self) -> None:
        mutant = {"name": "a", "kind": "mutant", "expect": "safety", "cfg": "MC.cfg",
                  "mutate": [{"file": "Other.tla", "old": "x", "new": "y"}]}
        self.assertStops({"spec": "Tiny.tla", "checks": [mutant]}, "mutation file not found")

    def test_duplicate_names(self) -> None:
        self.assertStops({"spec": "Tiny.tla", "checks": [{"name": "a", "cfg": "MC.cfg"},
                                                         {"name": "a", "cfg": "MC.cfg"}]},
                         "two checks are named 'a'")

    def test_bad_check_entry(self) -> None:
        self.assertStops({"spec": "Tiny.tla", "checks": ["MC.cfg"]}, "check 1 must be a JSON object")

    def test_no_jar(self) -> None:
        # A jar beside the spec is still there, and must not be used: it could be anyone's.
        empty = self.tmp / "no tools"
        empty.mkdir()
        write(self.tmp / "checks.json", json.dumps({"spec": "Tiny.tla", "checks": [{"cfg": "MC.cfg"}]}))
        r = run(SUITE, "suite", self.tmp / "checks.json",
                env_vars=support.env(AUSPEX_TOOLS=str(empty), HOME=str(empty), USERPROFILE=str(empty)))
        self.assertExit(r, 2)
        self.assertIn("tla2tools.jar not found", r.stderr)
        self.assertNoTraceback(r)

    def test_no_java(self) -> None:
        empty = self.tmp / "no tools"
        write(empty / "tla2tools.jar", "")
        write(self.tmp / "checks.json", json.dumps({"spec": "Tiny.tla", "checks": [{"cfg": "MC.cfg"}]}))
        r = run(SUITE, "suite", self.tmp / "checks.json", "--log-dir", self.tmp / "logs",
                env_vars=support.env(AUSPEX_TOOLS=str(empty), PATH=str(empty)))
        self.assertExit(r, 2)
        self.assertIn("no Java 11+ found", r.stderr)
        self.assertNoTraceback(r)

    def test_run_missing_spec(self) -> None:
        r = run(SUITE, "run", self.tmp / "Gone.tla")
        self.assertExit(r, 2)
        self.assertIn("spec not found", r.stderr)
        self.assertNoTraceback(r)

    def test_run_missing_cfg(self) -> None:
        r = run(SUITE, "run", self.tmp / "Tiny.tla", "--cfg", "Nope.cfg")
        self.assertExit(r, 2)
        self.assertIn("cfg not found", r.stderr)
        self.assertNoTraceback(r)


# --------------------------------------------------------------------------- suites with TLC
@needs_tlc
class SuiteVerdicts(TempDirCase):
    def suite(self, manifest: Json | None = None) -> tuple[subprocess.CompletedProcess[str], Json]:
        m = make_tiny(self.tmp, manifest)
        out = self.tmp / "report.json"
        r = run(SUITE, "suite", m, "--json", out, "--log-dir", self.tmp / "logs", "--workers", "1")
        self.assertNoTraceback(r)
        return r, json.loads(out.read_text(encoding="utf-8")) if out.is_file() else {}

    def one_check(self, check: Json) -> Json:
        m = tiny_manifest()
        m["checks"] = [check]
        return m

    def test_passing_suite_exits_0(self) -> None:
        r, doc = self.suite()
        self.assertExit(r, 0)
        self.assertIn("SUITE PASSED", r.stdout)
        self.assertEqual([x["result"] for x in doc["results"]], ["pass", "safety", "safety", "liveness"])
        self.assertEqual(doc["audit_problems"], [])

    def test_witness_that_passes_fails_the_suite(self) -> None:
        r, doc = self.suite(self.one_check(
            {"name": "never", "kind": "witness", "expect": "safety",
             "cfg_text": "SPECIFICATION Spec\nCONSTANT N = 2\nINVARIANT W_Never\n"}))
        self.assertExit(r, 1)
        self.assertIn("WITNESS NOT REACHED", r.stdout)
        self.assertEqual(doc["results"][0]["result"], "pass")
        self.assertIn("SUITE FAILED", r.stdout)

    def test_surviving_mutant_fails_the_suite(self) -> None:
        r, _ = self.suite(self.one_check(
            {"name": "harmless", "kind": "mutant", "cfg": "MC.cfg", "expect": "violation",
             "mutate": [{"old": "/\\ x = N", "new": "/\\ x >= N"}]}))
        self.assertExit(r, 1)
        self.assertIn("MUTANT SURVIVED", r.stdout)

    def test_wrong_liveness_property_is_not_a_catch(self) -> None:
        r, _ = self.suite(self.one_check(
            {"name": "unfair", "kind": "mutant", "cfg": "MC.cfg", "expect": "liveness",
             "expect_property": "SomethingElse", "mutate": [{"old": "WF_vars(Next)", "new": "TRUE"}]}))
        self.assertExit(r, 1)
        self.assertIn("violated ['ReachesTop'], expected SomethingElse", r.stdout)

    def test_spec_that_does_not_parse(self) -> None:
        m = self.one_check({"name": "main", "cfg": "MC.cfg"})
        path = make_tiny(self.tmp, m)
        write(self.tmp / "Tiny.tla", TINY_SPEC.replace("Init == x = 0", "Init == x = "))
        r = run(SUITE, "suite", path, "--log-dir", self.tmp / "logs", "--workers", "1")
        self.assertExit(r, 1)
        self.assertIn("got=parse_error", r.stdout)
        self.assertIn("an error is never the expected failure", r.stdout)

    def test_min_distinct_states(self) -> None:
        r, _ = self.suite(self.one_check(
            {"name": "main", "cfg": "MC.cfg", "min_distinct_states": 50}))
        self.assertExit(r, 1)
        self.assertIn("only 3 distinct states (< 50)", r.stdout)

    def test_timeout_is_not_a_pass(self) -> None:
        write(self.tmp / "Forever.tla", "---- MODULE Forever ----\nEXTENDS Naturals\nVARIABLE x\n"
              "Init == x = 0\nNext == x' = x + 1\n====\n")
        write(self.tmp / "F.cfg", "INIT Init\nNEXT Next\n")
        m = {"spec": "Forever.tla", "checks": [{"name": "forever", "cfg": "F.cfg", "timeout": 4}],
             "waivers": dict.fromkeys(("witness", "mutant", "liveness", "purpose"), "test")}
        write(self.tmp / "f.json", json.dumps(m))
        r = run(SUITE, "suite", self.tmp / "f.json", "--log-dir", self.tmp / "logs", "--workers", "1")
        self.assertExit(r, 1)
        self.assertIn("got=timeout", r.stdout)

    def test_pluscal_spec_named_error(self) -> None:
        # pcal.trans prints "New file ErrorFlow.tla written." on success.
        write(self.tmp / "ErrorFlow.tla", "---- MODULE ErrorFlow ----\nEXTENDS Naturals\n"
              "(* --algorithm ErrorFlow\nvariables x = 0;\nbegin\n  step: x := 1;\nend algorithm; *)\n"
              "\\* BEGIN TRANSLATION\n\\* END TRANSLATION\n====\n")
        write(self.tmp / "ErrorFlow.cfg", "SPECIFICATION Spec\n")
        r = run(SUITE, "run", self.tmp / "ErrorFlow.tla", "--log-dir", self.tmp / "logs", "--workers", "1")
        self.assertNoTraceback(r)
        self.assertNotIn("PlusCal translation failed", self.out(r))
        self.assertExit(r, 0)

    def test_run_single_check(self) -> None:
        make_tiny(self.tmp)
        r = run(SUITE, "run", self.tmp / "Tiny.tla", "--cfg", "MC.cfg", "--log-dir", self.tmp / "l",
                "--workers", "1")
        self.assertExit(r, 0)
        self.assertIn("a single passing run is not evidence by itself", r.stdout)
        r = run(SUITE, "run", self.tmp / "Tiny.tla", "--cfg", "MC.cfg", "--expect", "safety",
                "--log-dir", self.tmp / "l", "--workers", "1")
        self.assertExit(r, 1)



class ActionExpectAndFailedMain(AuditCase):
    def test_action_is_a_valid_expect_judged_like_liveness(self) -> None:
        self.assertIn("action", suite_manifest.EXPECT_VALUES)
        self.assertTrue(tc.expectation_met("action", "liveness"))
        self.assertFalse(tc.expectation_met("action", "safety"))

    def test_failed_main_is_called_out(self) -> None:
        probs = self.audit(failed=["main"])
        self.assertTrue(any(p.startswith("main check failed (main)") for p in probs), probs)

    @needs_tlc
    def test_wrong_targets_fail_the_mutant(self) -> None:
        m = tiny_manifest()
        mut = next(c for c in m["checks"] if c["kind"] == "mutant" and c.get("expect") == "safety")
        mut["targets"] = "ReachesTop"  # it actually breaks Bounded
        mut.pop("expect_property", None)
        write(self.tmp / "checks.json", json.dumps(m))
        r = run(SUITE, "suite", self.tmp / "checks.json", "--workers", "1", "--log-dir", self.tmp / "l")
        self.assertExit(r, 1)
        self.assertIn("but targets says ['ReachesTop']", r.stdout)
        self.assertIn("log: ", r.stdout)  # a failed check names its log

    @needs_tlc
    def test_action_mutant_in_a_suite(self) -> None:
        spec = TINY_SPEC.replace("ReachesTop == []<>(x = N)",
                                 "ReachesTop == []<>(x = N)\n\n\\* @cite REQ-1\n"
                                 "UpOrReset == [][x' = x + 1 \\/ x' = 0]_vars")
        write(self.tmp / "Tiny.tla", spec)
        write(self.tmp / "Act.cfg", "SPECIFICATION Spec\nCONSTANT N = 2\nINVARIANT Bounded\n"
                                    "PROPERTY ReachesTop UpOrReset\n")
        m = tiny_manifest()
        m["checks"] = [
            {"name": "main", "kind": "main", "cfg": "Act.cfg", "expect": "pass"},
            {"name": "mutant step back", "kind": "mutant", "cfg": "Act.cfg",
             "mutate": [{"old": "/\\ x' = 0", "new": "/\\ x' = 1"}],
             "expect": "action", "targets": "UpOrReset", "expect_property": "UpOrReset"},
        ]
        m["waivers"] = {"witness": "t", "purpose": "t"}
        write(self.tmp / "checks.json", json.dumps(m))
        r = run(SUITE, "suite", self.tmp / "checks.json", "--workers", "1", "--log-dir", self.tmp / "l")
        self.assertIn("mutant step back", r.stdout)
        self.assertNotIn("Traceback", r.stdout + r.stderr)
        line = next(x for x in r.stdout.splitlines() if x.startswith("[") and "mutant step back" in x)
        self.assertTrue(line.startswith("[OK"), line)
        self.assertIn("expect=action", line)


if __name__ == "__main__":
    unittest.main()
