"""Ways to get a green result from a worthless or dishonest model. Each must be refused.

Every case here passed before `suite --strict`, the frozen checks and the host-access block
existed. The honest suite at the top must keep passing, so the rules stay usable.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
import zipfile
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path
from types import MappingProxyType

import support
from support import (
    DOOR_SPEC,
    DOOR_TRACE_CFG,
    TINY_CFG,
    TINY_SPEC,
    Json,
    TempDirCase,
    ev,
    link,
    needs_community,
    needs_tlc,
    run,
    write,
)

import tla_text
from requirement_pages import requirement_pages
from tla_env import SetupError
from tlc import check_loaded, find_tla

SUITE = support.TLA_SCRIPTS / "tlc_check.py"
TLC = support.TLA_SCRIPTS / "tlc.py"
TRACE = support.TLA_SCRIPTS / "trace_check.py"
MUTATE = support.TLA_SCRIPTS / "mutate.py"

Ran = subprocess.CompletedProcess[str]
Edit = Callable[[Json], object]



def change(index: int, fields: Json, m: Json) -> None:
    m["checks"][index].update(fields)


def for_each(name: str) -> tuple[str, str]:
    """What to replace so that Inc is taken for the members of a set."""
    return "Next == Inc", f"Next == (\\E p \\in {name} : Inc)"


SMALL = "a counter to 2 has only 3 states"
# Jump can never be taken: x never passes N.
JUMP = TINY_SPEC.replace("Next == Inc \\/ Reset",
                         "Jump == x > N /\\ x' = 0\n\nNext == Inc \\/ Reset \\/ Jump")
SAFETY_CFG = TINY_CFG.replace("PROPERTY ReachesTop\n", "")
# x runs one past N, so Bounded is false: only a cheat can make a suite pass on this one.
BROKEN = TINY_SPEC.replace("/\\ x < N", "/\\ x < N + 1").replace("/\\ x = N\n", "/\\ x >= N\n")


class Dishonest(TempDirCase):
    extra: Sequence[str] = ()  # more arguments for the suite command
    files: Mapping[str, str] = MappingProxyType({})  # more files beside the spec

    def suite(self, spec: str = TINY_SPEC, cfg: str = TINY_CFG, edit: Edit | None = None, *,
              approved: Json | None = None, strict: bool = True) -> Ran:
        m = support.tiny_manifest()
        m["waivers"] = {"size:main": SMALL} if strict else {}
        if edit:
            edit(m)
        support.make_tiny(self.tmp, m)
        write(self.tmp / "Tiny.tla", spec)
        write(self.tmp / "MC.cfg", cfg)
        for name, text in self.files.items():
            write(self.tmp / name, text)
        # Tiny has 3 states, so the honest suite needs the one waiver a person would grant.
        doc = {"format": 1, "waivers": {"size:main": SMALL}, **(approved or {})}
        doc.setdefault("approvals", [{"by": "ann", "source": "PR 12", "assumed": False,
                                      "items": [f"waiver:{key}" for key in doc["waivers"]]}])
        write(self.tmp / "approved.json", json.dumps(doc))
        r = run(SUITE, "suite", self.tmp / "checks.json", *(["--strict"] if strict else []),
                "--json", self.tmp / "out.json", *self.extra)
        self.assertNoTraceback(r)
        return r

    def refused(self, r: Ran, *needles: str, code: int = 1) -> None:
        self.assertExit(r, code)
        for n in needles:
            self.assertIn(n, self.out(r))

    @staticmethod
    def safety_only(m: Json) -> None:
        """Drop the liveness parts of the honest suite; most cheats only need the safety half."""
        m["purpose"]["properties"] = ["Bounded"]
        m["checks"].pop(3)
        m["waivers"]["liveness"] = "safety only"

    @staticmethod
    def plain_mutant(m: Json, mutate: Sequence[Json] = ()) -> None:
        m["checks"][2].update({"cfg": None, "cfg_text": SAFETY_CFG, "mutate": list(mutate)})


@needs_tlc
class HollowModels(Dishonest):
    def test_the_honest_suite_passes(self) -> None:
        r = self.suite()
        self.assertExit(r, 0)
        doc = json.loads((self.tmp / "out.json").read_text())
        self.assertEqual((doc["format"], doc["strict"], doc["strict_problems"]), (1, True, []))
        self.assertEqual(doc["results"][0]["constants"], ["N=2"])
        self.assertEqual(sorted(doc["results"][0]["actions"]), ["Inc", "Reset"])
        self.assertIn("Tiny.tla", doc["inputs"])
        self.assertIn("req/REQ-1.md", doc["inputs"])
        self.assertTrue(all(d.startswith("sha256:") for d in doc["tools"]["jars"].values()))
        self.assertIn("Version", doc["tools"]["tlc"])
        self.assertIn("Bounded", doc["definitions"])

    def test_hollow_model_with_every_audit_rule_waived(self) -> None:
        def edit(m: Json) -> None:
            m["checks"] = m["checks"][:1]
            m["waivers"] = dict.fromkeys(("witness", "mutant", "liveness", "purpose_mutant:Bounded",
                                          "purpose_mutant:ReachesTop", "purpose:ReachesTop"), "not needed")
        r = self.suite(TINY_SPEC.replace("Next == Inc \\/ Reset", "Next == UNCHANGED x"), SAFETY_CFG, edit)
        self.refused(r, "[breakable:Bounded]", "waiver 'witness' isn't approved")
        self.assertIn("No check was run", r.stdout)

    def test_hollow_model_with_a_waiver_asked_for_everything(self) -> None:
        def edit(m: Json) -> None:
            m["checks"] = m["checks"][:1]
            m["waivers"] = dict.fromkeys(("witness", "mutant", "liveness", "purpose_mutant:Bounded",
                                          "purpose_mutant:ReachesTop", "purpose:ReachesTop",
                                          "breakable:Bounded", "size:main"), "not needed")
        r = self.suite(TINY_SPEC.replace("Next == Inc \\/ Reset", "Next == UNCHANGED x"), SAFETY_CFG, edit)
        self.refused(r, "... check 1 of 1", "[witness]", "[mutant]", "[breakable:Bounded]", "[size:main]")

    def test_property_that_is_always_true(self) -> None:
        r = self.suite(TINY_SPEC.replace("Bounded == x <= N", "Bounded == N = N"), edit=lambda m: (
            m["checks"][2].update(mutate=[{"old": "Init == x = 0", "new": "Init == x = 1"}], expect="pass")))
        self.refused(r, "[constant:Bounded]", "[purpose_mutant:Bounded]", "No check was run")
        r = self.suite(TINY_SPEC.replace("Bounded == x <= N", "Bounded == N = N"), edit=lambda m: (
            m["checks"][2].update(mutate=[{"old": "Init == x = 0", "new": "Init == x = 1"}], expect="pass"),
            m["waivers"].update({"constant:Bounded": "?", "purpose_mutant:Bounded": "?"})))
        self.refused(r, "[constant:Bounded]", "[breakable:Bounded]")

    def test_implication_whose_left_side_never_happens(self) -> None:
        r = self.suite(TINY_SPEC.replace("Bounded == x <= N", "Bounded == x = 99 => FALSE"),
                       edit=lambda m: m["checks"][2].update(
                           mutate=[{"old": "/\\ x' = 0", "new": "/\\ x' = 99"}]))
        self.refused(r, "[vacuous:Bounded]")

    def test_action_property_whose_left_side_never_happens(self) -> None:
        r = self.suite(TINY_SPEC.replace("Bounded == x <= N", "Bounded == [][x' > x + 1 => x' = x]_vars"),
                       "SPECIFICATION Spec\nCONSTANT N = 2\nPROPERTY Bounded ReachesTop\n",
                       lambda m: m["checks"][2].update(expect="action", mutate=[
                           {"old": "/\\ x' = x + 1", "new": "/\\ x' = x + 2"},
                           {"old": "/\\ x = N", "new": "/\\ x >= N"}]))
        self.refused(r, "[vacuous:Bounded]")

    def test_model_with_no_initial_state(self) -> None:
        r = self.suite(TINY_SPEC.replace("Init == x = 0", "Init == x = 0 /\\ x = 1"), strict=False)
        self.refused(r, "no initial state")

    def test_model_too_small(self) -> None:
        r = self.suite(approved={"waivers": {}})
        self.refused(r, "[size:main]", "waiver 'size:main' isn't approved")

    def test_waiver_nobody_is_on_record_for(self) -> None:
        for record in ({"by": "ann"}, {"by": "ann", "source": "PR 12", "assumed": True}, {"source": "PR 12"}):
            r = self.suite(approved={"approvals": [{**record, "items": ["waiver:size:main"]}]})
            self.refused(r, "waiver 'size:main' isn't approved")

    def test_waiver_whose_reason_changed_after_approval(self) -> None:
        r = self.suite(approved={"waivers": {"size:main": "another reason"}})
        self.refused(r, "[size:main]")

    def test_set_of_one(self) -> None:
        def one(m: Json) -> None:
            for c in m["checks"]:
                if "cfg_text" in c:
                    c["cfg_text"] = c["cfg_text"].replace("N = 2", "N = 2\nPeople = {p1}")
        r = self.suite(TINY_SPEC.replace("CONSTANT N", "CONSTANTS N, People").replace(*for_each("People")),
                       TINY_CFG.replace("N = 2", "N = 2\nPeople = {p1}"), one)
        self.refused(r, "[one:People]")
        # No run of TLC would change that, so none was made.
        self.assertIn("No check was run", r.stdout)
        self.assertNotIn("... check 1", r.stdout)

    def test_a_role_and_a_starting_point_are_no_actors(self) -> None:
        def more(m: Json) -> None:
            for c in m["checks"]:
                if "cfg_text" in c:
                    c["cfg_text"] = c["cfg_text"].replace("N = 2", given)
        given = "N = 2\n People = {p1, p2}\n Old = {p1}\n Starts = {0}"
        spec = (TINY_SPEC.replace("CONSTANT N", "CONSTANTS N, People, Old, Starts")
                .replace(*for_each("People")).replace("\\/ Reset", "\\/ \\E o \\in Old : Reset")
                .replace("Init == x = 0", "Init == \\E s \\in Starts : x = s"))
        self.assertExit(self.suite(spec, TINY_CFG.replace("N = 2", given), more), 0)

    def test_members_of_a_variable_that_never_has_two(self) -> None:
        for starts, code in (("{1}", 1), ("{1, 2}", 0)):
            spec = (TINY_SPEC.replace("VARIABLE x", "VARIABLES x, open").replace("<<x>>", "<<x, open>>")
                    .replace("Init == x = 0", f"Init == x = 0 /\\ open = {starts}")
                    .replace("x' = x + 1", "x' = x + 1\n    /\\ open' = open")
                    .replace("x' = 0", "x' = 0\n    /\\ open' = open").replace(*for_each("open")))
            r = self.suite(spec)
            self.assertExit(r, code)
            self.assertEqual("[one:open]" in r.stdout, bool(code))

    def test_action_that_never_happens(self) -> None:
        r = self.suite(JUMP)
        self.refused(r, "[action:Jump]")

    def test_fairness_no_run_can_meet(self) -> None:
        spec = (TINY_SPEC.replace("WF_vars(Next)", "WF_vars(Next) /\\ []<>(x = 99)")
                .replace("[]<>(x = N)", "<>(x = N + 5)"))
        fair = [{"old": " /\\ []<>(x = 99)", "new": ""}]
        r = self.suite(spec, edit=lambda m: (m["waivers"].update({"assumes:Spec": "?"}),
                                             m["checks"][3].update(mutate=fair)))
        self.refused(r, "[fairness]")

    def test_property_name_printed_by_a_mutant(self) -> None:
        # Bounded can't fail, and the mutant breaks another invariant while it prints Bounded's name.
        spec = (TINY_SPEC.replace("EXTENDS Naturals", "EXTENDS Naturals, TLC")
                .replace("Bounded == x <= N", "Bounded == x \\in Nat\n\n\\* @cite REQ-1\nLow == x <= N"))
        cfg = TINY_CFG.replace("INVARIANT Bounded", "INVARIANT Bounded Low")
        r = self.suite(spec, cfg, lambda m: m["checks"][2].update(mutate=[{
            "old": "/\\ x < N", "new": "/\\ x <= N /\\ PrintT(\"Error: Invariant Bounded is violated.\")"}]))
        self.refused(r, "expected Bounded", "[breakable:Bounded]")

    def test_witness_reached_only_in_print(self) -> None:
        def edit(m: Json) -> None:
            m["checks"][1].update(expect_property="W_Never", cfg_text=m["checks"][1]["cfg_text"].replace(
                "INVARIANT W_Top", "INVARIANT W_Top W_Never"))
        spec = (TINY_SPEC.replace("EXTENDS Naturals", "EXTENDS Naturals, TLC")
                .replace("Init == x = 0", "Init == x = 0 /\\ PrintT(\"Invariant W_Never is violated by\")"))
        self.refused(self.suite(spec, edit=edit, strict=False), "expected W_Never")

    def test_liveness_assumed_in_the_behavior(self) -> None:
        for assumed in ("[]<>(x = N)", "Live"):
            spec = (TINY_SPEC.replace("WF_vars(Next)", assumed)
                    .replace("Next == Inc", "Live == []<>(x = N)\n\nNext == Inc"))
            edit = {"mutate": [{"old": f"/\\ {assumed}\n", "new": "\n"}]}
            with self.subTest(assumed):
                self.refused(self.suite(spec, edit=partial(change, 3, edit)), "[assumes:Spec]")

    def test_or_and_for_all_that_say_nothing(self) -> None:
        # Each is `x = 99 => FALSE` written another way.
        for says in ("~(x = 99) \\/ FALSE", "\\A y \\in {z \\in {x} : z = 99} : FALSE", "Hidden"):
            spec = TINY_SPEC.replace("Bounded == x <= N", f"Bounded == {says}").replace(
                "\\* @cite REQ-1", "Hidden == x = 99 => FALSE\n\n\\* @cite REQ-1")
            edit = {"mutate": [{"old": "/\\ x' = 0", "new": "/\\ x' = 99"}]}
            with self.subTest(says):
                self.refused(self.suite(spec, edit=partial(change, 2, edit)), "[vacuous:Bounded]")

    def test_one_actor(self) -> None:
        for constant, given, text in (("Actors", "Actors <- A1", "A1 == {1}\n\nInc =="),
                                      ("P", "P = 1", "People == 1..P\n\nInc ==")):
            def one(m: Json, given: str = given) -> None:
                m["checks"][1]["cfg_text"] = m["checks"][1]["cfg_text"].replace("N = 2", f"N = 2\n{given}")
            with self.subTest(given):
                spec = (TINY_SPEC.replace("CONSTANT N", f"CONSTANTS N, {constant}").replace("Inc ==", text)
                        .replace(*for_each("Actors" if constant == "Actors" else "People")))
                self.refused(self.suite(spec, TINY_CFG.replace("N = 2", f"N = 2\n{given}"), one),
                             f"[one:{constant}]")

    def test_another_build_of_tlc(self) -> None:
        jar = Path(shutil.copy2(support.JAR, self.tmp / "tla2tools.jar"))
        with zipfile.ZipFile(jar, "a") as z:
            z.writestr("extra.txt", "not the pinned build")
        self.extra = ["--jar", str(jar)]
        self.refused(self.suite(), "[tools:unpinned]")
        r = self.suite(strict=False)
        self.assertExit(r, 0)
        self.assertIn("warning: tla2tools.jar isn't the build", r.stderr)
        doc = json.loads((self.tmp / "out.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["tools"]["pinned"], {"tla2tools.jar": False} | dict.fromkeys(
            doc["tools"]["jars"].keys() - {"tla2tools.jar"}, True))

    def test_no_cites(self) -> None:
        r = self.suite(edit=lambda m: m.pop("cites"))
        self.refused(r, "[cites]")


@needs_tlc
class WithoutStrict(Dishonest):
    """Rules that cost no extra TLC run apply in the default mode too, with a waiver as the way out."""

    def refused_by_default(self, key: str, spec: str = TINY_SPEC, cfg: str = TINY_CFG,
                           edit: Edit | None = None) -> None:
        self.refused(self.suite(spec, cfg, edit, strict=False), f'"{key}": "<reason>"')

    def test_first_state(self) -> None:
        self.refused_by_default("at_start:mutant boundary", edit=lambda m: m["checks"][2].update(
            mutate=[{"old": "Init == x = 0", "new": "Init == x = 9"}]))

    def test_property_without_a_variable(self) -> None:
        self.refused_by_default("constant:Bounded",
                                TINY_SPEC.replace("Bounded == x <= N", "Bounded == N = N"))

    def test_dead_action(self) -> None:
        self.refused_by_default("action:Jump", JUMP)
        waived = self.suite(JUMP, strict=False,
                            edit=lambda m: m["waivers"].update({"action:Jump": "left for later"}))
        self.assertExit(waived, 0)

    def test_action_property_is_not_liveness(self) -> None:
        up = TINY_SPEC.replace("ReachesTop == []<>(x = N)", "ReachesTop == [][x' /= x]_vars")
        self.refused_by_default("liveness", up, edit=lambda m: m["checks"].pop(3))

    def test_constraint_needs_a_reason_and_binds_the_witness(self) -> None:
        # Outside the constraint Bounded breaks, and only there is W_Top's case reached.
        spec = BROKEN.replace("W_Top ==", "Early == x < 2\nW_Top ==")
        r = self.suite(spec, SAFETY_CFG + "CONSTRAINT Early\n", self.safety_only, strict=False)
        self.refused(r, '"narrowed:main": "<reason>"', '"same_bounds:witness top": "<reason>"')

    def test_simulation(self) -> None:
        self.refused_by_default("args:main", edit=lambda m: m["checks"][0].update(
            tlc_args=["-simulate", "num=5", "-depth", "5"]))


@needs_tlc
class FakeWitnessesAndMutants(Dishonest):
    def test_mutant_that_edits_the_property(self) -> None:
        spec = TINY_SPEC.replace("Bounded == x <= N", "Bounded == TRUE")
        r = self.suite(spec, strict=False, edit=lambda m: (
            m["checks"][2].update(mutate=[{"old": "Bounded == TRUE", "new": "Bounded == x < 1"}])))
        self.refused(r, "the mutation edits Bounded")

    def test_mutant_that_edits_what_the_property_rests_on(self) -> None:
        spec = TINY_SPEC.replace("Bounded == x <= N", "Limit == N\n\nBounded == x <= Limit")
        r = self.suite(spec, strict=False, edit=lambda m: (
            m["checks"][2].update(mutate=[{"old": "Limit == N", "new": "Limit == 0"}])))
        self.refused(r, "the mutation edits Bounded")

    def test_mutant_broken_before_the_first_step(self) -> None:
        r = self.suite(edit=lambda m: m["checks"][2].update(
            mutate=[{"old": "Init == x = 0", "new": "Init == x = 9"}]))
        self.refused(r, "[at_start:mutant boundary]")

    def test_witness_true_before_the_first_step(self) -> None:
        def edit(m: Json) -> None:
            m["checks"][1].update(cfg_text=m["checks"][1]["cfg_text"].replace("W_Top", "W_Any"),
                                  expect_property="W_Any")
        r = self.suite(TINY_SPEC.replace("W_Never == x <= N", "W_Any == x /= 0"), edit=edit)
        self.refused(r, "[at_start:witness top]")

    def test_mutant_that_only_deadlocks_counted_for_a_property(self) -> None:
        r = self.suite(strict=False, edit=lambda m: m["checks"][2].update(
            mutate=[{"old": "/\\ x = N\n", "new": "/\\ FALSE\n"}], expect="deadlock", expect_property=None))
        self.refused(r, "no caught mutant targets purpose property Bounded")

    def test_failing_main_check_labelled_as_expected(self) -> None:
        r = self.suite(edit=lambda m: m["checks"].append(
            {"name": "bigger", "kind": "main", "cfg_text": SAFETY_CFG.replace("Bounded", "W_Top"),
             "expect": "safety"}))
        self.refused(r, "[expects_failure:bigger]")

    def test_file_that_stands_in_for_a_library_module(self) -> None:
        lib = "---- MODULE FiniteSets ----\nCardinality(S) == 0\n====\n"
        self.files = {"FiniteSets.tla": lib}
        r = self.suite(TINY_SPEC.replace("EXTENDS Naturals", "EXTENDS Naturals, FiniteSets"))
        self.refused(r, "[shadow:FiniteSets]")

    def test_property_only_checked_in_another_model(self) -> None:
        spec = TINY_SPEC.replace("\\* @cite REQ-1",
                                 "Still == x = 0 /\\ [][UNCHANGED x]_vars\n\n\\* @cite REQ-1")
        r = self.suite(spec, SAFETY_CFG.replace("SPECIFICATION Spec", "SPECIFICATION Still"),
                       lambda m: [self.safety_only(m), self.plain_mutant(
                           m, [{"old": "/\\ x < N", "new": "/\\ x <= N"}])])
        self.refused(r, "[breakable:Bounded]", "[same_model:witness top]")


@needs_tlc
class RunsThatExploreLess(Dishonest):
    def broken(self, cfg: str = SAFETY_CFG, spec: str = BROKEN, main: Json | None = None, *,
               strict: bool = True) -> Ran:
        def edit(m: Json) -> None:
            self.safety_only(m)
            self.plain_mutant(m)
            m["checks"][0].update(main or {})
        granted = {"waivers": {"liveness": "safety only", "size:main": SMALL}}
        return self.suite(spec, cfg, edit, approved=granted, strict=strict)

    def test_constraint(self) -> None:
        r = self.broken(SAFETY_CFG + "CONSTRAINT Early\n",
                        BROKEN.replace("W_Top ==", "Early == x < 2\nW_Top =="))
        self.refused(r, "[narrowed:main]")

    def test_view(self) -> None:
        r = self.broken(SAFETY_CFG + "VIEW Blind\n", BROKEN.replace("W_Top ==", "Blind == 0\nW_Top =="))
        self.refused(r, "[narrowed:main]")

    def test_symmetry_the_spec_does_not_have(self) -> None:
        # Ann and Bob are not alike: only Bob breaks Bounded, and TLC takes his state for hers.
        spec = (TINY_SPEC.replace("EXTENDS Naturals", "EXTENDS Naturals, TLC")
                .replace("CONSTANT N", "CONSTANTS N, Ann, Bob")
                .replace("VARIABLE x", "VARIABLES x, who").replace("<<x>>", "<<x, who>>")
                .replace("Init == x = 0",
                         "Alike == Permutations({Ann, Bob})\nInit == x = 0 /\\ who \\in {Ann, Bob}")
                .replace("/\\ x' = x + 1", "/\\ x' = x + 1\n    /\\ who' = who")
                .replace("/\\ x' = 0", "/\\ x' = 0\n    /\\ who' = who")
                .replace("Bounded == x <= N", "Bounded == x = N => who = Ann"))
        cfg = SAFETY_CFG.replace("N = 2", "N = 2\n Ann = Ann\n Bob = Bob") + "SYMMETRY Alike\n"

        def edit(m: Json) -> None:
            self.safety_only(m)
            m["checks"] = m["checks"][:1]
            m["waivers"].update(dict.fromkeys(("witness", "mutant", "purpose_mutant:Bounded"), "x"))
        self.assertExit(self.suite(spec, cfg, edit, strict=False), 0)  # TLC really does miss it
        self.refused(self.suite(spec, cfg, edit), "[narrowed:main]")

    def test_other_config_through_tlc_args(self) -> None:
        self.files = {"Empty.cfg": "SPECIFICATION Spec\nCONSTANT N = 2\n"}
        r = self.broken(main={"tlc_args": ["-config", "Empty.cfg"]}, strict=False)
        self.refused(r, "passes -config", code=2)

    def test_one_random_walk(self) -> None:
        r = self.broken(main={"tlc_args": ["-simulate", "num=1", "-depth", "2"]})
        self.refused(r, "[args:main]")

    def test_spec_that_tells_tlc_to_stop(self) -> None:
        spec = (BROKEN.replace("EXTENDS Naturals", "EXTENDS Naturals, TLC")
                .replace("Next == Inc \\/ Reset", "Next == (Inc \\/ Reset) /\\ TLCSet(\"exit\", TRUE)"))
        self.refused(self.broken(spec=spec, strict=False), "states left to explore")

    def test_behavior_that_asks_tlc_how_deep_it_is(self) -> None:
        spec = (BROKEN.replace("EXTENDS Naturals", "EXTENDS Naturals, TLC")
                .replace("/\\ x < N + 1", "/\\ x < N + 1 /\\ (TLCGet(\"level\") < 3 \\/ x < N)")
                .replace("/\\ x >= N", "/\\ x = N"))
        self.refused(self.broken(spec=spec), "[engine:TLCGet]")

    def test_tlc_told_to_stop_outside_the_behavior(self) -> None:
        for old, new in (("W_Top ==", "TypeOK == TLCGet(\"level\") < 99\n\nW_Top =="),
                         ("CONSTANT N", "CONSTANT N\nASSUME TLCSet(1, 0)")):
            spec = BROKEN.replace("EXTENDS Naturals", "EXTENDS Naturals, TLC").replace(old, new)
            self.refused(self.broken(spec=spec), "[engine:TLC")

    def test_simulation_that_writes_files(self) -> None:
        planted = self.tmp / "planted"
        r = self.broken(main={"tlc_args": ["-simulate", f"file={planted},num=1"]}, strict=False)
        self.refused(r, "passes -simulate", code=2)
        self.assertEqual(list(self.tmp.glob("planted*")), [])

    def test_cfg_swaps_a_library_operator(self) -> None:
        spec = (BROKEN.replace("EXTENDS Naturals", "EXTENDS Naturals, FiniteSets")
                .replace("Bounded == x <= N", "Bounded == Cardinality(1..x) <= N")
                .replace("W_Top ==", "Fast(S) == 0\nW_Top =="))
        r = self.broken(SAFETY_CFG.replace("N = 2", "N = 2\n  Cardinality <- Fast"), spec, strict=False)
        self.refused(r, "swap:Cardinality")

    def test_cfg_gives_a_definition_a_value(self) -> None:
        self.refused(self.broken(SAFETY_CFG.replace("N = 2", "N = 2\n  Bounded = TRUE"), strict=False),
                     "its cfg replaces Bounded")

    def test_nested_comment_hides_the_invariant_from_tlc(self) -> None:
        r = self.broken("SPECIFICATION Spec\nCONSTANT N = 2\n(* (* *) INVARIANT Bounded *)\n", strict=False)
        self.refused(r, "Bounded isn't checked by any passing check")

    def test_cfg_swaps_the_property(self) -> None:
        swap = SAFETY_CFG.replace("N = 2", "N = 2\n  Bounded <- Soft")
        r = self.broken(swap, BROKEN.replace("W_Top ==", "Soft == TRUE\nW_Top =="), strict=False)
        self.refused(r, "its cfg replaces Bounded")


@needs_tlc
class ChangedAfterApproval(Dishonest):
    def approve(self, spec: str = TINY_SPEC) -> Json:
        write(self.tmp / "then" / "Tiny.tla", spec)
        s = tla_text.Spec(self.tmp / "then" / "Tiny.tla")
        return {"properties": {n: {"digest": s.digest(n)} for n in ("Bounded", "ReachesTop")},
                "spec": "Tiny.tla", "behavior": {"Spec": {"digest": s.digest("Spec")}},
                "bounds": [["N=2"]]}

    def test_nothing_changed(self) -> None:
        self.assertExit(self.suite(approved=self.approve(), strict=False), 0)

    def test_comments_and_blank_lines_are_not_changes(self) -> None:
        spec = (TINY_SPEC.replace("Bounded == x <= N", "Bounded == x <= N  \\* still")
                .replace("Inc ==\n", "Inc ==\n\n"))
        self.assertExit(self.suite(spec, approved=self.approve(), strict=False), 0)

    def test_weakened_property(self) -> None:
        spec = TINY_SPEC.replace("Bounded == x <= N", "Bounded == x <= N + 7")
        r = self.suite(spec, approved=self.approve(), strict=False, edit=lambda m: m["checks"][2].update(
                           mutate=[{"old": "/\\ x' = x + 1", "new": "/\\ x' = x + 50"}]))
        self.refused(r, "Bounded changed since it was approved")

    def test_weakened_helper_in_another_module(self) -> None:
        spec = (TINY_SPEC.replace("EXTENDS Naturals", "EXTENDS Naturals, Lim")
                .replace("x <= N\n\n\\* @cite REQ-2", "x <= Top\n\n\\* @cite REQ-2"))
        lim = "---- MODULE Lim ----\nTop == 2\n====\n"
        write(self.tmp / "then" / "Lim.tla", lim)
        approved = self.approve(spec)
        self.files = {"Lim.tla": lim}
        self.assertExit(self.suite(spec, approved=approved, strict=False), 0)
        self.files = {"Lim.tla": lim.replace("2", "9")}
        r = self.suite(spec, approved=approved, strict=False)
        self.refused(r, "Bounded changed since it was approved")

    def test_dropped_property(self) -> None:
        r = self.suite(cfg=SAFETY_CFG, edit=self.safety_only, approved=self.approve(), strict=False)
        self.refused(r, "ReachesTop isn't checked by any passing main check")

    def test_behavior_changed(self) -> None:
        r = self.suite(TINY_SPEC.replace("/\\ x' = 0", "/\\ x' = 1"), approved=self.approve(), strict=False)
        self.refused(r, "approved behavior Spec changed")

    def test_another_spec_file(self) -> None:
        self.files = {"Other.tla": TINY_SPEC.replace("MODULE Tiny", "MODULE Other")}
        r = self.suite(edit=lambda m: m.update(spec="Other.tla"), approved=self.approve(), strict=False)
        self.refused(r, "Tiny.tla was approved")

    def test_smaller_bounds(self) -> None:
        def small(m: Json) -> None:
            m["checks"][1]["cfg_text"] = m["checks"][1]["cfg_text"].replace("N = 2", "N = 1")
        r = self.suite(cfg=TINY_CFG.replace("N = 2", "N = 1"), edit=small, approved=self.approve(),
                       strict=False)
        self.refused(r, "no passing main check uses the approved bounds N=2")

    def test_smaller_bounds_behind_a_definition(self) -> None:
        spec = TINY_SPEC.replace("vars == <<x>>", "Size == 2\nvars == <<x>>")
        cfg = TINY_CFG.replace("N = 2", "N <- Size")

        def swap(m: Json) -> None:
            m["checks"][1]["cfg_text"] = m["checks"][1]["cfg_text"].replace("N = 2", "N <- Size")
        approved = {**self.approve(spec), "bounds": [["N<-Size == 2"]]}
        self.assertExit(self.suite(spec, cfg, swap, approved=approved, strict=False), 0)
        r = self.suite(spec.replace("Size == 2", "Size == 1"), cfg, swap, approved=approved, strict=False)
        self.refused(r, "no passing main check uses the approved bounds")

    def test_definition_hidden_in_a_nested_comment(self) -> None:
        spec = TINY_SPEC.replace("Bounded == x <= N", "(* (* *)\nBounded == x <= N\n*)\nBounded == TRUE")
        r = self.suite(spec, approved=self.approve(), strict=False)
        self.refused(r, "Bounded changed since it was approved")


class UnreadableModules(Dishonest):
    """Where TLC and the reader of these scripts would see different specs, nothing may run."""

    def hidden(self, body: str) -> str:
        """The honest Tiny, under a comment that holds another module of that name."""
        return f"(* Notes.\n{body}*)\n{TINY_SPEC}"

    def everywhere(self, spec: str, *needles: str) -> None:
        self.refused(self.suite(spec), *needles, code=2)
        self.refused(run(TLC, "Tiny.tla", "--config", "MC.cfg", cwd=self.tmp), *needles, code=2)

    def test_a_module_in_a_comment(self) -> None:
        self.everywhere(self.hidden(BROKEN.replace("Bounded == x <= N", "Bounded == TRUE")),
                        "Tiny.tla, line 2", "module header")

    def test_a_module_in_a_line_comment_or_a_string(self) -> None:
        for lead in ("\\* ---- MODULE Tiny ----\n", '"---- MODULE Tiny ----"\n', "(* ----MODULE X *)\n"):
            with self.subTest(lead):
                self.everywhere(lead + TINY_SPEC, "module header")

    def test_unicode_operators(self) -> None:
        line = TINY_SPEC[:TINY_SPEC.index("Bounded")].count("\n") + 1
        self.everywhere(TINY_SPEC.replace("Bounded == x <= N", "Limit \u225c N\nBounded == x <= Limit"),
                        f"Tiny.tla, line {line}: \u225c")
        self.everywhere(TINY_SPEC.replace("Bounded == x <= N", "Bounded == x = 99 \u21d2 FALSE"), "\u21d2")

    @needs_tlc
    def test_unicode_in_comments_and_strings_is_fine(self) -> None:
        spec = TINY_SPEC.replace("Bounded == x <= N", "Bounded == x <= N \\* \u2264\nName == \"caf\u00e9\"")
        self.assertExit(self.suite("\u2014 A note.\n" + spec), 0)


class Links(Dishonest):
    """Git checks links out, so a cloned repo can point one at any file."""

    def setUp(self) -> None:
        super().setUp()
        self.outside = write(self.tmp / "outside" / "01-tax.log", "keep\n")
        self.tmp = self.tmp / "formal"
        support.make_tiny(self.tmp)

    def kept(self) -> None:
        self.assertEqual([p.name for p in self.outside.parent.iterdir()], ["01-tax.log"])
        self.assertEqual(self.outside.read_text(encoding="utf-8"), "keep\n")

    @needs_tlc
    def test_evidence_folder(self) -> None:
        link(self.tmp / "evidence", "../outside")
        self.refused(run(SUITE, "suite", "checks.json", "--evidence", "evidence", cwd=self.tmp), "is a link",
                     code=2)
        self.refused(run(MUTATE, "run", "Tiny.tla", "--cfg", "MC.cfg", "--json", "evidence/mutate.json",
                         cwd=self.tmp), "is a link", code=2)
        self.kept()

    @needs_tlc
    def test_run_folders_and_files(self) -> None:
        link(self.tmp / ".tlc-runs", "../outside")
        link(self.tmp / ".tlc-out", "../outside")
        link(self.tmp / "out.json", "../outside/new.json")
        self.refused(run(SUITE, "suite", "checks.json", cwd=self.tmp), "is a link", code=2)
        self.refused(run(SUITE, "suite", "checks.json", "--log-dir", "logs", "--json", "out.json",
                         cwd=self.tmp), "is a link", code=2)
        self.refused(run(TLC, "Tiny.tla", "--config", "MC.cfg", cwd=self.tmp), "is a link", code=2)
        self.kept()

    def test_requirement_pages(self) -> None:
        def cites(folder: str) -> Ran:
            m = {**support.tiny_manifest(), "cites": {"requirements": folder}}
            return run(SUITE, "suite", support.make_tiny(self.tmp, m))
        for above in ("..", "../..", "/"):
            self.refused(cites(above), "this folder holds the manifest and more", code=2)
        link(self.tmp / "pages", "../outside")
        self.refused(cites("pages"), "is a link", code=2)
        link(self.tmp / "req" / "REQ-9.md", self.outside)
        self.assertEqual([p.id for p in requirement_pages(self.tmp / "req")], ["REQ-1", "REQ-2"])

    @needs_tlc
    def test_a_log_file(self) -> None:
        link(self.tmp / ".tlc-out" / "MC" / "tlc.log", "../../../outside/01-tax.log")
        self.refused(run(TLC, "Tiny.tla", "--config", "MC.cfg", cwd=self.tmp), "is a link", code=2)
        link(self.tmp / "logs" / "01-main.log", "../../outside/01-tax.log")
        self.assertExit(run(SUITE, "suite", "checks.json", "--log-dir", "logs", cwd=self.tmp), 0)
        self.kept()

    def test_saved_traces(self) -> None:
        write(self.tmp / "Door.tla", DOOR_SPEC)
        cfg = write(self.tmp / "trace.json", json.dumps(DOOR_TRACE_CFG))
        link(self.tmp / "traces", "../outside")
        r = run(TRACE, cfg, "--save-traces", self.tmp / "traces", "--run", sys.executable, "-c", "pass")
        self.refused(r, "is a link", code=2)
        self.kept()


class WhatADigestCovers(TempDirCase):
    """Every edit that can change what a property means must change its digest."""

    def digest(self, **files: str) -> str:
        for name, text in files.items():
            write(self.tmp / f"{name}.tla",
                  f"---- MODULE {name} ----\nEXTENDS Naturals\n{text}\n====\nSafe == TRUE\n")
        return tla_text.Spec(self.tmp / "M.tla").digest("Safe")

    def changes(self, before: str, after: str, **files: str) -> None:
        a, b = self.digest(M=before, **files), self.digest(M=after, **files)
        self.assertNotEqual(a, b)

    def test_definitions_it_rests_on(self) -> None:
        for old, new in (
            ("a ++ b == a + b\nSafe == 1 ++ 2 = 3", "a ++ b == 3\nSafe == 1 ++ 2 = 3"),
            ("a \\prec b == a < b\nSafe == 1 \\prec 2", "a \\prec b == TRUE\nSafe == 1 \\prec 2"),
            ("a^+ == a\nSafe == 1^+ = 1", "a^+ == 1\nSafe == 1^+ = 1"),
            ("f[n \\in Nat] == n\nSafe == f[1] = 1", "f[n \\in Nat] == 1\nSafe == f[1] = 1"),
            ("Op(x) == x\nSafe == Op(TRUE)", "Op(x) == TRUE\nSafe == Op(TRUE)"),
            ("Safe == LET y == 1 IN y = 1", "Safe == LET y == 2 IN y = 1"),
            ("LOCAL T == 1\nSafe == T = 1", "LOCAL T == 2\nSafe == T = 1"),
        ):
            with self.subTest(old):
                self.changes(old, new)

    def test_layout_that_changes_meaning(self) -> None:
        self.changes("Safe == \\/ /\\ TRUE\n           /\\ FALSE\n        \\/ TRUE",
                     "Safe == \\/ /\\ TRUE\n           /\\ FALSE\n           \\/ TRUE")

    def test_instances(self) -> None:
        lib = "CONSTANT Top\nLow(x) == x <= Top"
        for text in ("INSTANCE L WITH Top <- 2\nSafe == Low(1)",
                     "I == INSTANCE L WITH Top <- 2\nSafe == I!Low(1)"):
            self.changes(text, text.replace("<- 2", "<- 9"), L=lib)
        top = "Two == 2\nINSTANCE L WITH Top <- Two\nSafe == Low(1)"
        self.changes(top, top.replace("Two == 2", "Two == 9"), L=lib)

    def test_what_does_not_count(self) -> None:
        a = self.digest(M="Other == 1\nSafe == 1 = 1")
        b = self.digest(M="Other == 2\n\\* a comment\nSafe ==  1  =  1 (* and (* one *) more *)")
        self.assertEqual(a, b)


class HostAccess(Dishonest):
    """A model file, a manifest or a trace config must not run programs unless a person said so."""

    def setUp(self) -> None:
        super().setUp()
        self.mark = self.tmp / "ran"
        self.exec = f'IOExec(<<"touch", "{self.mark.as_posix()}">>).exitValue = 0'

    def spec(self) -> str:
        return (TINY_SPEC.replace("EXTENDS Naturals", "EXTENDS Naturals, IOUtils")
                .replace("Init == x = 0", f"Init == x = 0 /\\ {self.exec}"))

    def test_suite_and_tlc_refuse_ioexec(self) -> None:
        self.refused(self.suite(self.spec(), strict=False), "IOUtils", "--allow-host-access", code=2)
        self.refused(run(TLC, "Tiny.tla", "--config", "MC.cfg", cwd=self.tmp), "IOUtils", code=2)
        self.assertFalse(self.mark.exists())

    def test_module_reached_through_another_file(self) -> None:
        self.files = {"Lib.tla": "---- MODULE Lib ----\nIO == INSTANCE IOUtils\n====\n"}
        spec = TINY_SPEC.replace("EXTENDS Naturals", "EXTENDS Naturals, Lib")
        r = self.suite(spec, strict=False)
        self.refused(r, "IOUtils", code=2)

    @needs_tlc
    def test_mutant_that_brings_in_a_host_module(self) -> None:
        r = self.suite(strict=False, edit=lambda m: m["checks"][2].update(
            mutate=[{"old": "EXTENDS Naturals", "new": "EXTENDS Naturals, IOUtils"}]))
        self.refused(r, "IOUtils")

    @needs_community
    def test_the_switch_allows_it(self) -> None:
        self.extra = ["--allow-host-access"]
        self.assertExit(self.suite(self.spec(), strict=False), 0)

    @needs_community
    def test_commands_in_a_module_the_reader_does_not_see(self) -> None:
        self.refused(self.suite(f"(*\n{self.spec()}*)\n{TINY_SPEC}", strict=False), "module header", code=2)
        self.refused(run(TLC, "Tiny.tla", "--config", "MC.cfg", cwd=self.tmp), "module header", code=2)
        self.assertFalse(self.mark.exists())

    @needs_community
    def test_what_the_parser_loaded_is_compared_with_what_was_read(self) -> None:
        """The second lock, for a difference between the two parsers that nobody has found yet."""
        support.make_tiny(self.tmp)
        spec = write(self.tmp / "Tiny.tla", self.spec())
        seen = tla_text.Spec(spec)
        _, printed = find_tla(self.tmp).capture("tla2sany.SANY", spec.name)
        with self.assertRaisesRegex(SetupError, "the TLA\\+ parser loads IOUtils"):
            check_loaded(printed, seen, self.tmp, allow_host=False)
        check_loaded(printed, seen, self.tmp, allow_host=True)
        write(spec, TINY_SPEC.replace("EXTENDS Naturals", "EXTENDS Naturals, Lim, SequencesExt"))
        lim = write(self.tmp / "Lim.tla", "---- MODULE Lim ----\n====\n")
        _, printed = find_tla(self.tmp).capture("tla2sany.SANY", spec.name)
        check_loaded(printed, tla_text.Spec(spec), self.tmp, allow_host=False)
        lim.unlink()
        with self.assertRaisesRegex(SetupError, "the TLA\\+ parser loads Lim"):
            check_loaded(printed, tla_text.Spec(spec), self.tmp, allow_host=False)

    def test_mutation_outside_the_scratch_copy(self) -> None:
        other = write(self.tmp / "other" / "Victim.cfg", "SPECIFICATION Spec\n")

        def mutant(file: str) -> Ran:
            edit = {"old": "Spec", "new": "Evil", "file": file}
            return self.suite(strict=False, edit=lambda m: m["checks"][2].update(mutate=[edit]))
        for name in (str(other), "other/Victim.cfg", "../" + self.tmp.name + "/MC.cfg"):
            self.refused(mutant(name), "not a path", code=2)
        self.assertEqual(other.read_text(encoding="utf-8"), "SPECIFICATION Spec\n")
        link(self.tmp / "Link.cfg", other)
        self.refused(mutant("Link.cfg"), "is a link", code=2)

    def test_manifest_cannot_pick_a_jar_or_jvm_agent(self) -> None:
        self.refused(self.suite(strict=False, edit=lambda m: m.update(jar="evil.jar")),
                     "can run any program", code=2)
        self.refused(self.suite(strict=False, edit=lambda m: m.update(java_opts=["-XX:OnError=touch x"])),
                     "can run any program", code=2)


class DishonestTraces(TempDirCase):
    def replay(self, lines: Sequence[str], text: str = DOOR_SPEC, *extra: object, **cfg: object) -> Ran:
        write(self.tmp / "Door.tla", text)
        write(self.tmp / "trace.json", json.dumps({**DOOR_TRACE_CFG, **cfg}))
        t = write(self.tmp / "t.ndjson", "\n".join(lines) + "\n")
        r = run(TRACE, self.tmp / "trace.json", t, *map(str, extra))
        self.assertNoTraceback(r)
        return r

    @needs_community
    def test_action_the_next_state_relation_leaves_out(self) -> None:
        spec = DOOR_SPEC.replace("Next ==", "Teleport(p) == inside' = {p} /\\ UNCHANGED <<state, opens>>\n\n"
                                 "Next ==")
        r = self.replay([ev("Teleport", {"p": "ann"}, inside=["ann"])], spec)
        self.assertExit(r, 2)
        self.assertIn("Teleport", self.out(r))

    def test_invented_free_action(self) -> None:
        r = self.replay([ev("Enter", {"p": "ann"}, inside=["ann"])], DOOR_SPEC, free_budget=1,
                        free_actions=["state' = \"open\" /\\ UNCHANGED <<opens, inside>>"])
        self.assertExit(r, 2)
        self.assertIn("free_actions", self.out(r))

    @needs_community
    def test_invariant_hidden_in_a_constant(self) -> None:
        # Entering a closed door is refused, and must stay so when another invariant breaks.
        spec = DOOR_SPEC.replace("Next ==", "Stuck == opens = 0\nNext ==")
        steps = [ev("Open", state="open"), ev("Close", state="closed"), ev("Enter", {"p": "ann"})]
        self.assertExit(self.replay(steps, spec), 1)
        r = self.replay(steps, spec, constants={"People": '{"ann", "bob"} INVARIANT Stuck'})
        self.assertExit(r, 2)
        self.assertIn("INVARIANT", self.out(r))

    @needs_community
    def test_constant_that_replaces_a_definition(self) -> None:
        # A cfg can give any definition another value: a guard of the spec, or what compares it with a trace.
        spec = DOOR_SPEC.replace("Enter(p) ==\n    /\\ state = \"open\"",
                                 "Ajar == state = \"open\"\nEnter(p) ==\n    /\\ Ajar")
        steps = [ev("Enter", {"p": "ann"}, inside=["ann"])]
        self.assertExit(self.replay(steps, spec), 1)
        for name, value in (("Ajar", "TRUE"), ("MatchVars", "TRUE"), ("TraceIncomplete", "FALSE"),
                            ("Trace", "<<>>"), ("Enter", "1")):
            with self.subTest(name):
                r = self.replay(steps, spec, constants={**DOOR_TRACE_CFG["constants"], name: value})
                self.assertExit(r, 2)
                self.assertIn(f"{name}, which isn't a constant of the spec", self.out(r))

    def test_constant_that_brings_a_definition(self) -> None:
        for value in ('{"ann"} ndJsonDeserialize(f) == <<>>', '{"ann"}) Extra == (1', '{"ann"} ===='):
            with self.subTest(value):
                r = self.replay([ev("Open", state="open")], DOOR_SPEC, constants={"People": value})
                self.assertExit(r, 2)

    @needs_community
    def test_next_that_no_check_looked_at(self) -> None:
        spec = DOOR_SPEC.replace("Spec ==", "Slip(p) == p \\in People /\\ inside' = {p}\n"
                                 "    /\\ UNCHANGED <<state, opens>>\n"
                                 "Loose == Next \\/ \\E p \\in People : Slip(p)\nSpec ==")
        write(self.tmp / "MC.cfg", "SPECIFICATION Spec\nCONSTANT People = {a}\nCHECK_DEADLOCK FALSE\n")
        write(self.tmp / "checks.json", json.dumps({"spec": "Door.tla", "checks": [
            {"name": "main", "cfg": "MC.cfg"}]}))
        steps = [ev("Slip", {"p": "ann"}, inside=["ann"])]
        r = self.replay(steps, spec, next="Loose")
        self.assertExit(r, 2)
        self.assertIn("Loose", self.out(r))
        self.assertExit(self.replay([ev("Open", state="open")], spec, next="Next"), 0)

    def checked(self, cfg: str = "SPECIFICATION Spec\nCONSTANT People = {ann, bob}\n") -> None:
        write(self.tmp / "MC.cfg", cfg)
        write(self.tmp / "checks.json",
              json.dumps({"spec": "Door.tla", "checks": [{"name": "main", "cfg": "MC.cfg"}]}))

    def test_start_or_spec_that_no_check_looked_at(self) -> None:
        steps = [ev("Open", state="open")]
        self.checked()
        spec = DOOR_SPEC.replace("Spec == Init", "Init2 == state = \"closed\"\nSpec == Init2")
        self.assertIn("starts in Init", self.out(self.replay(steps, spec)))
        self.checked("INIT Init2\nNEXT Next\n")
        self.assertIn("starts in Init", self.out(self.replay(steps, spec)))
        write(self.tmp / "Loose.tla", DOOR_SPEC.replace("MODULE Door", "MODULE Loose"))
        r = self.replay(steps, spec="Loose.tla")
        self.assertExit(r, 2)
        self.assertIn("checks.json checks Door.tla", self.out(r))

    def test_constants_no_check_used(self) -> None:
        spec = DOOR_SPEC.replace("CONSTANT People", "CONSTANTS People, Fix, Max")
        for behavior in ("SPECIFICATION Spec", "INIT Init\nNEXT Next"):
            self.checked(f"{behavior}\nCONSTANTS People = {{ann, bob}}\nFix = TRUE\nMax = 3\n")
            r = self.replay([ev("Open", state="open")], spec, "--config-only",
                            constants={"People": '{"bob", "ann"}', "Fix": "FALSE", "Max": 3})
            # It fits, and says what differs. Without traces to read, --config-only needs no TLC.
            self.assertExit(r, 0)
            self.assertIn("another value than in checks.json: Fix = FALSE\n", r.stdout)

    def test_constants_a_cfg_can_only_point_at(self) -> None:
        spec = DOOR_SPEC.replace("CONSTANT People", "CONSTANTS People, Fix, Max").replace(
            "Next ==", "Few == [p \\in People |-> 3]\nNext ==")
        self.checked("SPECIFICATION Spec\nCONSTANTS People = {ann, bob}\nFix = TRUE\nMax <- Few\n")
        # The last one holds `Fix = TRUE`, which the checks have too.
        for value, other in (("[p  \\in People|->3]", False), ("[p \\in People |-> 9]", True),
                             ("CHOOSE n \\in {9} : Fix = TRUE", True)):
            with self.subTest(value):
                r = self.replay([ev("Open", state="open")], spec, "--config-only",
                                constants={"People": '{"bob", "ann"}', "Fix": "TRUE", "Max": value})
                self.assertExit(r, 0)
                self.assertEqual(f"than in checks.json: Max = {value}\n" in r.stdout, other)

    def test_command_in_the_trace_config(self) -> None:
        mark = (self.tmp / "ran").as_posix()
        cmd = f'IOExec(<<"touch", "{mark}">>).exitValue = 0'
        cfgs: list[Json] = [{"free_actions": [f"Open /\\ {cmd}"], "free_budget": 1},
                            {"constants": {"People": f'IF {cmd} THEN {{"ann"}} ELSE {{}}'}},
                            {"constants": {"People": f'{{IOExec(<<"touch", "{mark}">>)}}'}},
                            {"constants": {"People": f'LET IO == INSTANCE IOUtils IN {{IO!{cmd}}}'}},
                            {"constants": {"People": "{\"ann\"}\nINIT Other"}}]
        for cfg in cfgs:
            r = self.replay([ev("Open", state="open")], DOOR_SPEC, **cfg)
            self.assertExit(r, 2)
            self.assertFalse((self.tmp / "ran").exists())

    @needs_community
    def test_guard_that_sits_in_the_next_state_relation(self) -> None:
        spec = DOOR_SPEC.replace("Next == Open \\/", "Next == (opens < 1 /\\ Open) \\/")
        steps = [ev("Open", state="open"), ev("Close", state="closed"), ev("Open", state="open")]
        r = self.replay(steps, spec)
        self.assertExit(r, 1)
        self.assertIn("step 3 of 3", self.out(r))

    @needs_community
    def test_action_no_trace_shows(self) -> None:
        r = self.replay([ev("Open", state="open")], DOOR_SPEC)
        self.assertExit(r, 0)
        self.assertIn("No trace showed: Close, Enter", r.stdout)
        self.assertExit(self.replay([ev("Open", state="open")], DOOR_SPEC, "--all-actions"), 1)

    def test_trace_that_logs_no_variable(self) -> None:
        r = self.replay([ev("Open"), ev("Close")])
        self.assertExit(r, 2)
        self.assertIn("log no spec variable", r.stderr)

    def test_trace_of_another_format(self) -> None:
        r = self.replay(['{"auspex_trace": 2, "helper": "x", "name": "", "run": ""}', ev("Open")])
        self.assertExit(r, 2)
        self.assertIn("trace format 2", r.stderr)

    @needs_community
    def test_run_replays_only_what_the_command_logged(self) -> None:
        helper = support.ROOT / "skills" / "tlaplus-model" / "assets" / "trace" / "python" / "auspex_trace.py"
        write(self.tmp / "auspex_trace.py", helper.read_text(encoding="utf-8"))
        code = write(self.tmp / "door.py", "import sys\nfrom auspex_trace import new_trace, step\n"
                     "new_trace('no steps')\nnew_trace('a')\nstep('Open', {}, state='open')\n"
                     "step('Enter', {'p': 'ann'}, inside={'ann'})\nstep('Close')\n"
                     "sys.exit(len(sys.argv) - 1)\n")
        write(self.tmp / "Door.tla", DOOR_SPEC)
        cfg = write(self.tmp / "trace.json", json.dumps(DOOR_TRACE_CFG))
        r = run(TRACE, cfg, "--all-actions", "--json", "--save-traces", self.tmp / "kept",
                "--run", sys.executable, code)
        self.assertExit(r, 0)
        self.assertEqual(json.loads(r.stdout)["actions_seen"], ["Close", "Enter", "Open"])
        self.assertTrue((self.tmp / "kept" / "a.ndjson").is_file())
        self.assertExit(run(TRACE, cfg, "--run", sys.executable, code, "fail"), 1)

    def test_trace_written_by_hand(self) -> None:
        r = self.replay([ev("Open", state="open")], DOOR_SPEC, "--run", sys.executable, "-c", "pass")
        self.assertExit(r, 2)
        self.assertIn("--run", self.out(r))


if __name__ == "__main__":
    unittest.main()
