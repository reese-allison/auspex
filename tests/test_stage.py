"""stage.py: a stage result a program can read, stops that work unattended, and stale results."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from typing import ClassVar

import support
from support import Json, TempDirCase, needs_community, needs_tlc, run, write

from concern import Concern

STAGE = support.FV_SCRIPTS / "stage.py"
MUTATE = support.TLA_SCRIPTS / "mutate.py"
SCHEMA: Json = json.loads(
    (support.ROOT / "skills" / "formal-verify" / "assets" / "stage.schema.json").read_text(encoding="utf-8"))
ANN = ("--by", "ann", "--source", "PR 12, review of Dec 23")
SMALL = "a counter to 2 has only 3 states"
STATES = {"passed": 0, "failed": 1, "waiting": 3, "partial": 4}

PAGE = """# Spec: tiny

Status: draft
Requirements: `req`

## Purpose

x never passes N (`Bounded`) and keeps coming back to N (`ReachesTop`).

## Assumptions

- A1: nothing else writes x.

## Properties

| Property | Kind | Meaning | Cites |
|---|---|---|---|
| `Bounded` | invariant | x never passes N | REQ-1 |
| `ReachesTop` | liveness | x keeps reaching N | REQ-2 |

Requirements left out of the spec, with the reason:

- none

## Open questions

## Results
"""
CODE = '''import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from auspex_trace import step


class Counter:
    def __init__(self):
        self.x = 0

    def inc(self):
        self.x += 1
        step("Inc", {}, x=self.x)

    def reset(self):
        self.x = 0 if len(sys.argv) < 2 else 1
        step("Reset", {}, x=self.x)


if __name__ == "__main__":
    c = Counter()
    c.inc(), c.inc(), c.reset(), c.inc()
'''
MAP = """# Correspondence: tiny

## Map

| Model element | Code | Kind | Abstraction | Notes |
|---|---|---|---|---|
| `Inc` | `code/counter.py#Counter.inc` | action | | |
| `Reset` | `code/counter.py#Counter.reset` | action | | |
| `x` | `Counter.x` | variable | | |
"""


KINDS: dict[str, tuple[type, ...]] = {"object": (dict,), "array": (list,), "string": (str,),
                                      "boolean": (bool,), "integer": (int,), "number": (int, float)}


def conforms(doc: object, schema: Json, where: str = "stage.json") -> list[str]:
    """Just enough JSON Schema for stage.schema.json."""
    if "$ref" in schema:
        schema = SCHEMA["$defs"][schema["$ref"].rsplit("/", 1)[1]]
    if "type" in schema and not isinstance(doc, KINDS[schema["type"]]):
        return [f"{where}: not {schema['type']}"]
    out = []
    if doc != schema.get("const", doc) or doc not in schema.get("enum", [doc]):
        out.append(f"{where}: {doc!r}")
    if isinstance(doc, dict):
        out += [f"{where}: no {k}" for k in schema.get("required", []) if k not in doc]
        for k, v in doc.items():
            # The shipped schema allows keys it doesn't name, as the README promises. The scripts may not
            # write one it leaves out.
            sub = schema.get("properties", {}).get(k)
            sub = schema.get("additionalProperties", "properties" not in schema) if sub is None else sub
            out += conforms(v, sub, f"{where}.{k}") if isinstance(sub, dict) else (
                [] if sub else [f"{where}: unexpected {k}"])
    if isinstance(doc, list):
        for i, v in enumerate(doc):
            out += conforms(v, schema.get("items", {}), f"{where}[{i}]")
    return out


class StageCase(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.dir = self.tmp / "formal" / "tiny"
        m = support.tiny_manifest()
        m["waivers"] = {}
        support.make_tiny(self.dir, m)
        write(self.dir / "SPEC.md", PAGE)

    def stage(self, *args: str | Path, want: int) -> subprocess.CompletedProcess[str]:
        r = run(STAGE, *args, cwd=self.tmp)
        self.assertNoTraceback(r)
        self.assertExit(r, want)
        path = self.dir / "stage.json"
        if path.is_file():
            self.assertEqual(conforms(json.loads(path.read_text(encoding="utf-8")), SCHEMA), [])
        return r

    def finish(self, stage: str, want: int, *extra: str | Path) -> Json:
        self.stage("finish", self.dir, stage, *extra, want=want)
        doc = json.loads((self.dir / "stage.json").read_text(encoding="utf-8"))
        self.assertEqual(STATES[doc["stages"][doc["last"]]["state"]], want)
        result: Json = doc["stages"][stage]
        return result

    def approve(self, *extra: str | Path, want: int = 0) -> subprocess.CompletedProcess[str]:
        return self.stage("approve", self.dir, *(extra or ANN), want=want)

    def edit(self, name: str, old: str, new: str) -> None:
        p = self.dir / name
        s = p.read_text(encoding="utf-8")
        self.assertIn(old, s)
        write(p, s.replace(old, new))

    def status(self) -> Json:
        doc: Json = json.loads(self.stage("status", self.dir, "--json", want=0).stdout)
        return doc

    def ask_waiver(self) -> None:
        m = json.loads((self.dir / "checks.json").read_text(encoding="utf-8"))
        m["waivers"] = {"size:main": SMALL}
        write(self.dir / "checks.json", json.dumps(m, indent=2))


class Purpose(StageCase):
    def test_waits_then_passes(self) -> None:
        r = self.finish("purpose", 3)
        self.assertEqual(r["state"], "waiting")
        self.assertEqual([x["id"] for x in r["needs_approval"]],
                         ["property:Bounded", "property:ReachesTop", "purpose", "assumptions",
                          "requirements"])
        self.approve()
        self.assertEqual(self.finish("purpose", 0)["needs_approval"], [])
        self.assertEqual(self.status()["next"], "draft")
        self.assertIn("5 items approved by ann (PR 12", (self.dir / "log.md").read_text(encoding="utf-8"))

    def test_a_must_nobody_covers(self) -> None:
        write(self.dir / "req" / "REQ-3.md", "---\nlevel: must\n---\n# REQ-3\nx is logged.\n")
        write(self.dir / "req" / "REQ-4.md", "---\nlevel: may\n---\n# REQ-4\nx is pretty.\n")
        r = self.finish("purpose", 1)
        self.assertEqual(len(r["why"]), 1)
        self.assertIn("REQ-3 is a must", r["why"][0])
        self.edit("SPEC.md", "- none", "- REQ-3: logging is not part of the protocol.")
        r = self.finish("purpose", 3)
        self.assertIn("left_out:REQ-3", [x["id"] for x in r["needs_approval"]])
        self.edit("SPEC.md", "- REQ-3: logging is", "- REQ-3 in part: where it is logged: that is")
        what = {x["id"]: x["what"] for x in self.finish("purpose", 3)["needs_approval"]}
        self.assertEqual(what["left_out:REQ-3"], "REQ-3 (must) is left out in part; the rest is in the spec")

    def test_the_folder_of_the_pages_is_seen_from_the_spec(self) -> None:
        self.edit("SPEC.md", "Requirements: `req`", "Requirements: `formal/tiny/req`")
        self.assertIn("as seen from tiny/ (`../../req`", self.finish("purpose", 1)["why"][-1])

    def test_pages_of_another_concern(self) -> None:
        write(self.dir / "req" / "REQ-3.md", "# REQ-3\nsomething else.\n")
        self.edit("SPEC.md", "Requirements: `req`", "Requirements: `req`: REQ-1, REQ-2")
        self.assertIn("1 requirement pages aren't part of this spec: REQ-3. ",
                      self.finish("purpose", 3)["notes"][0])

    def test_unfinished_page(self) -> None:
        self.edit("SPEC.md", "- A1: nothing else writes x.", "- A1: <e.g. a client can pause>")
        self.edit("SPEC.md", "| x never passes N | REQ-1 |", "| x never passes N | REQ-9 |")
        why = " ".join(self.finish("purpose", 1)["why"])
        self.assertIn("template text <e.g. a client can pause>", why)
        self.assertIn("REQ-9, which has no page", why)

    def test_what_is_approved_is_what_was_shown(self) -> None:
        self.finish("purpose", 3)
        self.edit("SPEC.md", "x never passes N |", "x is a number |")
        r = self.approve(want=2)
        self.assertIn("changed since", r.stderr)
        self.assertFalse((self.dir / "approved.json").exists())

    def test_reworded_property_shows_both_versions(self) -> None:
        self.finish("purpose", 3)
        self.approve()
        self.edit("SPEC.md", "x never passes N |", "x is a number |")
        r = self.finish("purpose", 3)
        self.assertEqual([(x["id"], x["was"]["meaning"], x["now"]["meaning"]) for x in r["needs_approval"]],
                         [("property:Bounded", "x never passes N", "x is a number")])

    def test_reworded_requirement_waits_for_a_person(self) -> None:
        self.finish("purpose", 3)
        self.approve()
        self.edit("req/REQ-1.md", "x never passes N.", "x mostly stays under N.")
        r = self.finish("purpose", 3)
        self.assertEqual([(x["id"], x["was"], x["now"]) for x in r["needs_approval"]],
                         [("requirements", {"REQ-1": "must: x never passes N."},
                           {"REQ-1": "must: x mostly stays under N."})])
        self.approve()
        self.finish("purpose", 0)

    def test_stages_in_order(self) -> None:
        self.assertIn("the purpose stage hasn't passed", self.finish("draft", 1)["why"][0])

    def test_a_folder_that_is_not_there_yet(self) -> None:
        r = self.stage("status", "formal/new", want=0)
        self.assertIn("next: purpose", r.stdout)
        self.assertIn("assets/SPEC.md", r.stdout)
        doc = json.loads(self.stage("status", "formal/new", "--json", want=0).stdout)
        self.assertEqual((doc["next"], doc["stages"][0]["state"]), ("purpose", "not started"))
        self.assertIn("make it", self.stage("finish", "formal/new", "purpose", want=2).stderr)
        self.assertFalse((self.tmp / "formal" / "new").exists())

    def test_the_template_as_it_is_shipped(self) -> None:
        template = support.ROOT / "skills" / "formal-verify" / "assets" / "SPEC.md"
        write(self.dir / "SPEC.md", template.read_text(encoding="utf-8"))
        why = self.finish("purpose", 1)["why"]
        for title in ("Purpose", "Assumptions", "Properties"):
            self.assertTrue([w for w in why if "template text" in w and f"'## {title}'" in w], (title, why))

    def test_approved_file_kept_elsewhere(self) -> None:
        safe = self.tmp / "safe" / "approved.json"
        self.finish("purpose", 3)
        self.approve(*ANN, "--approved", safe)
        self.assertTrue(safe.is_file())
        self.finish("purpose", 0, "--approved", safe)
        self.finish("purpose", 3)


class Questions(StageCase):
    def test_ask_stop_and_answer(self) -> None:
        self.finish("purpose", 3)
        self.approve()
        log = write(self.tmp / "x.log", "Error: Invariant Bounded is violated.\n"
                    "State 1: <Initial predicate>\nx = 0\n\n"
                    "State 2: <Inc line 1, col 1 to line 2, col 2 of module Tiny>\nx = 3\n\n")
        self.stage("ask", self.dir, "--question", "May x pass N?",
                   "--choice", "never", "--choice", "for a moment",
                   "--recommend", "a", "--story", "Ann counts to three.", "--log", log, want=0)
        r = self.finish("purpose", 3)
        self.assertEqual((r["blocking_questions"], r["needs_approval"]), (["Q1"], []))
        q = json.loads((self.dir / "questions.json").read_text(encoding="utf-8"))["questions"][0]
        self.assertEqual([c["id"] for c in q["choices"]], ["a", "b"])
        self.assertIn("Inc", q["counterexample"])
        self.stage("answer", self.dir, "Q1", "z", *ANN, want=2)
        self.stage("answer", self.dir, "Q1", "a", *ANN, "--note", "money is\nat stake", want=0)
        self.finish("purpose", 0)
        self.assertIn(": never. Why: money is at stake\n", (self.dir / "log.md").read_text(encoding="utf-8"))

    def test_question_that_does_not_block(self) -> None:
        self.finish("purpose", 3)
        self.approve()
        self.stage("ask", self.dir, "--question", "Later?", "--choice", "y", "--choice", "n",
                   "--not-blocking", want=0)
        self.assertEqual(self.finish("purpose", 0)["open_questions"], ["Q1"])

    def test_going_on_without_a_person_is_recorded(self) -> None:
        self.finish("purpose", 3)
        self.approve("--assumed")
        self.assertIn("property:Bounded", self.finish("purpose", 0)["assumed"])


@needs_tlc
class CheckAndAfter(StageCase):
    def ready(self) -> None:
        self.finish("purpose", 3)
        self.approve()
        self.finish("purpose", 0)
        self.finish("draft", 0)

    def test_draft_finds_a_property_the_spec_lacks(self) -> None:
        self.edit("Tiny.tla", "ReachesTop ==", "Reaches ==")
        self.finish("purpose", 3)
        self.approve()
        self.finish("purpose", 0)
        self.assertIn("Tiny.tla doesn't define it", " ".join(self.finish("draft", 1)["why"]))

    def test_draft_finds_a_cite_that_names_another_requirement(self) -> None:
        self.ready()
        self.edit("Tiny.tla", "\\* @cite REQ-2", "\\* @cite REQ-1")
        self.assertEqual(self.finish("draft", 1)["why"],
                         ["ReachesTop is for REQ-2 in SPEC.md, and its @cite in Tiny.tla says REQ-1"])
        self.edit("Tiny.tla", "\\* @cite REQ-1\nReachesTop", "ReachesTop")
        self.assertIn("says nothing", self.finish("draft", 1)["why"][0])
        self.edit("checks.json", '"map": {}', '"map": {"ReachesTop": ["REQ-2"]}')
        self.finish("draft", 0)

    def test_a_broken_design_gives_one_reason_not_all_that_follow(self) -> None:
        self.ready()
        self.edit("Tiny.tla", "/\\ x < N", "/\\ x < N + 1")
        r = self.finish("check", 1)
        self.assertTrue(all("expected" in w for w in r["why"]), r["why"])
        self.assertIn("a check that has to pass failed", " ".join(r["notes"]))

    def test_failure_is_not_a_question(self) -> None:
        self.ready()
        why = self.finish("check", 1)["why"]
        self.assertEqual(len(why), 1, why)
        self.assertIn("[size:main]", why[0])

    @needs_community
    def test_whole_run(self) -> None:
        self.ready()
        self.ask_waiver()
        r = self.finish("check", 3)
        self.assertEqual([x["id"] for x in r["needs_approval"]], ["waiver:size:main"])
        self.assertEqual([c["command"][0] for c in r["commands"]], ["tlc_check.py", "mutate.py"])
        self.approve("--assumed")  # a waiver is not something to assume
        self.finish("check", 3)
        self.approve()
        r = self.finish("check", 0)
        self.assertIn("evidence/suite.json", r["evidence"])
        self.assertIn("evidence/mutate.json", r["evidence"])
        for f in ("stage.json", "evidence/suite.json", "evidence/mutate.json"):  # a repo keeps these
            self.assertNotIn(str(self.tmp), (self.dir / f).read_text(encoding="utf-8"), f)
        self.assertEqual(self.status()["next"], "handoff")

        write(self.dir / "trace.json", json.dumps({"spec": "Tiny.tla", "constants": {"N": "2"}}))
        self.assertIn("isn't complete", " ".join(self.finish("handoff", 1)["why"]))
        write(self.dir / "CORRESPONDENCE.md", MAP)
        r = self.finish("handoff", 3)
        self.assertEqual({x["id"].split(":")[0] for x in r["needs_approval"]},
                         {"definition", "behavior", "fairness", "bounds", "spec", "not_traced"})
        self.assertEqual(next(x["now"] for x in r["needs_approval"] if x["id"] == "fairness"),
                         ["WF_vars(Next)"])
        self.approve()
        self.finish("handoff", 0)

        r = self.finish("conform", 4, "--root", self.tmp)
        self.assertEqual(r["not_built"]["actions"], ["Inc", "Reset"])
        helper = support.ROOT / "skills" / "tlaplus-model" / "assets" / "trace" / "python" / "auspex_trace.py"
        write(self.tmp / "code" / "auspex_trace.py", helper.read_text(encoding="utf-8"))
        code = write(self.tmp / "code" / "counter.py", CODE)
        go = ("--root", self.tmp, "--run", sys.executable, code)
        self.assertIn("refuses step 3 (Reset)", " ".join(self.finish("conform", 1, *go, "wrong")["why"]))
        # Pointing the spec at the code doesn't undo the check; changing what is checked does.
        self.edit("Tiny.tla", "\\* src: code/tiny.py:1-2\n", "\\* src: code/counter.py#Counter.inc\n")
        r = self.finish("conform", 0, *go)
        self.assertIn("evidence/traces/run.ndjson", r["evidence"])
        self.assertIsNone(self.status()["next"])

        self.edit("evidence/suite.json", '"ok": true', '"ok": true ')
        s = self.status()
        self.assertEqual((s["next"], s["stages"][2]["stale"]), (None, ["evidence/suite.json"]))
        self.edit("Tiny.tla", "Bounded == x <= N", "Bounded == x <= N + 1")
        self.edit("checks.json", "/\\\\ x <= N", "/\\\\ x <= N + 1")
        self.assertEqual(self.status()["next"], "check")
        r = self.finish("check", 3)
        x = r["needs_approval"][0]
        self.assertEqual((x["id"], x["was"], x["now"]),
                         ("definition:Bounded", "Bounded == x <= N", "Bounded == x <= N + 1"))
        # Smaller sizes after the approval are asked about too, and can be approved.
        self.edit("Tiny.tla", "Bounded == x <= N + 1", "Bounded == x <= N")
        self.edit("checks.json", "/\\\\ x <= N + 1", "/\\\\ x <= N")
        for name in ("MC.cfg", "checks.json"):
            self.edit(name, "N = 2", "N = 3")
        r = self.finish("check", 3)
        self.assertEqual([(x["id"], x["was"], x["now"]) for x in r["needs_approval"]],
                         [("bounds", [["N=2"]], [["N=3"]])])
        self.approve()
        self.finish("check", 0)


@needs_tlc
class OldResults(StageCase):
    """What an earlier run left behind can't stand in for one that didn't come to an end."""

    checked: ClassVar[Path]  # a concern whose check stage passed, made once: it takes a while

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        first = cls("run_to_check")
        first.setUp()
        cls.addClassCleanup(first.doCleanups)
        first.run_to_check()

    def run_to_check(self) -> None:
        self.ask_waiver()
        for stage, first in (("purpose", 3), ("draft", 0), ("check", 3)):
            self.finish(stage, first)
            if first:
                self.approve()
                self.finish(stage, 0)
        type(self).checked = self.dir

    def setUp(self) -> None:
        super().setUp()
        if hasattr(self, "checked"):
            shutil.rmtree(self.dir)
            shutil.copytree(self.checked, self.dir)

    def scripts(self) -> list[str]:
        """What the last `finish check` ran."""
        doc = json.loads((self.dir / "stage.json").read_text(encoding="utf-8"))
        return [c["command"][0] for c in doc["stages"]["check"]["commands"]]

    def test_nothing_runs_twice_while_a_person_decides(self) -> None:
        self.edit("checks.json", SMALL, "it is small")
        self.finish("check", 3)
        self.approve()
        said = self.stage("finish", self.dir, "check", want=0).stderr
        self.assertEqual(said.count("the last run has its verdict"), 4)
        self.assertFalse((self.dir / ".tlc-runs" / "kept-suite.json").exists())

    def test_planting_the_same_bugs_twice(self) -> None:
        before = (self.dir / "evidence" / "mutate.json").read_bytes()
        self.edit("SPEC.md", "- A1: nothing else writes x.", "- A1: nothing else ever writes x.")
        self.edit("Tiny.tla", "W_Top ==", "\\* A comment about a witness.\nW_Top ==")
        r = self.stage("finish", self.dir, "check", want=3)  # the wording is asked about first
        self.assertIn("approve assumptions", r.stdout)
        self.approve()
        r = self.stage("finish", self.dir, "check", want=0)
        self.assertEqual([x.split(":")[0] for x in r.stdout.splitlines() if x[0] != " "],
                         ["purpose", "draft", "check"])
        self.assertIn("planted bugs not run again", r.stdout)
        self.assertIn("NO REASON for", r.stdout)  # what a person has to know is said again
        self.assertEqual(self.scripts(), ["tlc_check.py"])
        self.assertEqual((self.dir / "evidence" / "mutate.json").read_bytes(), before)
        for old, new in (("INVARIANT Bounded", "INVARIANT Bounded\nCHECK_DEADLOCK TRUE"), ("\n", "\n")):
            self.edit("MC.cfg", old, new) if old != new else self.edit(
                "evidence/mutate.json", '"made_from"', ' "made_from"')
            r = self.stage("finish", self.dir, "check", want=0)
            self.assertIn("... check 1 of 4: main\n", r.stderr)  # the stage was over, so the suite runs anew
            self.assertEqual(self.scripts(), ["tlc_check.py", "mutate.py"])
        self.finish("check", 0, "--again")
        self.assertEqual(self.scripts(), ["tlc_check.py", "mutate.py"])

    def test_what_was_run_by_hand_is_taken_over(self) -> None:
        self.edit("MC.cfg", "INVARIANT Bounded", "INVARIANT Bounded\nCHECK_DEADLOCK TRUE")
        by_hand = run(MUTATE, "run", self.dir / "Tiny.tla", "--cfg", "MC.cfg", cwd=self.tmp)
        self.assertRegex(by_hand.stdout, r"\.\.\. \d+ mutants to run, one at a time\. .*so about 1 min")
        self.edit("SPEC.md", "## Results", "## Survivors\n\n- `Reset`: nothing asks when x goes back.\n")
        r = self.stage("finish", self.dir, "check", want=0)
        self.assertIn("verdicts are there from an earlier run of the same spec", r.stderr)
        self.assertNotIn("... mutant 1 of", r.stderr)
        self.assertRegex(r.stdout, r"nothing caught, `Reset`: \d \(m.*\)\. SPEC\.md says: nothing asks when")
        self.assertNotIn(str(self.tmp), (self.dir / "evidence" / "mutate.json").read_text(encoding="utf-8"))
        r = self.stage("finish", self.dir, "check", "--again", want=0)
        self.assertIn("... mutant 1 of", r.stderr)
        self.edit("SPEC.md", "- `Reset`: nothing asks", "- nothing asks")
        self.assertIn("NO REASON for", self.stage("finish", self.dir, "handoff", want=1).stdout)

    def test_bugs_in_a_model_without_liveness(self) -> None:
        m = json.loads((self.dir / "checks.json").read_text(encoding="utf-8"))
        write(self.dir / "Safe.cfg", support.TINY_CFG.replace("PROPERTY ReachesTop\n", ""))
        m["checks"].insert(0, {"name": "safe", "kind": "main", "cfg": "Safe.cfg", "expect": "pass"})
        m["waivers"]["size:safe"] = SMALL
        write(self.dir / "checks.json", json.dumps(m, indent=2))
        told = "planted in 'safe', which checks no liveness property"
        self.finish("check", 3)
        self.approve()
        r = self.stage("finish", self.dir, "check", want=0)
        self.assertIn(told, r.stdout)
        self.assertIn("only hand-written mutants can break ReachesTop", r.stdout)
        m["plant_bugs_in"] = "main"
        write(self.dir / "checks.json", json.dumps(m, indent=2))
        self.assertNotIn(told, self.stage("finish", self.dir, "check", want=0).stdout)

    def test_verify_believes_no_stored_result(self) -> None:
        safe = self.tmp / "safe" / "approved.json"
        write(safe, (self.dir / "approved.json").read_text(encoding="utf-8"))
        self.assertIn("needs --approved", self.stage("verify", self.dir, want=2).stderr)
        self.stage("verify", self.dir, "--approved", safe, "--to", "check", want=0)
        self.assertEqual(self.scripts(), ["tlc_check.py", "mutate.py"])

        # A broken spec, a map and a trace.json, and a check result made to fit them.
        self.edit("Tiny.tla", "/\\ x < N", "/\\ x < N + 1")
        write(self.dir / "trace.json", json.dumps({"spec": "Tiny.tla", "constants": {"N": "2"}}))
        write(self.dir / "CORRESPONDENCE.md", MAP)
        doc = json.loads((self.dir / "stage.json").read_text(encoding="utf-8"))
        doc["stages"]["check"]["inputs"] = Concern(self.dir).inputs("check")
        write(self.dir / "stage.json", json.dumps(doc))
        self.finish("handoff", 3)  # it takes that for a check that passed
        r = self.stage("verify", self.dir, "--approved", safe, "--to", "handoff", want=1)
        self.assertIn("check: failed", r.stdout)
        doc = json.loads((self.dir / "stage.json").read_text(encoding="utf-8"))
        self.assertEqual(list(doc["stages"]), ["purpose", "draft", "check"])

    def test_a_suite_that_never_ran(self) -> None:
        jar = write(self.tmp / "tla2tools.jar", "not a jar")
        r = run(STAGE, "finish", self.dir, "check", env_vars=support.env(TLA2TOOLS_JAR=str(jar)))
        self.assertExit(r, 1)
        self.assertIn("tlc_check.py suite couldn't run (exit 2)", r.stdout)
        self.assertFalse((self.dir / "evidence" / "suite.json").exists())
        r = run(STAGE, "finish", self.dir, "check", env_vars=support.env(AUSPEX_TOOLS=str(self.tmp / "none")))
        self.assertExit(r, 2)
        for variable in ("AUSPEX_TOOLS", "TLA2TOOLS_JAR", "COMMUNITY_MODULES_JAR"):
            self.assertIn(variable, r.stderr)

    def test_a_spec_no_script_can_read(self) -> None:
        self.edit("Tiny.tla", "/\\ x < N", "/\\ x < N + 1")  # Bounded is false now
        with (self.dir / "Tiny.tla").open("ab") as f:
            f.write(b"\\* caf\xe9\n")
        self.assertIn("isn't UTF-8", self.stage("finish", self.dir, "check", want=2).stderr)
        self.assertEqual(self.status()["next"], "check")

    def test_a_mutation_run_that_judges_nothing(self) -> None:
        self.edit("MC.cfg", "INVARIANT Bounded\nPROPERTY ReachesTop\n", "")
        m = json.loads((self.dir / "checks.json").read_text(encoding="utf-8"))
        for c in m["checks"]:
            if c.get("cfg"):
                c["cfg_append"] = "INVARIANT Bounded\nPROPERTY ReachesTop\n"
        write(self.dir / "checks.json", json.dumps(m, indent=2))
        why = self.finish("check", 1)["why"]
        self.assertIn("mutate.py couldn't run", why[0])
        self.assertIn("nothing for a mutant to break", why[0])


if __name__ == "__main__":
    unittest.main()
