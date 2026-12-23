"""mutate.py: which mutants it makes, what it leaves alone, and the run verdict."""
from __future__ import annotations

import io
import json
import unittest
from collections.abc import Sequence
from unittest import mock

import support
from support import TINY_CFG, TINY_SPEC, TempDirCase, needs_tlc, run, write

import mutate
import tla_cfg
import tlc_check
from suite_audit import CheckResult
from suite_manifest import Check

MUTATE = support.TLA_SCRIPTS / "mutate.py"
SUITE = support.TLA_SCRIPTS / "tlc_check.py"


class FindMutants(unittest.TestCase):
    def mutants(self, spec: str = TINY_SPEC, cfg: str = TINY_CFG,
                ops: Sequence[str] = mutate.OPS) -> list[mutate.Mutant]:
        return mutate.find_mutants(spec, cfg, ops)

    def test_operators_on_tiny(self) -> None:
        got = {(m.op, m.after) for m in self.mutants()}
        self.assertIn(("guard", "/\\ TRUE"), got)
        self.assertIn(("assign", "/\\ x' = x"), got)
        self.assertIn(("compare", "/\\ x <= N"), got)
        self.assertIn(("fairness", "Spec == Init /\\ [][Next]_vars /\\ TRUE"), got)

    def test_each_old_text_occurs_once(self) -> None:
        for m in self.mutants():
            self.assertEqual(TINY_SPEC.count(m.old), 1, m.label())

    def test_checked_properties_and_witnesses_are_left_alone(self) -> None:
        for m in self.mutants():
            for name in ("Bounded", "ReachesTop", "W_Top", "W_Never"):
                self.assertNotIn(name, m.before, m.label())

    def test_ops_filter(self) -> None:
        self.assertTrue(all(m.op == "compare" for m in self.mutants(ops=["compare"])))

    def test_type_invariant_is_never_mutated(self) -> None:
        spec = TINY_SPEC.replace("vars == <<x>>", "vars == <<x>>\nTypeOK == x < 10")
        self.assertFalse(any("TypeOK" in m.before for m in self.mutants(spec, "")))

    def test_pluscal_only_mutates_the_algorithm(self) -> None:
        spec = ("---- MODULE P ----\nEXTENDS Naturals\n(* --fair algorithm P\nvariables x = 0;\n"
                "define\n  Small == x < 3\nend define;\nfair process w \\in {1, 2}\nbegin\n"
                "  a: await x < 2;\n  b: x := x + 1;\nend process;\nend algorithm; *)\n"
                "\\* BEGIN TRANSLATION\nNext == x < 5\n\\* END TRANSLATION\n====\n")
        got = self.mutants(spec, "")
        ops = {(m.op, m.after) for m in got}
        self.assertIn(("guard", "a: await TRUE;"), ops)
        self.assertIn(("assign", "b: skip;"), ops)
        self.assertIn(("fairness", "(* --algorithm P"), ops)
        self.assertIn(("fairness", "process w \\in {1, 2}"), ops)
        self.assertFalse(any("Small" in m.before or "Next" in m.before for m in got))


class CommandLineWithoutTLC(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.spec = write(self.tmp / "Tiny.tla", TINY_SPEC)
        write(self.tmp / "MC.cfg", TINY_CFG)

    def test_list(self) -> None:
        r = run(MUTATE, "list", self.spec, "--cfg", "MC.cfg")
        self.assertExit(r, 0)
        n = len(mutate.find_mutants(TINY_SPEC, TINY_CFG, mutate.OPS))
        self.assertIn(f"{n} mutants", r.stdout)

    def test_checks_are_valid_suite_entries(self) -> None:
        out = self.tmp / "mutants out.json"
        r = run(MUTATE, "checks", self.spec, "--cfg", "MC.cfg", "--out", out)
        self.assertExit(r, 0)
        entries = json.loads(out.read_text(encoding="utf-8"))
        self.assertTrue(entries)
        for e in entries:
            self.assertEqual(e["kind"], "mutant")
            self.assertEqual(TINY_SPEC.count(e["mutate"][0]["old"]), 1)
        fair = [e for e in entries if e["expect"] == "liveness"]
        self.assertEqual(fair[0]["targets"], "ReachesTop")

    def test_checks_with_two_liveness_properties_target_both(self) -> None:
        write(self.tmp / "Two.cfg", "SPECIFICATION Spec\nCONSTANT N = 2\nPROPERTY ReachesTop Other\n")
        r = run(MUTATE, "checks", self.spec, "--cfg", "Two.cfg")
        self.assertExit(r, 0)
        fair = [e for e in json.loads(r.stdout) if e["expect"] == "liveness"]
        self.assertEqual(fair[0]["targets"], ["ReachesTop", "Other"])

    def test_unknown_operator(self) -> None:
        r = run(MUTATE, "list", self.spec, "--ops", "guard,swap")
        self.assertExit(r, 2)
        self.assertIn("unknown operator", r.stderr)

    def test_missing_spec(self) -> None:
        r = run(MUTATE, "list", self.tmp / "Gone.tla")
        self.assertExit(r, 2)
        self.assertIn("spec not found", r.stderr)

    def test_run_without_cfg(self) -> None:
        r = run(MUTATE, "run", self.spec, "--cfg", "Nope.cfg")
        self.assertExit(r, 2)
        self.assertIn("cfg not found", r.stderr)

    def test_run_with_only_type_invariants(self) -> None:
        write(self.tmp / "T.cfg", "SPECIFICATION Spec\nCONSTANT N = 2\nINVARIANT TypeOK\n")
        r = run(MUTATE, "run", self.spec, "--cfg", "T.cfg")
        self.assertExit(r, 2)  # nothing was judged, and 1 would say that a property catches nothing
        self.assertIn("nothing for a mutant to break", r.stderr)
        self.assertNotIn("every property was broken", r.stdout)

    def test_run_with_no_sites(self) -> None:
        write(self.tmp / "Empty.tla", "---- MODULE Empty ----\nVARIABLE x\nInit == x = 0\n====\n")
        write(self.tmp / "Empty.cfg", "INIT Init\nINVARIANT Inv\n")
        r = run(MUTATE, "run", self.tmp / "Empty.tla")
        self.assertExit(r, 2)
        self.assertIn("no mutation sites found", r.stderr)


@needs_tlc
class RunWithTLC(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.spec = write(self.tmp / "Tiny.tla", TINY_SPEC)
        write(self.tmp / "MC.cfg", TINY_CFG)

    def test_every_property_broken(self) -> None:
        out = self.tmp / "result.json"
        r = run(MUTATE, "run", self.spec, "--cfg", "MC.cfg", "--json", out, "--workers", "1",
                "--log-dir", self.tmp / "logs")
        self.assertExit(r, 0)
        self.assertIn("RESULT: every property was broken by at least one mutant.", r.stdout)
        doc = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(doc["unbroken"], [])
        statuses = {m["status"] for m in doc["mutants"]}
        self.assertIn("caught", statuses)
        self.assertIn("survived", statuses)  # Reset's x' = 0 -> x' = x changes nothing checked
        self.assertTrue(doc["kills"]["Bounded"])
        self.assertTrue(doc["kills"]["ReachesTop"])

    def test_spec_that_already_fails_is_not_mutated(self) -> None:
        # With the witness as the property, the unmutated spec fails; every mutant would too.
        write(self.tmp / "W.cfg", "SPECIFICATION Spec\nCONSTANT N = 2\nINVARIANT W_Top\n")
        r = run(MUTATE, "run", self.spec, "--cfg", "W.cfg", "--workers", "1", "--log-dir", self.tmp / "logs")
        self.assertExit(r, 2)
        self.assertIn("the unmutated spec doesn't pass", r.stderr)
        self.assertNotIn("every property was broken", r.stdout)
        self.assertNotIn("caught", r.stdout)

    def test_generated_checks_run_in_a_suite(self) -> None:
        r = run(MUTATE, "checks", self.spec, "--cfg", "MC.cfg", "--ops", "fairness")
        entries = json.loads(r.stdout)
        manifest = {"spec": "Tiny.tla", "waivers": {"witness": "t", "purpose": "t"},
                    "checks": [{"name": "main", "cfg": "MC.cfg"}, *entries]}
        write(self.tmp / "checks.json", json.dumps(manifest))
        r = run(SUITE, "suite", self.tmp / "checks.json", "--workers", "1", "--log-dir", self.tmp / "l")
        self.assertExit(r, 0)



HOLDS_SPEC = r"""---- MODULE Holds ----
EXTENDS Naturals, FiniteSets
CONSTANT Seats
VARIABLES held, sold, ok
vars == <<held, sold, ok>>

Init == held = {} /\ sold = {} /\ ok = TRUE

Hold(s) ==
    /\ s \notin held
    /\ s \notin sold
    /\ held' = held \cup {s}
    /\ UNCHANGED <<sold, ok>>

Buy(s) ==
    /\ s \in held
    /\ sold' = sold \cup {s}
    /\ held' = held \ {s}
    /\ UNCHANGED ok

Ping ==
    /\ ok = TRUE
    /\ UNCHANGED vars

Next == (\E s \in Seats : Hold(s) \/ Buy(s)) \/ Ping
Spec == Init /\ [][Next]_vars

NoOverlap == held \cap sold = {}
SoldOnce == Cardinality(sold) <= Cardinality(Seats)
====
"""
HOLDS_CFG = 'SPECIFICATION Spec\nCONSTANT Seats = {"s1", "s2"}\nINVARIANT NoOverlap SoldOnce\n'


class GuardsAndActions(unittest.TestCase):
    def guards(self, spec: str = HOLDS_SPEC) -> set[str]:
        return {m.before.strip() for m in mutate.find_mutants(spec, HOLDS_CFG, ("guard",))}

    def test_every_unprimed_conjunct_gets_a_guard_mutant(self) -> None:
        got = self.guards()
        self.assertIn("/\\ s \\notin held", got)
        self.assertIn("/\\ s \\notin sold", got)  # the second conjunct, not just the first

    def test_primed_and_unchanged_conjuncts_are_not_guards(self) -> None:
        got = self.guards()
        self.assertFalse(any("'" in g or "UNCHANGED" in g for g in got), got)

    def test_an_action_that_only_has_unchanged_is_still_an_action(self) -> None:
        self.assertIn("/\\ ok = TRUE", self.guards())


class CfgWithOnly(unittest.TestCase):
    def test_replaces_checked_names_and_keeps_constants(self) -> None:
        cfg = ('SPECIFICATION Spec\nCONSTANTS\n  Name = "a b"\n  N = 2\nINVARIANT A B\n'
               'PROPERTY Live\n')
        out = tla_cfg.cfg_with_only(cfg, "Live")
        self.assertIn('Name = "a b"', out)
        self.assertIn("N = 2", out)
        self.assertNotIn("INVARIANT A", out)
        self.assertTrue(out.rstrip().endswith("PROPERTY Live"))
        out = tla_cfg.cfg_with_only(cfg, "B")
        self.assertNotIn("PROPERTY", out)
        self.assertTrue(out.rstrip().endswith("INVARIANT B"))


class Limits(TempDirCase):
    def test_the_limit_follows_the_unmutated_run(self) -> None:
        self.assertEqual([mutate.time_limit(s) for s in (0.5, 4, 4.01, 60)], [20, 20, 21, 300])

    @needs_tlc
    def test_a_mutant_without_an_end_has_no_verdict(self) -> None:
        # Without its bound the counter climbs forever, and no property minds.
        spec = write(self.tmp / "Up.tla", "---- MODULE Up ----\nEXTENDS Naturals\nVARIABLE x\nInit == x = 0\n"
                     "Inc ==\n    /\\ x < 3\n    /\\ x' = x + 1\nNext == Inc \\/ (x = 3 /\\ x' = x)\n"
                     "Spec == Init /\\ [][Next]_x\nWhole == x \\in Nat\n====\n")
        write(self.tmp / "Up.cfg", "SPECIFICATION Spec\nINVARIANT Whole\n")
        out = self.tmp / "out.json"
        r = run(MUTATE, "run", spec, "--ops", "guard", "--timeout", "4", "--json", out)
        self.assertExit(r, 1)  # nothing breaks Whole
        doc = json.loads(out.read_text(encoding="utf-8"))
        endless = [m["id"] for m in doc["mutants"] if m["before"] == "/\\ x < 3"]
        self.assertEqual((doc["timed_out"], doc["limit_seconds"]), (endless, 4))
        self.assertEqual(doc["mutants"][0]["status"], "timeout")
        self.assertIn("0 caught", r.stdout)
        self.assertIn("1 timed out", r.stdout)
        self.assertIn(f"No verdict after 4 seconds: {endless[0]}", r.stdout)


class ReCheckAlone(TempDirCase):
    """TLC reports only the first broken invariant, so the second looks unbroken unless each
    property is re-checked on its own."""

    @needs_tlc
    def test_second_invariant_is_credited(self) -> None:
        spec = TINY_SPEC.replace("ReachesTop == []<>(x = N)",
                                 "ReachesTop == []<>(x = N)\n\nBelowTop == x < N + 1")
        write(self.tmp / "Tiny.tla", spec)
        write(self.tmp / "Both.cfg", "SPECIFICATION Spec\nCONSTANT N = 2\nINVARIANT Bounded BelowTop\n")
        out = self.tmp / "r.json"
        r = run(MUTATE, "run", self.tmp / "Tiny.tla", "--cfg", "Both.cfg", "--ops", "guard",
                "--json", out, "--workers", "1", "--log-dir", self.tmp / "logs")
        self.assertExit(r, 0)
        self.assertIn("alone, also breaks BelowTop", r.stdout)
        self.assertEqual(len(json.loads(out.read_text(encoding="utf-8"))["kills"]["BelowTop"]), 1)

    def test_type_invariants_stay_and_the_first_hit_ends_it(self) -> None:
        cfg = "SPECIFICATION Spec\nINVARIANT TypeOK Safe Last\nPROPERTY Live\n"
        made = [mutate.Mutant("guard", n, "a", "b", "a", "b", f"m{n}") for n in (1, 2, 3)]
        asked: list[tuple[str, list[str]]] = []

        def check(name: str, _: mutate.Mutant, cfg_text: str) -> CheckResult:
            asked.append((name, tla_cfg.checked_names(tla_cfg.parse_cfg(cfg_text))))
            broke = ["Last"] if name == "m2-only-Last" else ["TypeOK"]
            return CheckResult(Check(name), "safety", ok=True, violated=broke)
        run_ = mutate.MutationRun.__new__(mutate.MutationRun)
        run_.source = mutate.Source(self.tmp / "S.tla", "MC.cfg", cfg, made)
        run_.props, run_.kills = ["Safe", "Last"], {"Safe": ["m1"], "Last": []}
        run_.rows = [mutate.Row(m, CheckResult(Check("x"), "safety", ok=True)) for m in made]
        with mock.patch.object(run_, "check", check), mock.patch("sys.stdout", new_callable=io.StringIO):
            run_.recheck_alone()
        self.assertEqual(asked, [("m1-only-Last", ["Last", "TypeOK"]), ("m2-only-Last", ["Last", "TypeOK"])])
        self.assertEqual(run_.kills["Last"], ["m2"])


class KeptVerdicts(TempDirCase):
    """What a run found stays found, for the next one with the same spec, cfg and options."""

    def setUp(self) -> None:
        super().setUp()
        self.spec = write(self.tmp / "Tiny.tla", TINY_SPEC)
        write(self.tmp / "MC.cfg", TINY_CFG)
        self.ran: list[str] = []
        self.stop_at = 99

    def tlc(self, check: Check, *_: object) -> CheckResult:
        self.ran.append(check.name)
        if len(self.ran) == self.stop_at:
            raise KeyboardInterrupt
        log = write(self.tmp / "logs" / f"{check.name}.log", check.name)
        if check.kind == "main":
            return CheckResult(check, "pass", ok=True, log_file=str(log), seconds=30)
        return CheckResult(check, "safety", ok=True, violated=["Bounded", "ReachesTop"], log_file=str(log))

    def go(self, *extra: str) -> str:
        self.ran = []
        runner = tlc_check.Runner("java", write(self.tmp / "t.jar", ""), self.tmp / "logs")
        args = ["mutate.py", "run", str(self.spec), "--cfg", "MC.cfg", "--json", str(self.tmp / "m.json")]
        with mock.patch.object(mutate, "make_runner", return_value=runner), \
                mock.patch.object(tlc_check, "run_tlc", side_effect=self.tlc), \
                mock.patch("sys.argv", [*args, *extra]), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(mutate.main(), 0)
        return out.getvalue()

    def test_stopped_and_started_again(self) -> None:
        count = len(mutate.find_mutants(TINY_SPEC, TINY_CFG, mutate.OPS))
        self.stop_at = 4
        with self.assertRaises(KeyboardInterrupt):
            self.go()
        self.stop_at = 99
        said = self.go()
        self.assertEqual(len(self.ran), count - 2)
        self.assertIn(f"... 2 of {count} verdicts are there from an earlier run", said)
        about = round((count - 2) * 30 / 60)
        self.assertIn(f"... {count - 2} mutants to run, one at a time. The unmutated spec took 30 "
                      f"seconds, so about {about} min; each may run for 150 seconds", said)
        doc = json.loads((self.tmp / "m.json").read_text(encoding="utf-8"))
        self.assertEqual({m["log_file"].split("/")[0] for m in doc["mutants"]}, {"logs"})
        self.assertEqual({m["action"] for m in doc["mutants"]}, {"Inc", "Reset", "Spec"})

        write(self.spec, TINY_SPEC.replace("Reset ==", "\\* A comment moves the lines below it.\nReset =="))
        self.assertNotIn("one at a time", self.go())
        self.assertEqual(self.ran, [])
        self.go("--again")
        self.assertEqual(len(self.ran), count + 1)
        self.go("--timeout", "9")  # another limit, so other verdicts
        self.assertEqual(len(self.ran), count + 1)
        write(self.spec, TINY_SPEC.replace("x' = 0", "x' = 1"))
        self.go()
        self.assertEqual(len(self.ran), count + 1)

    def test_a_label_is_the_place_in_pluscal(self) -> None:
        spec = ("---- MODULE P ----\n(* --fair algorithm P\nvariables x = 0;\n"
                "fair process w \\in {1, 2}\nbegin\n  Wait: await x < 2;\n    x := x + 1;\n"
                "end process;\nend algorithm; *)\n====\n")
        got = {(m.op, m.action) for m in mutate.find_mutants(spec, "", mutate.OPS)}
        self.assertEqual(got, {("fairness", ""), ("guard", "Wait"), ("compare", "Wait"), ("assign", "Wait")})


if __name__ == "__main__":
    unittest.main()
