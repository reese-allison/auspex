"""mutate.py: which mutants it makes, what it leaves alone, and the run verdict."""
from __future__ import annotations

import json
import unittest

import support
from support import TINY_CFG, TINY_SPEC, TempDirCase, needs_tlc, run, write

import mutate

MUTATE = support.TLA_SCRIPTS / "mutate.py"
SUITE = support.TLA_SCRIPTS / "tlc_check.py"


class FindMutants(unittest.TestCase):
    def mutants(self, spec=TINY_SPEC, cfg=TINY_CFG, ops=mutate.OPS):
        return mutate.find_mutants(spec, cfg, tuple(ops))

    def test_operators_on_tiny(self):
        got = {(m.op, m.after) for m in self.mutants()}
        self.assertIn(("guard", "/\\ TRUE"), got)
        self.assertIn(("assign", "/\\ x' = x"), got)
        self.assertIn(("compare", "/\\ x <= N"), got)
        self.assertIn(("fairness", "Spec == Init /\\ [][Next]_vars /\\ TRUE"), got)

    def test_each_old_text_occurs_once(self):
        for m in self.mutants():
            self.assertEqual(TINY_SPEC.count(m.old), 1, m.label())

    def test_checked_properties_and_witnesses_are_left_alone(self):
        for m in self.mutants():
            for name in ("Bounded", "ReachesTop", "W_Top", "W_Never"):
                self.assertNotIn(name, m.before, m.label())

    def test_ops_filter(self):
        self.assertTrue(all(m.op == "compare" for m in self.mutants(ops=["compare"])))

    def test_type_invariant_is_never_mutated(self):
        spec = TINY_SPEC.replace("vars == <<x>>", "vars == <<x>>\nTypeOK == x < 10")
        self.assertFalse(any("TypeOK" in m.before for m in self.mutants(spec, "")))

    def test_pluscal_only_mutates_the_algorithm(self):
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
    def setUp(self):
        super().setUp()
        self.spec = write(self.tmp / "Tiny.tla", TINY_SPEC)
        write(self.tmp / "MC.cfg", TINY_CFG)

    def test_list(self):
        r = run(MUTATE, "list", self.spec, "--cfg", "MC.cfg")
        self.assertExit(r, 0)
        n = len(mutate.find_mutants(TINY_SPEC, TINY_CFG, mutate.OPS))
        self.assertIn(f"{n} mutants", r.stdout)

    def test_checks_are_valid_suite_entries(self):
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

    def test_checks_with_two_liveness_properties_target_both(self):
        write(self.tmp / "Two.cfg", "SPECIFICATION Spec\nCONSTANT N = 2\nPROPERTY ReachesTop Other\n")
        r = run(MUTATE, "checks", self.spec, "--cfg", "Two.cfg")
        self.assertExit(r, 0)
        fair = [e for e in json.loads(r.stdout) if e["expect"] == "liveness"]
        self.assertEqual(fair[0]["targets"], ["ReachesTop", "Other"])

    def test_unknown_operator(self):
        r = run(MUTATE, "list", self.spec, "--ops", "guard,swap")
        self.assertExit(r, 2)
        self.assertIn("unknown operator", r.stderr)

    def test_missing_spec(self):
        r = run(MUTATE, "list", self.tmp / "Gone.tla")
        self.assertExit(r, 2)
        self.assertIn("spec not found", r.stderr)

    def test_run_without_cfg(self):
        r = run(MUTATE, "run", self.spec, "--cfg", "Nope.cfg")
        self.assertExit(r, 2)
        self.assertIn("cfg not found", r.stderr)

    def test_run_with_only_type_invariants(self):
        write(self.tmp / "T.cfg", "SPECIFICATION Spec\nCONSTANT N = 2\nINVARIANT TypeOK\n")
        r = run(MUTATE, "run", self.spec, "--cfg", "T.cfg")
        self.assertExit(r, 1)
        self.assertIn("nothing for a mutant to break", r.stdout)
        self.assertNotIn("every property was broken", r.stdout)

    def test_run_with_no_sites(self):
        write(self.tmp / "Empty.tla", "---- MODULE Empty ----\nVARIABLE x\nInit == x = 0\n====\n")
        write(self.tmp / "Empty.cfg", "INIT Init\nINVARIANT Inv\n")
        r = run(MUTATE, "run", self.tmp / "Empty.tla")
        self.assertExit(r, 1)
        self.assertIn("no mutation sites found", r.stdout)


@needs_tlc
class RunWithTLC(TempDirCase):
    def setUp(self):
        super().setUp()
        self.spec = write(self.tmp / "Tiny.tla", TINY_SPEC)
        write(self.tmp / "MC.cfg", TINY_CFG)

    def test_every_property_broken(self):
        out = self.tmp / "result.json"
        r = run(MUTATE, "run", self.spec, "--cfg", "MC.cfg", "--json", out, "--workers", "1",
                "--log-dir", self.tmp / "logs")
        self.assertExit(r, 0)
        self.assertIn("RESULT: every property was broken by at least one mutant.", r.stdout)
        doc = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(doc["unbroken"], [])
        statuses = {m["status"] for m in doc["mutants"]}
        self.assertIn("caught", statuses)
        self.assertIn("SURVIVED", statuses)  # Reset's x' = 0 -> x' = x changes nothing checked
        self.assertTrue(doc["kills"]["Bounded"])
        self.assertTrue(doc["kills"]["ReachesTop"])

    def test_spec_that_already_fails_is_not_mutated(self):
        # With the witness as the property, the unmutated spec fails; every mutant would too.
        write(self.tmp / "W.cfg", "SPECIFICATION Spec\nCONSTANT N = 2\nINVARIANT W_Top\n")
        r = run(MUTATE, "run", self.spec, "--cfg", "W.cfg", "--workers", "1", "--log-dir", self.tmp / "logs")
        self.assertExit(r, 1)
        self.assertIn("the unmutated spec doesn't pass", r.stdout)
        self.assertNotIn("every property was broken", r.stdout)
        self.assertNotIn("caught", r.stdout)

    def test_generated_checks_run_in_a_suite(self):
        r = run(MUTATE, "checks", self.spec, "--cfg", "MC.cfg", "--ops", "fairness")
        entries = json.loads(r.stdout)
        manifest = {"spec": "Tiny.tla", "waivers": {"witness": "t", "purpose": "t"},
                    "checks": [{"name": "main", "cfg": "MC.cfg"}] + entries}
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
    def guards(self, spec=HOLDS_SPEC):
        return {m.before.strip() for m in mutate.find_mutants(spec, HOLDS_CFG, ("guard",))}

    def test_every_unprimed_conjunct_gets_a_guard_mutant(self):
        got = self.guards()
        self.assertIn("/\\ s \\notin held", got)
        self.assertIn("/\\ s \\notin sold", got)  # the second conjunct, not just the first

    def test_primed_and_unchanged_conjuncts_are_not_guards(self):
        got = self.guards()
        self.assertFalse(any("'" in g or "UNCHANGED" in g for g in got), got)

    def test_an_action_that_only_has_unchanged_is_still_an_action(self):
        self.assertIn("/\\ ok = TRUE", self.guards())


class CfgWithOnly(unittest.TestCase):
    def test_replaces_checked_names_and_keeps_constants(self):
        cfg = ('SPECIFICATION Spec\nCONSTANTS\n  Name = "a b"\n  N = 2\nINVARIANT A B\n'
               'PROPERTY Live\n')
        sections = mutate.tc.parse_cfg(cfg)
        out = mutate.cfg_with_only(cfg, sections, "Live")
        self.assertIn('Name = "a b"', out)
        self.assertIn("N = 2", out)
        self.assertNotIn("INVARIANT A", out)
        self.assertTrue(out.rstrip().endswith("PROPERTY Live"))
        out = mutate.cfg_with_only(cfg, sections, "B")
        self.assertNotIn("PROPERTY", out)
        self.assertTrue(out.rstrip().endswith("INVARIANT B"))


class ReCheckAlone(TempDirCase):
    """TLC reports only the first broken invariant, so the second looks unbroken unless each
    property is re-checked on its own."""

    @needs_tlc
    def test_second_invariant_is_credited(self):
        spec = TINY_SPEC.replace("ReachesTop == []<>(x = N)",
                                 "ReachesTop == []<>(x = N)\n\nBelowTop == x < N + 1")
        write(self.tmp / "Tiny.tla", spec)
        write(self.tmp / "Both.cfg", "SPECIFICATION Spec\nCONSTANT N = 2\nINVARIANT Bounded BelowTop\n")
        out = self.tmp / "r.json"
        r = run(MUTATE, "run", self.tmp / "Tiny.tla", "--cfg", "Both.cfg", "--ops", "guard",
                "--json", out, "--workers", "1", "--log-dir", self.tmp / "logs")
        self.assertExit(r, 0)
        self.assertIn("alone, also breaks BelowTop", r.stdout)
        self.assertTrue(json.loads(out.read_text(encoding="utf-8"))["kills"]["BelowTop"])


if __name__ == "__main__":
    unittest.main()
