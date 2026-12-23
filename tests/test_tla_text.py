"""The TLA+ reader behind digests, host checks and generated runs, on source it has to get right."""
from __future__ import annotations

import io
import unittest
from functools import partial
from unittest import mock

from support import TINY_SPEC, TempDirCase, write

import tla_text
from tla_env import SetupError, run_script
from tla_text import Module, Spec
from tla_tokens import blank_comments, tokens


class ReaderCase(TempDirCase):
    def module(self, text: str) -> Module:
        return Module(self.tmp / "M.tla", text)

    def spec(self, text: str, name: str = "M") -> Spec:
        return Spec(write(self.tmp / f"{name}.tla", f"---- MODULE {name} ----\n{text}\n====\n"))


class Reading(ReaderCase):
    def test_comments_nest_and_strings_hide_markers(self) -> None:
        text = 'a (* b (* c *) d *) e "(* f" g \\* h\ni'
        self.assertEqual(blank_comments(text).split(), ["a", "e", '"(*', 'f"', "g", "i"])
        self.assertEqual(len(blank_comments(text)), len(text))
        self.assertEqual(blank_comments("a (* never closed\nb"), "a" + " " * 16 + "\n ")

    def test_fairness_is_split_from_its_variables(self) -> None:
        self.assertEqual([t.text for t in tokens("WF_vars(A) SF_<<x, y>>(B)")],
                         ["WF_", "vars", "(", "A", ")", "SF_", "<<", "x", ",", "y", ">>", "(", "B", ")"])

    def test_only_the_module_itself_counts(self) -> None:
        m = self.module("text before\n---- MODULE M ----\nA == 1\n---- MODULE Inner ----\nB == 2\n====\n"
                        "C == 3\n====\nD == 4\n")
        self.assertEqual([d.name for d in m.defs], ["A", "B", "C"])
        self.assertEqual([d.name for d in self.module("A == 1\n====\nB == 2").defs], ["A"])
        self.assertEqual([d.name for d in self.module("---- MODULE M ----\nA == 1").defs], ["A"])

    def test_every_kind_of_head(self) -> None:
        m = self.module("""---- MODULE M ----
Plain == 1
Op(a, B(_)) == a
f[x \\in S, y \\in T] == x
a \\prec b == a < b
a ++ b == a + b
a^+ == a
-. a == 0
LOCAL Hidden == 2
""")
        self.assertEqual([(d.name, list(d.params)) for d in m.defs],
                         [("Plain", []), ("Op", ["a", "B"]), ("f", []), ("\\prec", ["a", "b"]),
                          ("++", ["a", "b"]), ("^+", ["a"]), ("-.", ["a"]), ("Hidden", [])])
        self.assertEqual(m.defs[-1].text, "LOCAL Hidden == 2")
        self.assertNotIn("LOCAL", m.defs[-2].text)

    def test_a_head_it_does_not_know_counts_for_everything(self) -> None:
        for odd in ("{x} == 1", '"s" == 1'):
            m = self.module(f"---- MODULE M ----\nVARIABLE y\n{odd}\n")
            self.assertEqual([d.name for d in m.defs], ["=="], odd)
            self.assertTrue(m.loose)

    def test_declarations(self) -> None:
        m = self.module("---- MODULE M ----\nEXTENDS Naturals, TLC\nCONSTANTS N, Op(_, _), M\n"
                        "VARIABLES x, y\nVARIABLE z\nASSUME N > 0\nI == INSTANCE Other WITH a <- x\n")
        self.assertEqual((m.constants, m.variables), (["N", "Op", "M"], ["x", "y", "z"]))
        self.assertEqual(m.uses, ["Naturals", "TLC", "Other"])

    def test_let_definitions_belong_to_their_operator(self) -> None:
        m = self.module("---- MODULE M ----\nA == LET y == 1 IN y\nB == 2\n")
        self.assertEqual([d.name for d in m.defs], ["A", "B"])


class Meaning(ReaderCase):
    def test_left_sides(self) -> None:
        spec = self.spec("""VARIABLES x, y
A == x = 1 => y = 2
B == [](x = 1 ~> y = 2)
C == \\A p \\in {1, 2} : (x = p => y = p)
D == /\\ x = 1 => y = 1
     /\\ x = 2 => y = 2
E == [][x' > x => y' = y]_<<x, y>>
F == x = 1 /\\ y = 2
G == IF x = 1 THEN TRUE => FALSE ELSE TRUE
H(a) == a => x = 1
K == \\A p \\in {1, 2}
L == (x = 1) /\\ (y = 1)""")
        got = {n: [s.text for s in spec.left_sides(n)] for n in "ABCDEFGHKL"}
        self.assertEqual(got, {"A": ["x = 1"], "B": ["x = 1"], "C": ["x = p"], "D": ["x = 1", "x = 2"],
                               "E": ["x' > x"], "F": [], "G": [], "H": [], "K": [], "L": []})
        self.assertIn("\\E p \\in {1, 2} :", spec.left_sides("C")[0].formula)
        self.assertEqual([spec.left_sides(n)[0].action for n in "AE"], [False, True])

    def test_what_else_a_property_needs(self) -> None:
        spec = self.spec("""VARIABLES x, y
A == ~(x = 1) \\/ y = 2
B == y = 2 \\/ ~x \\/ ~(y = 1)
C == ~x \\/ ~y
D == x = 1 \\/ y = 2
E == \\/ ~x
     \\/ y = 1
       \\/ ~y
F == \\A p \\in x : y = p
G == [][\\A p \\in x', q \\in y : p = q]_x
H == \\A p \\in x : \\A q \\in p : (q = y => TRUE)
I == Named
Named == /\\ A
         /\\ x = 1 => y = 1
J == ~x \\/ y <=> x
K == ~x""")
        got = {n: [s.text for s in spec.left_sides(n)] for n in "ABCDEFGHIJK"}
        self.assertEqual(got, {
            "A": ["(x = 1)"], "B": ["x /\\ (y = 1)"], "C": [], "D": [], "E": ["x"], "F": ["some p \\in x"],
            "G": ["some p \\in x', q \\in y"], "H": ["q = y"], "I": ["(x = 1)", "x = 1"], "J": [], "K": []})
        self.assertEqual(spec.left_sides("F")[0].formula, "~(\\E p \\in x : TRUE)")
        self.assertEqual([spec.left_sides(n)[0].action for n in "FG"], [False, True])
        self.assertIn("\\E p \\in x : \\E q \\in p : ", spec.left_sides("H")[0].formula)

    def test_what_a_behavior_takes_for_granted(self) -> None:
        spec = self.spec("""VARIABLE x
Next == x' = 1
Up == [](x = 1)
Spec == /\\ x = 0 /\\ [][Next]_x /\\ WF_x(Next)
        /\\ []<>(x = 1)
        /\\ ~Up
Plain == x = 0 /\\ [][Next]_x /\\ \\A i \\in {1} : SF_x(Next)
Two == x = 0 /\\ [][Next \\/ x' = 2]_x""")
        self.assertEqual(spec.assumptions("Spec"), ["[]<>(x = 1)", "Up == [](x = 1)"])
        self.assertEqual(spec.fairness("Spec"), ["[]<>(x = 1)", "Up == [](x = 1)", "WF_x(Next)"])
        self.assertEqual(spec.assumptions("Plain"), [])
        self.assertEqual([spec.steps(n) for n in ("Spec", "Plain", "Two")], [{"Next"}, {"Next"}, set()])

    def test_the_arms_of_a_case_are_not_always(self) -> None:
        def assumed(says: str) -> list[str]:
            return self.spec(TINY_SPEC.replace("WF_vars(Next)", says)).assumptions("Spec")
        for says in ("WF_vars(Pick)", "(CASE x = 1 -> TRUE [] x = N -> FALSE [] OTHER -> x' = 1)",
                     'x = (CASE N = 1 -> "a" [] N \\in {2} -> x\' [] f[x] -> (1) [] OTHER -> 1)'):
            pick = "Next ==\n  CASE x = 1 -> x' = 2\n    [] x = N -> x' = 0\n    [] OTHER -> FALSE\n\nPick =="
            with self.subTest(says):
                spec = TINY_SPEC.replace("WF_vars(Next)", says).replace("Next ==", pick)
                self.assertEqual(self.spec(spec).assumptions("Spec"), [])
        for says in ("(CASE x = 1 -> [](x = 1) [] OTHER -> TRUE)", "(IF x = 1 THEN [](x < 9) ELSE TRUE)",
                     "(CASE x = 1 -> TRUE [] OTHER -> [](x < 9))"):
            with self.subTest(says):
                self.assertEqual(len(assumed(says)), 1)

    def test_a_header_after_a_double_line(self) -> None:
        # TLC passes over the first of these. Reading it would show a module TLC never sees.
        m = self.module("==== MODULE M ----\nA == 1\n====\n---- MODULE M ----\nB == 1\n====\n")
        self.assertEqual([d.name for d in m.defs], ["B"])
        for lead in ("----\tMODULE M ----\n", "----\nMODULE M ----\n"):
            with self.assertRaisesRegex(SetupError, "line 1: this looks like a module header"):
                self.module(f"{lead}A == 1\n====\n---- MODULE M ----\nB == 1\n====\n")

    def test_a_file_that_is_not_utf8(self) -> None:
        (self.tmp / "L.tla").write_bytes(b"---- MODULE L ----\n\\* caf\xe9\n====\n")
        with self.assertRaisesRegex(SetupError, r"L\.tla isn't UTF-8 \(byte 25\); save it as UTF-8"):
            tla_text.Spec(self.tmp / "L.tla")

    def test_what_happens_in_the_end(self) -> None:
        spec = self.spec("VARIABLE x\nLive == <>(x = 1)\nVia == Live\nStep == [][x' = x]_x\nInv == x = 1\n"
                         "Fair == WF_x(x' = 1)")
        self.assertEqual([n for n in ("Live", "Via", "Step", "Inv", "Fair") if spec.is_temporal(n)],
                         ["Live", "Via", "Fair"])

    def test_actions_of_the_next_state_relation(self) -> None:
        spec = self.spec("VARIABLE x\nInc(n) == x' = x + n\nIdle == UNCHANGED x\nSmall == x < 3\n"
                         "Both == Inc(1) \\/ Idle\nNext == Both \\/ (Small /\\ Inc(2))\nOther == TRUE")
        self.assertEqual(spec.next_actions(), ["Inc", "Idle"])
        self.assertEqual(spec.next_actions("Other"), [])

    def test_fairness_as_written(self) -> None:
        spec = self.spec("VARIABLES x, y\nA == x' = 1\nSpec == [][A]_x /\\ WF_<<x, y>>(A) /\\ SF_x( A )")
        self.assertEqual(spec.fairness("Spec"), ["WF_<<x, y>>(A)", "SF_x( A )"])

    def test_modules_that_touch_the_host(self) -> None:
        write(self.tmp / "Json.tla", "---- MODULE Json ----\n====\n")  # a copy doesn't make it safe
        spec = self.spec("EXTENDS Naturals, Json, Mystery\n---- MODULE Inner ----\n====\nI == INSTANCE Inner")
        self.assertEqual(spec.host_modules(), ["Json", "Mystery"])


class CommandLine(ReaderCase):
    def test_prints_a_digest_and_the_definitions(self) -> None:
        path = str(write(self.tmp / "Tiny.tla", TINY_SPEC))
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(tla_text.main([path, "Bounded"]), 0)
        self.assertRegex(out.getvalue(), r"^Bounded sha256:[0-9a-f]{64}\nBounded == x <= N")
        for args, needle in (([path, "Nope"], "Nope is not defined"), (["gone.tla", "A"], "spec not found")):
            with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                self.assertEqual(run_script(partial(tla_text.main, args)), 2)
            self.assertIn(needle, err.getvalue())


class Writers(TempDirCase):
    def test_which_actions_a_property_waits_for(self) -> None:
        spec = tla_text.Spec(write(self.tmp / "S.tla", r"""---- MODULE S ----
VARIABLES a, b, c
vars == <<a, b, c>>
SetB(v) == b' = v
One == a' = 1 /\ UNCHANGED <<b, c>>
Two == SetB(2) /\ UNCHANGED <<a, c>>
Three == <<c>>' = <<3>> /\ UNCHANGED <<a, b>>
Four == vars' = <<4, 4, 4>>
Next == One \/ Two \/ Three \/ Four
Low == a < 9
OnlyUp == [][b' >= b]_vars
Ends == <>(a = 1)
Shift == [][TRUE]_<<a, b>>
====
"""))
        self.assertEqual(spec.writers("Low"), ["One", "Three", "Four"])  # a primed tuple: any it names
        self.assertEqual(spec.writers("OnlyUp"), ["Two", "Three", "Four"])
        self.assertEqual(spec.writers("Shift"), ["One", "Two", "Three", "Four"])  # says nothing by itself
        self.assertEqual(spec.writers("Ends"), ["One", "Two", "Three", "Four"])  # any may have to happen


if __name__ == "__main__":
    unittest.main()
