"""trace_check.py: trace.json and trace errors, the generated harness, and replay verdicts."""
from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import shutil
import subprocess
import types
import unittest
from pathlib import Path
from unittest import mock

import support
from support import DOOR_SPEC, DOOR_TRACE_CFG, TempDirCase, ev, needs_community, run, write, write_trace

import trace_check as tch
import trace_inputs as tin
from tla_cfg import fits_cfg
from tla_env import SetupError
from tla_text import Spec

TRACE_CHECK = support.TLA_SCRIPTS / "trace_check.py"
LEASE = support.ROOT / "examples" / "lease"

OK_TRACE = [ev("Open", state="open", opens=1), ev("Enter", {"p": "ann"}, inside=["ann"]),
            ev("Close", state="closed")]
# Close can't happen first: the door starts closed.
BAD_AT_1 = [ev("Close", state="closed"), ev("Open", state="open")]
# bob enters, but the code logs that only ann is inside.
BAD_AT_3 = [ev("Open", state="open", opens=1), ev("Enter", {"p": "ann"}, inside=["ann"]),
            ev("Enter", {"p": "bob"}, inside=["ann"])]


class SpecCase(TempDirCase):
    def spec(self, text: str = DOOR_SPEC, name: str = "Door") -> Spec:
        return Spec(write(self.tmp / f"{name}.tla", text))


class Helpers(SpecCase):
    def test_own_variables(self) -> None:
        self.assertEqual(self.spec().own_variables(), ["state", "opens", "inside"])
        text = "VARIABLE x\nVARIABLES\n    a,  \\* first\n    b\n\nInit == TRUE\n"
        self.assertEqual(self.spec(text).own_variables(), ["x", "a", "b"])
        self.assertIn("holder", Spec(LEASE / "formal" / "lease" / "Lease.tla").own_variables())
        top = self.spec("---- MODULE Top ----\nEXTENDS Door\n====\n", "Top")
        self.assertEqual(top.own_variables(), ["a", "b", "x"])

    def test_action_params(self) -> None:
        self.assertEqual(tin.action_params(self.spec(), "Enter"), ["p"])
        self.assertEqual(tin.action_params(self.spec(), "Open"), [])
        with self.assertRaises(SetupError):
            tin.action_params(self.spec(), "Ope")

    def test_trace_module_and_cfg(self) -> None:
        mod = tch.trace_module(self.spec(), ["Enter", "Open"],
                               tin.Config("Door.tla", sets=["inside"], free_actions=["Close"],
                                          free_budget=2))
        self.assertIn("EXTENDS Values_Door, Json, IOUtils", mod)
        self.assertIn('Ev.action = "Enter" /\\ "p" \\in DOMAIN Ev.args /\\ Enter(Ev.args.p)', mod)
        self.assertIn("{Ev.vars.inside[i] : i \\in DOMAIN Ev.vars.inside}", mod)
        self.assertIn("f_ < 2", mod)
        cfg = tch.trace_cfg(tin.Config(**DOOR_TRACE_CFG))
        self.assertIn('People = {"ann", "bob"}', cfg)
        self.assertIn("INVARIANT TraceIncomplete", cfg)

    def test_a_constant_no_cfg_can_hold_is_defined_in_a_module(self) -> None:
        cfg = tin.Config("Door.tla", constants={"None": "None", "Max": 3, "Trees": "{[up |-> None]}"})
        self.assertIn("EXTENDS Door,", tch.values_module(self.spec(), cfg))
        self.assertIn("\nConst_Trees == ({[up |-> None]})\n====", tch.values_module(self.spec(), cfg))
        self.assertIn("CONSTANTS\n    None = None\n    Max = 3\n    Trees <- Const_Trees\n",
                      tch.trace_cfg(cfg))

    def test_no_free_steps_without_free_actions(self) -> None:
        mod = tch.trace_module(self.spec(), ["Open"], tin.Config("Door.tla", free_budget=3))
        self.assertNotIn("f_ <", mod)


class SetupErrors(TempDirCase):
    """Problems with the inputs stop with exit 2 and a message, before TLC runs."""

    def setUp(self) -> None:
        super().setUp()
        self.dir = self.tmp / "formal dir"
        write(self.dir / "Door.tla", DOOR_SPEC)
        self.cfg = write(self.dir / "trace.json", json.dumps(DOOR_TRACE_CFG))

    def check(self, lines: list[str] | None, cfg: Path | None = None,
              needle: str = "") -> subprocess.CompletedProcess[str]:
        trace = self.tmp / "run one.ndjson"
        if lines is not None:
            write_trace(trace, lines)
        r = run(TRACE_CHECK, cfg or self.cfg, trace)
        self.assertExit(r, 2)
        self.assertNoTraceback(r)
        self.assertIn(needle, r.stderr)
        return r

    def bad_cfg(self, content: str, needle: str) -> None:
        self.check(OK_TRACE, write(self.dir / "bad.json", content), needle)

    def test_config_missing(self) -> None:
        self.check(OK_TRACE, self.dir / "nope.json", "trace config not found")

    def test_config_not_json(self) -> None:
        self.bad_cfg("{spec: Door.tla}", "is not valid JSON")

    def test_config_without_spec(self) -> None:
        self.bad_cfg(json.dumps({"constants": {}}), "needs \"spec\"")

    def test_config_is_a_list(self) -> None:
        self.bad_cfg("[]", "needs \"spec\"")

    def test_config_spec_missing(self) -> None:
        r = self.check(OK_TRACE, write(self.dir / "bad.json", json.dumps({"spec": "Gone.tla"})))
        self.assertIn("spec not found", r.stderr)

    def test_config_bad_field_types(self) -> None:
        for cfg, needle in (({"constants": ["People"]}, "\"constants\" must map"),
                            ({"sets": "inside"}, "\"sets\" must be a list"),
                            ({"free_actions": [1]}, "\"free_actions\" must be a list"),
                            ({"free_budget": -1}, "\"free_budget\" must be")):
            with self.subTest(cfg):
                self.bad_cfg(json.dumps({**DOOR_TRACE_CFG, **cfg}), needle)

    def test_sets_have_to_be_variables_of_the_spec(self) -> None:
        self.bad_cfg(json.dumps({**DOOR_TRACE_CFG, "sets": ["insde"]}), "insde, which isn't a variable")

    def test_trace_missing(self) -> None:
        self.check(None, needle="trace not found")

    def test_empty_trace(self) -> None:
        self.check([], needle="has no steps")

    def test_blank_lines_only(self) -> None:
        self.check(["", "   "], needle="has no steps")

    def test_line_not_json(self) -> None:
        r = self.check([OK_TRACE[0], "{oops"], needle="not JSON")
        self.assertIn("run one.ndjson:2", r.stderr)

    def test_line_without_action(self) -> None:
        self.check([json.dumps({"args": {}})], needle="needs an \"action\" string")

    def test_args_not_an_object(self) -> None:
        self.check([json.dumps({"action": "Enter", "args": ["ann"]})],
                   needle="\"args\" must be a JSON object")

    def test_unknown_action(self) -> None:
        r = self.check([OK_TRACE[0], ev("Knock")], needle="action Knock is not defined")
        self.assertIn("step 2", r.stderr)

    def test_unknown_variable(self) -> None:
        r = self.check([ev("Open", stat="open")], needle="stat is not a variable of the spec")
        self.assertIn("step 1 (Open)", r.stderr)

    def test_unknown_argument(self) -> None:
        self.check([ev("Open"), ev("Enter", {"who": "ann"})], needle="unknown: who")

    def test_missing_argument(self) -> None:
        self.check([ev("Open"), ev("Enter")], needle="missing: p")


class DoorCase(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.dir = self.tmp / "formal dir"
        write(self.dir / "Door.tla", DOOR_SPEC)
        self.cfg = write(self.dir / "trace.json", json.dumps(DOOR_TRACE_CFG))

    def trace(self, name: str, lines: list[str]) -> Path:
        return write_trace(self.tmp / "traces" / name, lines)


@needs_community
class Replay(DoorCase):
    def test_accepted_rejected_at_1_and_later(self) -> None:
        ok = self.trace("ok run.ndjson", OK_TRACE)
        first = self.trace("first.ndjson", BAD_AT_1)
        third = self.trace("third.ndjson", BAD_AT_3)
        r = run(TRACE_CHECK, self.cfg, ok, first, third)
        self.assertExit(r, 1)
        self.assertNoTraceback(r)
        out = r.stdout
        self.assertIn("[accepted] ok run.ndjson: all 3 steps are legal behavior of the spec", out)
        self.assertIn("[REJECTED] first.ndjson: step 1 of 2 is not allowed by the spec", out)
        self.assertIn("[REJECTED] third.ndjson: step 3 of 3 is not allowed by the spec", out)
        self.assertIn('Enter args={"p": "bob"}', out)
        # A rejection at step 1 has no earlier state to show; a later one does.
        before_first = out.split("first.ndjson")[1].split("third.ndjson")[0]
        self.assertNotIn("How the spec got there", before_first)
        later = out.split("third.ndjson")[1]
        self.assertIn("How the spec got there", later)
        self.assertIn("Enter(ann), logged step 2", later)

    def test_all_accepted_exits_0_with_json(self) -> None:
        ok = self.trace("ok.ndjson", OK_TRACE)
        r = run(TRACE_CHECK, self.cfg, ok, "--json")
        self.assertExit(r, 0)
        doc = json.loads(r.stdout)
        self.assertEqual((doc["format"], doc["ok"], doc["actions_never_seen"]), (1, True, []))
        self.assertEqual(doc["results"], [{"trace": str(ok.resolve()), "result": "accepted", "steps": 3}])

    def test_keep_writes_the_harness(self) -> None:
        keep = self.tmp / "kept files"
        r = run(TRACE_CHECK, self.cfg, self.trace("first.ndjson", BAD_AT_1), "--keep", keep, "--json")
        self.assertExit(r, 1)
        doc = json.loads(r.stdout)["results"][0]
        self.assertEqual((doc["result"], doc["first_refused"], doc["accepted_prefix"]), ("rejected", 1, 0))
        self.assertTrue((keep / "spec" / "Trace_Door.tla").is_file())
        self.assertTrue((keep / "spec" / "Trace_Door.cfg").is_file())

    def test_keep_folder_next_to_the_spec_is_not_copied_into_itself(self) -> None:
        trace = self.trace("ok.ndjson", OK_TRACE)
        for _ in range(2):  # the second time the folder is already there
            r = run(TRACE_CHECK, self.cfg, trace, "--keep", self.dir / "kept")
            self.assertExit(r, 0)
        self.assertFalse((self.dir / "kept" / "spec" / "kept").exists())

    def test_a_line_may_leave_out_args_and_vars(self) -> None:
        lines = ['{"action": "Open"}', ev("Close", state="closed")]
        self.assertExit(run(TRACE_CHECK, self.cfg, self.trace("bare.ndjson", lines)), 0)

    def test_free_actions(self) -> None:
        # The code never logs Close, so a second Open needs one unlogged step between.
        lines = [ev("Open", state="open", opens=1), ev("Open", state="open", opens=2)]
        trace = self.trace("free.ndjson", lines)
        free = write(self.dir / "free.json", json.dumps({**DOOR_TRACE_CFG, "free_actions": ["Close"]}))
        self.assertExit(run(TRACE_CHECK, free, trace), 0)
        none = write(self.dir / "none.json", json.dumps(
            {**DOOR_TRACE_CFG, "free_actions": ["Close"], "free_budget": 0}))
        r = run(TRACE_CHECK, none, trace)
        self.assertExit(r, 1)
        self.assertIn("step 2 of 2", r.stdout)

    def test_constants_that_are_records_and_functions(self) -> None:
        # Each shape a door can start in: by whom, and how often it was opened by each person.
        text = DOOR_SPEC.replace("CONSTANT People", "CONSTANTS People, None, Shapes")
        write(self.dir / "Door.tla", text.replace(
            "Init == state = \"closed\" /\\ opens = 0",
            "Init == state = \"closed\" /\\ \\E s \\in Shapes : s.by = None /\\ opens = s.opens[\"ann\"]"))
        trace = self.trace("shaped.ndjson", [ev("Open", state="open", opens=5)])

        def replay(none: str, shapes: str) -> subprocess.CompletedProcess[str]:
            constants = {**DOOR_TRACE_CFG["constants"], "None": none, "Shapes": shapes}
            return run(TRACE_CHECK, write(self.dir / "shaped.json", json.dumps(
                {**DOOR_TRACE_CFG, "constants": constants})), trace)

        for none in ("None", "\"none\""):  # a model value has to stay one
            with self.subTest(none):
                self.assertExit(replay(none, "{[by |-> None, opens |-> [p \\in People |-> 4]]}"), 0)
                r = replay(none, "{[by |-> None, opens |-> [p \\in People |-> n]] : n \\in {0, 5}}")
                self.assertExit(r, 1)
                self.assertIn("step 1 of 1", r.stdout)
        r = replay("None", "{[by |-> nobody, opens |-> <<>>]}")
        self.assertExit(r, 2)
        self.assertIn("Unknown operator: `nobody'", r.stderr)
        r = replay("None", "{[by |-> ]}")
        self.assertExit(r, 2)
        self.assertIn("Encountered \"]\"", r.stderr)
        r = replay("None", "{[by |-> state]}")
        self.assertExit(r, 2)
        self.assertIn("substitutes constant Shapes with non-constant", r.stdout)

    def test_an_infinite_set_may_be_cut(self) -> None:
        write(self.dir / "Door.tla", DOOR_SPEC.replace("opens' = opens + 1", "opens' \\in Nat"))
        trace = self.trace("nat.ndjson", [ev("Open", state="open", opens=4)])
        for value, code in (("0..4", 0), ("{0, 1, 2, 3}", 1)):
            cfg = write(self.dir / "nat.json", json.dumps(
                {**DOOR_TRACE_CFG, "constants": {**DOOR_TRACE_CFG["constants"], "Nat": value}}))
            self.assertExit(run(TRACE_CHECK, cfg, trace), code)

    def test_tlc_error_exits_2(self) -> None:
        lost = DOOR_SPEC.replace("vars == <<state, opens, inside>>", "")
        write(self.dir / "Door.tla", lost)
        r = run(TRACE_CHECK, self.cfg, self.trace("ok.ndjson", OK_TRACE))
        self.assertExit(r, 2)
        self.assertIn("Unknown operator: `vars'", r.stderr)
        # This one parses, but the generated harness doesn't without `vars`.
        write(self.dir / "Door.tla", lost.replace("[Next]_vars", "[Next]_<<state, opens, inside>>"))
        r = run(TRACE_CHECK, self.cfg, self.trace("ok.ndjson", OK_TRACE))
        self.assertExit(r, 2)
        self.assertIn("[error   ] ok.ndjson: TLC exit", r.stdout)

    def test_lease_example(self) -> None:
        lf = LEASE / "formal" / "lease"
        r = run(TRACE_CHECK, lf / "trace.json", LEASE / "code" / "trace-ok.ndjson",
                LEASE / "code" / "trace-bug.ndjson")
        self.assertExit(r, 1)
        self.assertIn("[accepted] trace-ok.ndjson", r.stdout)
        self.assertIn("step 9 of 10", r.stdout)



class FakeReplay(tch.Replay):
    """A spec that allows the first `legal` steps of any trace. `breaks_at` makes TLC stop there."""

    def __init__(self, scratch: Path, legal: int, breaks_at: int | None = None) -> None:
        super().__init__(scratch, "Trace_Door", Spec(write(scratch / "Door.tla", DOOR_SPEC)), scratch)
        self.legal, self.breaks_at = legal, breaks_at
        self.asked: list[int] = []

    def allows(self, events: list[tin.Event], name: str) -> bool:
        self.asked.append(len(events))
        if len(events) == self.breaks_at:
            raise tch.ReplayError(75, write(self.scratch / name / "tlc.log", "Error: it stopped\n"))
        write(self.scratch / "before" / "tlc.log", "")
        return len(events) <= self.legal


class Search(SpecCase):
    """Finding the first refused step."""

    def verdict(self, steps: int, legal: int, breaks_at: int | None = None) -> tch.Verdict:
        events = [tin.Event("Open", vars={"opens": i}) for i in range(1, steps + 1)]
        return FakeReplay(self.tmp, legal, breaks_at).check(Path("t.ndjson"), events)

    def test_every_position(self) -> None:
        for steps in range(1, 8):
            for legal in range(steps):
                with self.subTest(steps=steps, legal=legal):
                    v = self.verdict(steps, legal)
                    self.assertEqual((v.result, v.accepted_prefix, v.steps), ("rejected", legal, steps))
                    self.assertEqual(v.event, tin.Event("Open", vars={"opens": legal + 1}))
                    self.assertEqual(v.as_json()["first_refused"], legal + 1)

    def test_accepted(self) -> None:
        v = self.verdict(5, 5)
        self.assertEqual(v.as_json(), {"trace": "t.ndjson", "result": "accepted", "steps": 5})

    def test_an_error_is_neither_accepted_nor_rejected(self) -> None:
        for breaks_at in (5, 2):  # on the whole trace, and halfway through the search
            v = self.verdict(5, 1, breaks_at)
            self.assertEqual(v.result, "error")
            self.assertEqual((v.as_json()["exit"], v.as_json()["reason"]), (75, "Error: it stopped"))

    def test_exit_codes(self) -> None:
        cfg = write(self.tmp / "formal" / "trace.json", json.dumps(DOOR_TRACE_CFG))
        write(self.tmp / "formal" / "Door.tla", DOOR_SPEC)
        trace = write_trace(self.tmp / "t.ndjson", OK_TRACE)
        good = tch.Verdict(trace, 1)
        bad = tch.Verdict(trace, 1, 0, tin.Event("Open"))
        broken = tch.Verdict(trace, 1, error=tch.ReplayError(1, self.tmp / "none.log"))
        args = argparse.Namespace(config=cfg, traces=[trace], keep=None, json=True, run=None,
                                  allow_host_access=False, all_actions=False, config_only=False,
                                  save_traces=None)
        for verdicts, want in (([good], 0), ([good, bad], 1), ([bad, broken], 2), ([good, broken], 2)):
            with mock.patch.object(tch, "replay_all", return_value=verdicts), \
                    mock.patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(tch.run(args), want)

    def test_tlc_exit_codes(self) -> None:
        write(self.tmp / "x" / "tlc.log", "Error: Invariant TraceIncomplete is violated.\n")
        for code, want in ((12, True), (0, False)):
            with mock.patch.object(subprocess, "run", return_value=mock.Mock(returncode=code)):
                self.assertIs(tch.Replay(self.tmp, "T", self.spec(), self.tmp).allows([], "x"), want)
        # The same exit code for another invariant says nothing about the trace.
        write(self.tmp / "x" / "tlc.log", "Error: Invariant Other is violated.\n")
        with mock.patch.object(subprocess, "run", return_value=mock.Mock(
                returncode=12, stdout="", stderr="")), \
                self.assertRaises(tch.ReplayError):
            tch.Replay(self.tmp, "T", self.spec(), self.tmp).allows([], "x")
        (self.tmp / "x" / "tlc.log").unlink()
        for code in (1, 2, 10, 11, 13, 75, 150, 255):
            failed = mock.Mock(returncode=code, stdout="Error: bad", stderr="")
            with mock.patch.object(subprocess, "run", return_value=failed), \
                    self.assertRaises(tch.ReplayError) as e:
                tch.Replay(self.tmp, "T", self.spec(), self.tmp).allows([], "x")
            self.assertEqual(e.exception.code, code)
            self.assertIn("Error: bad", e.exception.reason)

    def test_error_reasons(self) -> None:
        for text, want in (("", "TLC wrote nothing"),
                           ("Cannot find source file for module Json", "CommunityModules-deps.jar"),
                           ("x\nUnknown operator: `Foo'", "Unknown operator"),
                           ("starting\nall quiet\n\n", "all quiet")):
            log = write(self.tmp / "log" / "tlc.log", text)
            self.assertIn(want, tch.error_reason(log))


class Inputs(TempDirCase):
    def test_config_defaults(self) -> None:
        for given, budget in (({}, 0), ({"free_actions": ["Close"]}, 1),
                              ({"free_actions": ["Close"], "free_budget": 4}, 4)):
            cfg = tin.load_config(write(self.tmp / "t.json", json.dumps({"spec": "D.tla", **given})))
            self.assertEqual(cfg.free_budget, budget)
        with self.assertRaises(SetupError):
            tin.load_config(write(self.tmp / "t.json", '{"spec": ""}'))

    def test_find_traces(self) -> None:
        a, b = (write(self.tmp / "runs" / name, "") for name in ("a.ndjson", "b.ndjson"))
        write(self.tmp / "runs" / "notes.txt", "")
        self.assertEqual(tin.find_traces([self.tmp / "runs", a]), [a.resolve(), b.resolve(), a.resolve()])
        (self.tmp / "empty").mkdir()
        with self.assertRaises(SetupError):
            tin.find_traces([self.tmp / "empty"])

    def test_a_line_has_to_be_an_object(self) -> None:
        with self.assertRaises(SetupError):
            tin.read_trace(write(self.tmp / "t.ndjson", '["Open"]\n'))

    def test_what_is_printed_for_each_verdict(self) -> None:
        step = tin.Event("Enter", {"p": "bob"})
        error = tch.ReplayError(75, write(self.tmp / "tlc.log", "Error: stopped"))
        cases = [
            (tch.Verdict(Path("a.ndjson"), 3),
             ["[accepted] a.ndjson: all 3 steps are legal behavior of the spec"]),
            (tch.Verdict(Path("b.ndjson"), 3, 0, step),
             ["[REJECTED] b.ndjson: step 1 of 3 is not allowed by the spec",
              '           Enter args={"p": "bob"} vars={}']),
            (tch.Verdict(Path("c.ndjson"), 3, error=error),
             ["[error   ] c.ndjson: TLC exit 75; see a rerun with --keep DIR", "           Error: stopped"])]
        for verdict, want in cases:
            with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
                tch.print_verdict(verdict, kept=False)
            self.assertEqual(out.getvalue().splitlines(), want)
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            tch.print_verdict(tch.Verdict(Path("d"), 3, 1, step, "| row |"), kept=True)
            tch.print_verdict(cases[2][0], kept=True)
        self.assertIn("How the spec got there", out.getvalue())
        self.assertIn(str(error.log), out.getvalue())
        self.assertEqual(tch.Verdict(Path("d"), 3, 1, step, "| row |").as_json()["state_before"], "| row |")
        self.assertNotIn("state_before", cases[1][0].as_json())


class Names(SpecCase):
    def test_check_event(self) -> None:
        ok = tin.Event("Enter", {"p": "ann"}, {"inside": []})
        spec = self.spec()
        self.assertIsNone(tin.check_event(ok, spec, ["Enter"]))
        self.assertIn("isn't part of the next-state relation", tin.check_event(ok, spec, ["Open"]) or "")
        for event, needle in ((tin.Event("Enter"), "missing: p"),
                              (tin.Event("Enter", {"p": 1, "q": 2}), "unknown: q"),
                              (tin.Event("Enter", {"p": 1}, {"outside": 1}), "outside is not a variable")):
            self.assertIn(needle, tin.check_event(event, spec, ["Enter"]) or "")

    def test_generated_match_uses_the_logged_values(self) -> None:
        self.assertEqual(tch.match_variable("x", is_set=False),
                         "    /\\ (\"x\" \\in DOMAIN Ev.vars => x' = Ev.vars.x)")
        self.assertIn("{Ev.vars.x[i]", tch.match_variable("x", is_set=True))
        self.assertEqual(tch.match_action(self.spec(), "Open"), "    \\/ Ev.action = \"Open\" /\\ Open")
        self.assertEqual(
            tch.match_action(self.spec(), "Enter"),
            "    \\/ Ev.action = \"Enter\" /\\ \"p\" \\in DOMAIN Ev.args /\\ Enter(Ev.args.p)")

    def test_no_free_steps_with_a_budget_of_zero(self) -> None:
        cfg = tin.Config("Door.tla", free_actions=["Close"], free_budget=0)
        self.assertNotIn("f_ <", tch.trace_module(self.spec(), ["Open"], cfg))

    def test_constants(self) -> None:
        good: dict[str, object] = {"N": 3, "P": "{1}"}
        self.assertEqual(tin.read_constants(good, Path("t")), good)
        bad_ones: list[object] = [[], {"N": True}, {"N": 1.5}, {"N": [1]}, {"N": "1\nINIT Other"},
                                  {"N = 1 M": 2}, {"N": "1) Next2 == (2"}, {"N": "<<1"}]
        for bad in bad_ones:
            with self.assertRaises(SetupError):
                tin.read_constants(bad, Path("t"))

    def test_which_values_a_cfg_can_hold(self) -> None:
        for value in ("3", "\"a, b\"", "TRUE", "None", "{}", "{ {a, b}, {\"[\"} }"):
            self.assertTrue(fits_cfg(value), value)
        for value in ("-1", "1..3", "<<>>", "[a |-> 1]", "{[a |-> 1]}", "{1} \\cup {2}", "[p \\in P |-> 1]",
                      "1 2", ""):
            self.assertFalse(fits_cfg(value), value)

    def test_budget(self) -> None:
        self.assertEqual([tin.read_budget(x, Path("t")) for x in (0, 3, " 2 ")], [0, 3, 2])
        for bad in (-1, True, "x", 1.5, None):
            with self.assertRaises(SetupError):
                tin.read_budget(bad, Path("t"))

    def test_relabel_counts_logged_steps(self) -> None:
        events = [tin.Event("Open"), tin.Event("Enter", {"p": "ann"})]
        table = "\n".join(["| # | Action | Changed |", "|---|---|---|",
                           "| 1 | `Init` | l_ = 1; f_ = 0; x = 0 |",
                           "| 2 | `TraceNext` | l_ = 2; x = 1 |", "| 3 | `TraceNext` | f_ = 1 |",
                           "| 4 | `TraceNext` | l_ = 3; f_ = 0 |"])
        self.assertEqual(tch.relabel(table, events, {"Enter": ["p"]}).splitlines()[2:], [
            "| 1 | start | x = 0 |", "| 2 | Open(), logged step 1 | x = 1 |",
            "| 3 | unlogged spec step | (nothing) |", "| 4 | Enter(ann), logged step 2 | (nothing) |"])
        self.assertEqual(tch.relabel("no table", events), "no table")


class TraceHelper(TempDirCase):
    """auspex_trace.py: one file per test with AUSPEX_TRACE_DIR, or one file for everything."""

    def load(self) -> types.ModuleType:
        path = support.ROOT / "skills" / "tlaplus-model" / "assets" / "trace" / "python" / "auspex_trace.py"
        spec = importlib.util.spec_from_file_location("auspex_trace_under_test", path)
        assert spec
        assert spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_new_trace_starts_one_file_per_test(self) -> None:
        folder = self.tmp / "traces"
        with mock.patch.dict(os.environ, {"AUSPEX_TRACE_DIR": str(folder)}, clear=False):
            os.environ.pop("AUSPEX_TRACE", None)
            t = self.load()
            self.assertFalse(t.enabled())
            first = t.new_trace("tests/test_holds.py::test a")
            t.step("Hold", {"s": "s1"}, held={"s1"})
            t.new_trace("second")
            t.step("Open")
            t.new_trace("tests/test_holds.py::test a")  # the same name again must not erase the first
        self.assertEqual(Path(first).name, "tests_test_holds.py_test_a.ndjson")
        test_a = "tests_test_holds.py_test_a"
        self.assertEqual(sorted(p.name for p in folder.iterdir()),
                         ["second.ndjson", f"{test_a}-2.ndjson", f"{test_a}.ndjson"])
        head, only = map(json.loads, (folder / "second.ndjson").read_text(encoding="utf-8").splitlines())
        self.assertEqual((head["auspex_trace"], head["name"]), (1, "second"))
        self.assertEqual(only, {"action": "Open", "args": {}, "vars": {}})

    def test_single_file_and_off(self) -> None:
        one = self.tmp / "run.ndjson"
        with mock.patch.dict(os.environ, {"AUSPEX_TRACE": str(one)}, clear=False):
            os.environ.pop("AUSPEX_TRACE_DIR", None)
            t = self.load()
            self.assertIsNone(t.new_trace("ignored"))
            t.step("Hold", {"s": "s2"}, held={"s2", "s1"})
        only = json.loads(one.read_text(encoding="utf-8").splitlines()[1])
        self.assertEqual(only["vars"], {"held": ["s1", "s2"]})
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUSPEX_TRACE", None)
            os.environ.pop("AUSPEX_TRACE_DIR", None)
            t = self.load()
            t.step("Hold")  # writes nothing, raises nothing
            self.assertFalse(t.enabled())

    def test_the_lease_code_still_writes_the_shipped_traces(self) -> None:
        for name, extra in (("trace-ok.ndjson", {}), ("trace-bug.ndjson", {"LEASE_SKIP_FENCING": "1"})):
            fresh = self.tmp / name
            r = run(LEASE / "code" / "scenario.py", env_vars=support.env(AUSPEX_TRACE=str(fresh), **extra))
            self.assertExit(r, 0)
            self.assertEqual(fresh.read_text(encoding="utf-8"),
                             (LEASE / "code" / name).read_text(encoding="utf-8"), name)

    def test_what_the_helper_cannot_write(self) -> None:
        with mock.patch.dict(os.environ, {"AUSPEX_TRACE": str(self.tmp / "t.ndjson")}), \
                self.assertRaises(TypeError):
            self.load().step("Hold", {"s": object()})

    def test_lease_example_copy_matches(self) -> None:
        a = support.ROOT / "skills" / "tlaplus-model" / "assets" / "trace" / "python" / "auspex_trace.py"
        b = LEASE / "code" / "auspex_trace.py"
        self.assertEqual(a.read_text(encoding="utf-8"), b.read_text(encoding="utf-8"))


@needs_community
class FoldersAndReasons(DoorCase):
    def test_folder_of_traces(self) -> None:
        self.trace("a.ndjson", OK_TRACE)
        self.trace("b.ndjson", BAD_AT_3)
        r = run(TRACE_CHECK, self.cfg, self.tmp / "traces")
        self.assertExit(r, 1)
        self.assertIn("[accepted] a.ndjson", r.stdout)
        self.assertIn("[REJECTED] b.ndjson", r.stdout)

    def test_empty_folder_is_a_setup_error(self) -> None:
        (self.tmp / "empty").mkdir()
        r = run(TRACE_CHECK, self.cfg, self.tmp / "empty")
        self.assertExit(r, 2)
        self.assertIn("holds no .ndjson traces", r.stderr)

    def test_missing_community_modules_says_so(self) -> None:
        tools = self.tmp / "tools"
        tools.mkdir()
        # A copy, not a link: the jar's manifest can name CommunityModules-deps.jar next to it,
        # and Java resolves that from the link's target.
        shutil.copy(support.JAR, tools / "tla2tools.jar")
        r = run(TRACE_CHECK, self.cfg, self.trace("ok.ndjson", OK_TRACE),
                env_vars=support.env(AUSPEX_TOOLS=str(tools)))
        self.assertExit(r, 2)
        self.assertIn("CommunityModules-deps.jar is not in the tools dir", r.stdout)


if __name__ == "__main__":
    unittest.main()
