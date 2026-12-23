"""suite_actors.py: for whose sake a step is taken, and which of those sets are too small."""
from __future__ import annotations

import unittest

from support import TempDirCase, write

from suite_actors import Actors
from tla_text import Spec

SPEC = r"""---- MODULE Shop ----
EXTENDS Naturals
CONSTANTS Clerks, Old, New, Goods, Starts, N, P, Quorums, None
VARIABLES x, open
vars == <<x, open>>

Everyone == Old \cup New
Numbered == 0..N-1
Counted == 1..P
Loop == Loop

Init == \E s \in Starts : x = s /\ open = {}
Sell(c) == x' = x + 1 /\ UNCHANGED open
Look(c) ==
    /\ \E q \in Quorums : x \in q
    /\ x' = 0
    /\ UNCHANGED open
Shut == \E o \in open :
    /\ o > 1
    /\ open' = open \ {o}
    /\ x' = x
%s
Spec == Init /\ [][Next]_vars /\ WF_vars(Next)
====
"""
CFG = """SPECIFICATION Spec
CONSTANTS
  Clerks = {c1, c2}
  Old = {s1}
  New = {s2}
  Goods <- Counted
  Starts = {1}
  N = 1
  P = 1
  Quorums = {q1}
  None = None
"""


class WhoActs(TempDirCase):
    def actors(self, next_: str, cfg: str = CFG) -> Actors:
        return Actors(Spec(write(self.tmp / "Shop.tla", SPEC % f"Next == {next_}")), cfg)

    def alone(self, next_: str, cfg: str = CFG) -> list[str]:
        return list(self.actors(next_, cfg).alone())

    @staticmethod
    def with_old(other: str) -> str:
        return f"(\\E o \\in Old : Look(o)) \\/ \\E s \\in {other} : Sell(s)"

    def test_only_sets_that_steps_are_taken_for(self) -> None:
        # Starts says how the system begins and Quorums stands in a guard: neither is an actor.
        self.assertEqual(self.alone("\\E c \\in Clerks : Sell(c) \\/ Look(c)"), [])
        self.assertEqual(self.alone("\\E c \\in Old : Sell(c) \\/ Look(c)"), ["Old"])

    def test_a_role_in_a_bigger_set_that_also_acts(self) -> None:
        for whole in ("Everyone", "(Old \\union New)", "{s1, s2}", "((New \\cap New) \\cup Old)"):
            with self.subTest(whole):
                self.assertEqual(self.alone(self.with_old(whole)), [])
        for other in ("New", "Clerks", "Everyone \\ New", "{s \\in Everyone : s = s}"):
            with self.subTest(other):
                self.assertIn("Old", self.alone(self.with_old(other)))

    def test_actors_that_are_counted(self) -> None:
        for text, want in (("Numbered", ["N"]), ("1..N", ["N"]), ("Goods", ["Goods"]), ("Counted", ["P"]),
                           ("0..P", [])):
            with self.subTest(text):
                self.assertEqual(self.alone(f"\\E c \\in {text} : Sell(c)"), want)
        self.assertEqual(self.alone("\\E c \\in Numbered : Sell(c)", CFG.replace("N = 1", "N = 2")), [])

    def test_what_it_cannot_read_excuses_nothing(self) -> None:
        for text in ("Loop", "SUBSET Old", "{{s1}, {s2}}", "1..x"):
            with self.subTest(text):
                self.assertEqual(self.alone(self.with_old(text)), ["Old"])

    def test_every_way_to_write_the_choice(self) -> None:
        for next_ in ("\\E c, d \\in Clerks, o \\in Old : Sell(o)",
                      "\\E c \\in Clerks :\n  \\/ \\E o \\in Old : Sell(o)\n  \\/ Shut",
                      "\\/ Shut\n        \\/ \\E o \\in Old : x' = o /\\ open' = open"):
            with self.subTest(next_):
                self.assertEqual(self.alone(next_), ["Old"])

    def test_steps_for_members_of_a_variable(self) -> None:
        a = self.actors("Shut \\/ \\E o \\in open : Sell(o)")
        self.assertEqual((a.variables(), a.alone()), ({"open": ["Next", "Shut"]}, {}))


if __name__ == "__main__":
    unittest.main()
