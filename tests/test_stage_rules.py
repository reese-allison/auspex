"""stage.py: what makes a result stale, whose word counts as an approval, and a design built in steps.

Nothing here runs a suite: the check stage's result is written by hand where a later stage needs it.
"""
from __future__ import annotations

import json
import shutil
import sys
import unittest
from pathlib import Path

import support
from support import Json, link, needs_community, write

from concern import Concern
from test_stage import StageCase

ANN = ("--by", "ann", "--source", "PR 12, review of Dec 23")
PAGE = """---
id: {id}
level: {level}
status: agreed
owner: ann
---
# {id}

{text}
"""


class RuledCase(StageCase):
    def read(self, name: str) -> Json:
        doc: Json = json.loads((self.dir / name).read_text(encoding="utf-8"))
        return doc

    def page(self, name: str, text: str = "something.", level: str = "must") -> Path:
        return write(self.dir / "req" / f"{name}.md", PAGE.format(id=name, level=level, text=text))

    def purpose(self, *extra: str) -> None:
        """A purpose stage that passed, with everything approved by a person."""
        self.finish("purpose", 3, *extra)
        self.approve(*ANN)
        self.finish("purpose", 0, *extra)

    def stale(self) -> list[str]:
        """What the purpose stage's result no longer fits."""
        found: list[str] = self.status()["stages"][0]["stale"]
        return found

    def advice(self) -> str:
        """What `status` prints about it."""
        return self.stage("status", self.dir, want=0).stdout


# --------------------------------------------------------------------------- which pages a spec rests on
class Belongs(RuledCase):
    def test_a_page_of_another_spec_in_a_shared_folder(self) -> None:
        self.edit("SPEC.md", "Requirements: `req`", "Requirements: `req`: REQ-1, REQ-2")
        self.purpose()
        self.page("REQ-99")
        write(self.dir / "req" / "README.md", "How we number pages.\n")
        self.assertEqual(self.stale(), [])
        self.finish("purpose", 0)

    def test_a_page_that_names_another_spec(self) -> None:
        self.purpose()
        self.page("REQ-99")
        self.edit("req/REQ-99.md", "owner: ann", "concern: billing")
        self.assertEqual(self.stale(), [])

    def test_a_new_page_that_names_this_spec(self) -> None:
        self.edit("SPEC.md", "Requirements: `req`", "Requirements: `req`: REQ-1, REQ-2")
        self.purpose()
        self.page("REQ-7")
        self.edit("req/REQ-7.md", "owner: ann", "concern:\n  - billing\n  - Tiny")
        self.assertEqual(self.stale(), ["req/REQ-7.md"])
        self.assertIn("req/REQ-7.md is new, and its front matter names this spec", self.advice())
        self.assertIn("REQ-7 is a must", self.finish("purpose", 1)["why"][0])

    def test_a_new_page_in_a_folder_of_its_own(self) -> None:
        self.purpose()
        self.page("REQ-7")
        self.assertEqual(self.stale(), ["req/REQ-7.md"])
        said = self.advice()
        self.assertIn("SPEC.md takes in every page of req", said)
        self.assertIn("concern: <name>", said)  # what to do when it is another spec's page
        change = self.status()["changes"][0]
        self.assertEqual((change["input"], change["change"], change["stages"]),
                         ("req/REQ-7.md", "new", ["purpose"]))
        self.assertIn("finish purpose", change["advice"])

    def test_a_cited_page_outside_the_list_counts(self) -> None:
        self.edit("SPEC.md", "Requirements: `req`", "Requirements: `req`: REQ-1")
        self.purpose()
        self.edit("req/REQ-2.md", "keeps reaching", "once reaches")
        self.assertEqual(self.stale(), ["req/REQ-2.md"])
        said = self.advice()
        self.assertIn("req/REQ-2.md says something else", said)
        self.assertIn("ReachesTop", said)

    def test_a_page_that_goes_away(self) -> None:
        self.page("REQ-3", level="may")
        self.purpose()
        (self.dir / "req" / "REQ-3.md").unlink()
        self.assertEqual(self.stale(), ["req/REQ-3.md"])
        self.assertIn("req/REQ-3.md is gone, or no longer belongs to this spec", self.advice())

    def test_a_named_page_that_is_not_there(self) -> None:
        self.edit("SPEC.md", "Requirements: `req`", "Requirements: `req`: REQ-1, REQ-2, REQ-8")
        self.assertIn("names REQ-8, which has no page in req", self.finish("purpose", 1)["why"][0])

    def test_two_pages_with_one_id(self) -> None:
        write(self.dir / "req" / "old" / "req-1.md", "# REQ-1\nx may pass N.\n")
        self.assertIn("REQ-1 has 2 pages", " ".join(self.finish("purpose", 1)["why"]))

    def test_a_level_nobody_knows(self) -> None:
        self.page("REQ-1", level="critical  # not one of ours")
        self.assertIn("REQ-1 has the level 'critical'", " ".join(self.finish("purpose", 1)["why"]))

    def test_a_retired_page_demands_nothing(self) -> None:
        self.page("REQ-3")
        self.edit("req/REQ-3.md", "status: agreed", "status: retired")
        self.purpose()
        self.edit("SPEC.md", "| x never passes N | REQ-1 |", "| x never passes N | REQ-3 |")
        self.assertIn("Bounded cites REQ-3, which is retired", " ".join(self.finish("purpose", 1)["why"]))


class Bookkeeping(RuledCase):
    def setUp(self) -> None:
        super().setUp()
        self.page("REQ-1", "x never passes N.")

    def test_marking_a_page_as_built_changes_nothing(self) -> None:
        self.purpose()
        self.edit("req/REQ-1.md", "status: agreed\nowner: ann", "status: built\nbuilt-by: PR 40")
        self.assertEqual(self.stale(), [])
        self.edit("req/REQ-2.md", "# REQ-2", "---\nstatus: built\n---\n# REQ-2")  # it had no front matter
        self.assertEqual(self.stale(), [])

    def test_what_the_page_asks_for_counts(self) -> None:
        self.purpose()
        for old, new in (("level: must", "level: may"), ("never passes", "rarely passes"),
                         ("# REQ-1", "# REQ-1: only a hint"), ("status: agreed", "status: retired")):
            with self.subTest(new):
                self.edit("req/REQ-1.md", old, new)
                self.assertEqual(self.stale(), ["req/REQ-1.md"])
                self.edit("req/REQ-1.md", new, old)
                self.assertEqual(self.stale(), [])

    def test_a_weaker_level_is_shown_for_approval(self) -> None:
        self.purpose()
        self.edit("req/REQ-1.md", "level: must", "level: may")
        x = self.finish("purpose", 3)["needs_approval"][0]
        self.assertEqual((x["was"], x["now"]),
                         ({"REQ-1": "must: x never passes N."}, {"REQ-1": "may: x never passes N."}))


# --------------------------------------------------------------------------- whose word counts
class WhoDecides(RuledCase):
    def ask(self, *extra: str) -> None:
        self.stage("ask", self.dir, "--question", "May x pass N?", "--choice", "never",
                   "--choice", "for a moment", *extra, want=0)

    def test_an_answer_written_into_questions_json(self) -> None:
        self.purpose()
        self.ask()
        self.finish("purpose", 3)
        doc = self.read("questions.json")
        doc["questions"][0].update(status="answered", answer="b", by="ann", assumed=False)
        write(self.dir / "questions.json", json.dumps(doc))
        r = self.finish("purpose", 3)
        self.assertEqual(r["blocking_questions"], ["Q1"])
        self.assertIn("Q1 is marked as answered", " ".join(r["notes"]))

    def test_a_question_that_vanishes_or_stops_blocking(self) -> None:
        self.purpose()
        self.ask()
        self.finish("purpose", 3)
        doc = self.read("questions.json")
        doc["questions"][0]["blocking"] = False
        for text in (json.dumps(doc), json.dumps({"format": 1, "questions": []})):
            write(self.dir / "questions.json", text)
            for _ in range(2):  # finishing again doesn't make it forget
                self.assertIn("Q1 was waiting for an answer", self.finish("purpose", 1)["why"][0])

    def test_an_answer_to_another_question(self) -> None:
        self.purpose()
        self.ask()
        self.stage("answer", self.dir, "Q1", "b", *ANN, want=0)
        self.finish("purpose", 0)
        self.edit("questions.json", "May x pass N?", "May x pass N, or go below zero?")
        self.assertEqual(self.finish("purpose", 3)["blocking_questions"], ["Q1"])

    def test_answers_are_kept_with_the_approvals(self) -> None:
        safe = self.tmp / "safe" / "approved.json"
        self.finish("purpose", 3)
        self.approve(*ANN, "--approved", safe)
        self.ask()
        self.stage("answer", self.dir, "Q1", "a", *ANN, "--approved", safe, want=0)
        r = self.finish("purpose", 0, "--approved", safe, "--strict")
        self.assertEqual([(x["by"], x["source"], x["items"]) for x in r["decisions"]][-1],
                         ("ann", ANN[-1], ["Q1"]))
        self.assertEqual(json.loads(safe.read_text(encoding="utf-8"))["answers"]["Q1"]["choice"], "a")
        self.assertEqual(self.read("questions.json")["questions"][0]["answer"], "a")  # for people to read
        self.assertFalse((self.dir / "approved.json").exists())

    def test_a_decision_needs_a_name_and_a_source(self) -> None:
        self.finish("purpose", 3)
        self.assertIn("--source", self.approve("--by", "ann", want=2).stderr)
        self.approve("--by", "", "--source", "x", want=2)
        self.ask()
        self.stage("answer", self.dir, "Q1", "a", "--by", "ann", want=2)

    def test_assumed_is_shown_and_never_enough_under_strict(self) -> None:
        self.finish("purpose", 3)
        self.approve("--assumed")
        self.ask()
        self.finish("purpose", 3)
        self.assertIn("0 to approve, 1 to answer, but nobody approved 5 things", self.advice())
        self.stage("answer", self.dir, "Q1", "a", "--assumed", want=0)
        r = self.stage("finish", self.dir, "purpose", want=0)
        self.assertIn("purpose: passed, but nobody approved 6 things it rests on", r.stdout)
        self.assertIn("nobody approved 6 things", self.advice())
        self.assertIn("nobody approved 6 things", (self.dir / "log.md").read_text(encoding="utf-8"))
        self.assertIn("Q1", self.status()["stages"][0]["assumed"])
        r2 = self.finish("purpose", 3, "--strict")
        self.assertEqual((len(r2["needs_approval"]), r2["blocking_questions"]), (5, ["Q1"]))
        self.assertIn("doesn't count", self.approve("--assumed", want=2).stderr)
        self.approve(*ANN)
        self.stage("answer", self.dir, "Q1", "a", *ANN, want=0)
        r2 = self.finish("purpose", 0, "--strict")
        self.assertEqual((r2["assumed"], r2["strict"]), ([], True))

    def test_a_value_written_into_approved_json(self) -> None:
        self.finish("purpose", 3)
        self.approve(*ANN)
        doc = self.read("approved.json")
        doc["approvals"].insert(0, {"items": ["property:Gone"]})  # a leftover that no longer matters
        write(self.dir / "approved.json", json.dumps(doc))
        self.assertEqual([len(x["items"]) for x in self.finish("purpose", 0, "--strict")["decisions"]], [5])
        doc["approvals"] = []
        write(self.dir / "approved.json", json.dumps(doc))
        self.assertIn("property:Bounded", self.finish("purpose", 0)["assumed"])
        self.finish("purpose", 3, "--strict")


    def test_verify_takes_nobodys_assumption(self) -> None:
        self.finish("purpose", 3)
        self.approve("--assumed")
        self.finish("purpose", 0)
        self.stage("verify", self.dir, "--approved", self.dir / "approved.json", "--to", "purpose", want=3)

    def test_verify_still_misses_a_question_that_vanished(self) -> None:
        self.purpose()
        self.ask()
        self.finish("purpose", 3)
        (self.dir / "questions.json").unlink()
        r = self.stage("verify", self.dir, "--approved", self.dir / "approved.json", want=1)
        self.assertIn("Q1 was waiting for an answer", r.stdout)


# --------------------------------------------------------------------------- links in a cloned repo
class Links(RuledCase):
    """Git checks links out, so a repo can aim a file the stages write at any file of the user's."""

    def test_a_result_file_that_is_a_link(self) -> None:
        target = write(self.tmp / "home" / "profile", "")
        self.finish("purpose", 3)
        clean = shutil.copytree(self.dir, self.tmp / "clean")
        for name in ("log.md", "stage.json", "questions.json", "approved.json"):
            with self.subTest(name):
                shutil.rmtree(self.dir)
                shutil.copytree(clean, self.dir)
                (self.dir / name).unlink(missing_ok=True)
                before = (clean / name).read_bytes() if (clean / name).is_file() else b'{"format": 1}'
                target.write_bytes(before)
                link(self.dir / name, target)
                args = ("ask", self.dir, "--question", "x?", "--choice", "a", "--choice", "b")
                r = (self.stage("approve", self.dir, "--assumed", want=2) if name == "approved.json"
                     else self.stage(*args, want=2) if name == "questions.json"
                     else self.stage("finish", self.dir, "purpose", want=2))
                self.assertIn("is a link", r.stderr)
                self.assertEqual(target.read_bytes(), before)

    def test_evidence_that_is_a_link(self) -> None:
        docs = write(self.tmp / "docs" / "suite.json", "{}").parent
        write(docs / "01-tax.log", "mine")
        link(self.dir / "evidence", docs)
        r = self.stage("verify", self.dir, "--approved", self.dir / "approved.json", want=2)
        self.assertIn("is a link", r.stderr)
        self.assertEqual(sorted(p.name for p in docs.iterdir()), ["01-tax.log", "suite.json"])


# --------------------------------------------------------------------------- finishing a later stage
class EarlierAgain(RuledCase):
    """`finish check` on a purpose that no longer holds finishes that one first, and stops with it."""

    def last(self) -> tuple[str, str]:
        doc = self.read("stage.json")
        return doc["last"], doc["stages"][doc["last"]]["state"]

    def test_a_new_wording_still_waits_for_a_person(self) -> None:
        self.purpose()
        self.edit("SPEC.md", "- A1: nothing else writes x.", "- A1: x is written by this alone.")
        self.stage("finish", self.dir, "draft", want=3)
        self.assertEqual(self.last(), ("purpose", "waiting"))
        self.stage("finish", self.dir, "draft", want=3)  # and goes on waiting
        doc = self.read("approved.json")
        self.assertEqual(doc["assumptions"], "- A1: nothing else writes x.")

    def test_a_purpose_that_fails(self) -> None:
        self.purpose()
        self.page("REQ-7")
        for _ in range(2):
            r = self.stage("finish", self.dir, "draft", want=1)
            self.assertIn("purpose: failed, 1 reason\n  - REQ-7 is a must", r.stdout)
            self.assertEqual(self.last(), ("purpose", "failed"))

    def test_strict_goes_for_the_earlier_stage_too(self) -> None:
        self.finish("purpose", 3)
        self.approve("--assumed")
        self.edit("SPEC.md", "Status: draft", "Status: draft 2")
        r = self.stage("finish", self.dir, "draft", "--strict", want=3)
        self.assertIn("purpose: waiting for a person: 5 to approve", r.stdout)
        self.assertTrue(self.read("stage.json")["stages"]["purpose"]["strict"])


# --------------------------------------------------------------------------- a design built in steps
SHOP = r"""---- MODULE Shop ----
EXTENDS Naturals
CONSTANT N
VARIABLES stock, sent
vars == <<stock, sent>>

Init == stock = N /\ sent = 0

\* src: code/shop.py#Shelf.sell
Sell == stock > 0 /\ stock' = stock - 1 /\ UNCHANGED sent

Send == sent < N - stock /\ sent' = sent + 1 /\ UNCHANGED stock

Next == Sell \/ Send
Spec == Init /\ [][Next]_vars

\* @cite REQ-1
StockOnlyFalls == [][stock' <= stock]_vars

\* @cite REQ-2
NothingSentUnsold == sent <= N - stock
====
"""
SHOP_MAP = """# Correspondence: shop

| Model element | Code | Kind | Abstraction | Notes |
|---|---|---|---|---|
| `Sell` | `code/shop.py#Shelf.sell` | action | | |
| `Send` | `code/post.py#Post.send` | action | | |
| `stock`, `sent` | `Shelf.stock`, `Post.sent` | variable | | |
"""
SHELF = '''import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from auspex_trace import step


class Shelf:
    def __init__(self):
        self.stock = 2

    def sell(self):
        self.stock -= FALL
        step("Sell", {}, stock=self.stock)


if __name__ == "__main__":
    s = Shelf()
    s.sell(), s.sell()
'''
POST = '''

class Post:
    def __init__(self):
        self.sent = 0

    def send(self):
        self.sent += 1
        step("Send", {}, sent=self.sent)
'''


@needs_community
class BuiltInSteps(RuledCase):
    def setUp(self) -> None:
        super().setUp()
        for name in ("Tiny.tla", "MC.cfg"):
            (self.dir / name).unlink()
        write(self.dir / "Shop.tla", SHOP)
        write(self.dir / "MC.cfg", "SPECIFICATION Spec\nCONSTANT N = 2\nINVARIANT NothingSentUnsold\n"
              "PROPERTY StockOnlyFalls\n")
        names = {"Bounded": "StockOnlyFalls", "ReachesTop": "NothingSentUnsold"}
        for old, new in names.items():
            self.edit("SPEC.md", old, new)
        write(self.dir / "checks.json", json.dumps({
            "spec": "Shop.tla", "purpose": {"statement": "x", "properties": list(names.values())},
            "cites": {"requirements": "req"},
            "checks": [{"name": "main", "kind": "main", "cfg": "MC.cfg", "expect": "pass"}]}))
        write(self.dir / "trace.json", json.dumps({"spec": "Shop.tla", "constants": {"N": "2"}}))
        write(self.dir / "CORRESPONDENCE.md", SHOP_MAP)
        self.purpose()
        doc, inputs = self.read("stage.json"), Concern(self.dir).inputs("check")
        for stage in ("draft", "check"):
            doc["stages"][stage] = {**doc["stages"]["purpose"], "stage": stage, "inputs": inputs}
        write(self.dir / "stage.json", json.dumps(doc))
        self.finish("handoff", 3)
        self.approve(*ANN)
        self.finish("handoff", 0)
        helper = support.ROOT / "skills" / "tlaplus-model" / "assets" / "trace" / "python" / "auspex_trace.py"
        write(self.tmp / "code" / "auspex_trace.py", helper.read_text(encoding="utf-8"))
        self.go = ("--root", str(self.tmp), "--run", sys.executable, str(self.tmp / "code" / "shop.py"))

    def code(self, *, fall: int = 1) -> None:
        write(self.tmp / "code" / "shop.py", SHELF.replace("FALL", str(fall)))

    def test_what_was_assumed_at_an_earlier_stage(self) -> None:
        doc = self.read("approved.json")
        doc["approvals"][-1]["assumed"] = True
        write(self.dir / "approved.json", json.dumps(doc))
        self.assertEqual(self.finish("purpose", 0, "--strict")["assumed"], [])  # it rests on none of that
        self.code()
        r = self.finish("conform", 4, *self.go)
        self.assertIn("definition:StockOnlyFalls", r["assumed"])
        self.assertIn("behavior:Spec", r["assumed"])
        r = self.finish("conform", 3, "--strict", *self.go)
        self.assertEqual({x["id"].split(":")[0] for x in r["needs_approval"]},
                         {"definition", "behavior", "fairness", "bounds", "spec", "not_traced"})

    def test_nothing_built_yet(self) -> None:
        r = self.finish("conform", 4, "--root", str(self.tmp))
        self.assertEqual(r["state"], "partial")
        self.assertEqual(r["not_built"]["properties"], ["StockOnlyFalls", "NothingSentUnsold"])
        self.assertIn("no trace was replayed", " ".join(r["notes"]))

    def test_the_first_of_two_steps(self) -> None:
        self.code()
        r = self.finish("conform", 4, *self.go)
        self.assertEqual(r["state"], "partial")
        self.assertEqual(r["not_built"], {"code": ["code/post.py#Post.send"], "actions": ["Send"],
                                          "properties": ["NothingSentUnsold"]})
        said = self.advice()
        self.assertIn("not built yet: NothingSentUnsold", said)
        self.assertIn("next: conform", said)

        self.code(fall=2)  # the part that is there does something the spec refuses
        self.assertIn("refuses step 1 (Sell)", " ".join(self.finish("conform", 1, *self.go)["why"]))

    def test_the_second_step_and_then_a_function_that_goes_away(self) -> None:
        self.code()
        self.finish("conform", 4, *self.go)
        shop = (self.tmp / "code" / "shop.py").read_text(encoding="utf-8")
        write(self.tmp / "code" / "post.py", "from auspex_trace import step\n" + POST)
        why = self.finish("conform", 1, *self.go)["why"]  # it is there, and no test calls it
        self.assertEqual(why, ["no trace shows Send"])
        write(self.tmp / "code" / "shop.py", shop.replace("s.sell(), s.sell()", (
            "s.sell(), s.sell()\n    from post import Post\n    Post().send()")))
        r = self.finish("conform", 0, *self.go)
        self.assertEqual(r["not_built"], {"code": [], "actions": [], "properties": []})
        self.assertIsNone(self.status()["next"])

        (self.tmp / "code" / "post.py").unlink()
        why = " ".join(self.finish("conform", 1, *self.go)["why"])
        self.assertIn("code/post.py#Post.send", why)
        self.assertIn("was there", why)

    def test_an_action_that_shows_up_from_somewhere_else(self) -> None:
        self.code()
        with (self.tmp / "code" / "shop.py").open("a", encoding="utf-8") as f:
            f.write('    step("Send", {}, sent=1)\n')
        self.assertIn("a trace shows Send, and the function that should log it isn't there",
                      " ".join(self.finish("conform", 1, *self.go)["why"]))

    def test_a_page_marked_as_built(self) -> None:
        self.code()
        write(self.dir / "req" / "REQ-1.md", "---\nstatus: built\n---\n# REQ-1\nx never passes N.\n")
        self.finish("conform", 4, *self.go)


if __name__ == "__main__":
    unittest.main()
