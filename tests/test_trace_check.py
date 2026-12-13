"""trace_check.py: trace.json and trace errors, the generated harness, and replay verdicts."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

import support
from support import DOOR_SPEC, DOOR_TRACE_CFG, TempDirCase, ev, needs_community, run, write

import trace_check as tch

TRACE_CHECK = support.TLA_SCRIPTS / "trace_check.py"
LEASE = support.ROOT / "examples" / "lease"

OK_TRACE = [ev("Open", state="open", opens=1), ev("Enter", {"p": "ann"}, inside=["ann"]),
            ev("Close", state="closed")]
# Close can't happen first: the door starts closed.
BAD_AT_1 = [ev("Close", state="closed"), ev("Open", state="open")]
# bob enters, but the code logs that only ann is inside.
BAD_AT_3 = [ev("Open", state="open", opens=1), ev("Enter", {"p": "ann"}, inside=["ann"]),
            ev("Enter", {"p": "bob"}, inside=["ann"])]


class Helpers(unittest.TestCase):
    def test_spec_variables(self):
        self.assertEqual(tch.spec_variables(DOOR_SPEC), ["state", "opens", "inside"])
        text = "VARIABLE x\nVARIABLES\n    a,  \\* first\n    b\n\nInit == TRUE\n"
        self.assertEqual(tch.spec_variables(text), ["x", "a", "b"])

    def test_spec_variables_of_the_lease_example(self):
        text = (LEASE / "formal" / "lease" / "Lease.tla").read_text(encoding="utf-8")
        self.assertIn("holder", tch.spec_variables(text))

    def test_action_params(self):
        self.assertEqual(tch.action_params(DOOR_SPEC, "Enter"), ["p"])
        self.assertEqual(tch.action_params(DOOR_SPEC, "Open"), [])
        with self.assertRaises(tch.SetupError):
            tch.action_params(DOOR_SPEC, "Ope")

    def test_trace_module_and_cfg(self):
        mod = tch.trace_module("Door", DOOR_SPEC, ["Enter", "Open"],
                               {"sets": ["inside"], "free_actions": ["Close"], "free_budget": 2})
        self.assertIn("EXTENDS Door, Json, IOUtils", mod)
        self.assertIn('Ev.action = "Enter" /\\ "p" \\in DOMAIN Ev.args /\\ Enter(Ev.args.p)', mod)
        self.assertIn("{Ev.vars.inside[i] : i \\in DOMAIN Ev.vars.inside}", mod)
        self.assertIn("f_ < 2", mod)
        cfg = tch.trace_cfg(DOOR_TRACE_CFG)
        self.assertIn('People = {"ann", "bob"}', cfg)
        self.assertIn("INVARIANT TraceIncomplete", cfg)

    def test_no_free_steps_without_free_actions(self):
        mod = tch.trace_module("Door", DOOR_SPEC, ["Open"], {"free_budget": 3})
        self.assertNotIn("f_ <", mod)


class SetupErrors(TempDirCase):
    """Problems with the inputs stop with exit 2 and a message, before TLC runs."""

    def setUp(self):
        super().setUp()
        self.dir = self.tmp / "formal dir"
        write(self.dir / "Door.tla", DOOR_SPEC)
        self.cfg = write(self.dir / "trace.json", json.dumps(DOOR_TRACE_CFG))

    def check(self, lines: list[str] | None, cfg: Path | None = None, needle: str = ""):
        trace = self.tmp / "run one.ndjson"
        if lines is not None:
            write(trace, "".join(line + "\n" for line in lines))
        r = run(TRACE_CHECK, cfg or self.cfg, trace)
        self.assertExit(r, 2)
        self.assertNoTraceback(r)
        self.assertIn(needle, r.stderr)
        return r

    def bad_cfg(self, content: str, needle: str):
        self.check(OK_TRACE, write(self.dir / "bad.json", content), needle)

    def test_config_missing(self):
        self.check(OK_TRACE, self.dir / "nope.json", "trace config not found")

    def test_config_not_json(self):
        self.bad_cfg("{spec: Door.tla}", "is not valid JSON")

    def test_config_without_spec(self):
        self.bad_cfg(json.dumps({"constants": {}}), "needs \"spec\"")

    def test_config_is_a_list(self):
        self.bad_cfg("[]", "needs \"spec\"")

    def test_config_spec_missing(self):
        r = self.check(OK_TRACE, write(self.dir / "bad.json", json.dumps({"spec": "Gone.tla"})))
        self.assertIn("spec not found", r.stderr)

    def test_config_bad_field_types(self):
        for cfg, needle in (({"constants": ["People"]}, "\"constants\" must map"),
                            ({"sets": "inside"}, "\"sets\" must be a list"),
                            ({"free_actions": [1]}, "\"free_actions\" must be a list"),
                            ({"free_budget": -1}, "\"free_budget\" must be")):
            with self.subTest(cfg):
                self.bad_cfg(json.dumps({**DOOR_TRACE_CFG, **cfg}), needle)

    def test_trace_missing(self):
        self.check(None, needle="trace not found")

    def test_empty_trace(self):
        self.check([], needle="has no steps")

    def test_blank_lines_only(self):
        self.check(["", "   "], needle="has no steps")

    def test_line_not_json(self):
        r = self.check([OK_TRACE[0], "{oops"], needle="not JSON")
        self.assertIn("run one.ndjson:2", r.stderr)

    def test_line_without_action(self):
        self.check([json.dumps({"args": {}})], needle="needs an \"action\" string")

    def test_args_not_an_object(self):
        self.check([json.dumps({"action": "Enter", "args": ["ann"]})], needle="\"args\" must be a JSON object")

    def test_unknown_action(self):
        r = self.check([OK_TRACE[0], ev("Knock")], needle="action Knock is not defined")
        self.assertIn("step 2", r.stderr)

    def test_unknown_variable(self):
        r = self.check([ev("Open", stat="open")], needle="stat is not a variable of the spec")
        self.assertIn("step 1 (Open)", r.stderr)

    def test_unknown_argument(self):
        self.check([ev("Open"), ev("Enter", {"who": "ann"})], needle="unknown: who")

    def test_missing_argument(self):
        self.check([ev("Open"), ev("Enter")], needle="missing: p")


@needs_community
class Replay(TempDirCase):
    def setUp(self):
        super().setUp()
        self.dir = self.tmp / "formal dir"
        write(self.dir / "Door.tla", DOOR_SPEC)
        self.cfg = write(self.dir / "trace.json", json.dumps(DOOR_TRACE_CFG))

    def trace(self, name: str, lines: list[str]) -> Path:
        return write(self.tmp / "traces" / name, "".join(line + "\n" for line in lines))

    def test_accepted_rejected_at_1_and_later(self):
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

    def test_all_accepted_exits_0_with_json(self):
        ok = self.trace("ok.ndjson", OK_TRACE)
        r = run(TRACE_CHECK, self.cfg, ok, "--json")
        self.assertExit(r, 0)
        doc = json.loads(r.stdout)
        self.assertEqual(doc, [{"trace": str(ok.resolve()), "result": "accepted", "steps": 3}])

    def test_keep_writes_the_harness(self):
        keep = self.tmp / "kept files"
        r = run(TRACE_CHECK, self.cfg, self.trace("first.ndjson", BAD_AT_1), "--keep", keep, "--json")
        self.assertExit(r, 1)
        doc = json.loads(r.stdout)[0]
        self.assertEqual((doc["result"], doc["first_refused"], doc["accepted_prefix"]), ("rejected", 1, 0))
        self.assertTrue((keep / "spec" / "Trace_Door.tla").is_file())
        self.assertTrue((keep / "spec" / "Trace_Door.cfg").is_file())

    def test_free_actions(self):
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

    def test_tlc_error_exits_2(self):
        # Without `vars` the generated harness doesn't parse.
        write(self.dir / "Door.tla", DOOR_SPEC.replace("vars == <<state, opens, inside>>", ""))
        r = run(TRACE_CHECK, self.cfg, self.trace("ok.ndjson", OK_TRACE))
        self.assertExit(r, 2)
        self.assertIn("[error   ] ok.ndjson: TLC exit", r.stdout)

    def test_lease_example(self):
        lf = LEASE / "formal" / "lease"
        r = run(TRACE_CHECK, lf / "trace.json", LEASE / "code" / "trace-ok.ndjson",
                LEASE / "code" / "trace-bug.ndjson")
        self.assertExit(r, 1)
        self.assertIn("[accepted] trace-ok.ndjson", r.stdout)
        self.assertIn("step 9 of 10", r.stdout)



class TraceHelper(TempDirCase):
    """auspex_trace.py: one file per test with AUSPEX_TRACE_DIR, or one file for everything."""

    def load(self):
        import importlib.util
        path = support.ROOT / "skills" / "tlaplus-model" / "assets" / "trace" / "python" / "auspex_trace.py"
        spec = importlib.util.spec_from_file_location("auspex_trace_under_test", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_new_trace_starts_one_file_per_test(self):
        import os
        from unittest import mock
        folder = self.tmp / "traces"
        with mock.patch.dict(os.environ, {"AUSPEX_TRACE_DIR": str(folder)}, clear=False):
            os.environ.pop("AUSPEX_TRACE", None)
            t = self.load()
            self.assertFalse(t.enabled())
            first = t.new_trace("tests/test_holds.py::test a")
            t.step("Hold", {"s": "s1"}, held={"s1"})
            t.new_trace("second")
            t.step("Open")
            t.new_trace("tests/test_holds.py::test a")  # a re-run starts the file again
        self.assertEqual(Path(first).name, "tests_test_holds.py_test_a.ndjson")
        self.assertEqual(sorted(p.name for p in folder.iterdir()),
                         ["second.ndjson", "tests_test_holds.py_test_a.ndjson"])
        self.assertEqual((folder / "tests_test_holds.py_test_a.ndjson").read_text(encoding="utf-8"), "")
        self.assertEqual(json.loads((folder / "second.ndjson").read_text(encoding="utf-8")),
                         {"action": "Open", "args": {}, "vars": {}})

    def test_single_file_and_off(self):
        import os
        from unittest import mock
        one = self.tmp / "run.ndjson"
        with mock.patch.dict(os.environ, {"AUSPEX_TRACE": str(one)}, clear=False):
            os.environ.pop("AUSPEX_TRACE_DIR", None)
            t = self.load()
            self.assertIsNone(t.new_trace("ignored"))
            t.step("Hold", {"s": "s2"}, held={"s2", "s1"})
        self.assertEqual(json.loads(one.read_text(encoding="utf-8"))["vars"], {"held": ["s1", "s2"]})
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUSPEX_TRACE", None)
            os.environ.pop("AUSPEX_TRACE_DIR", None)
            t = self.load()
            t.step("Hold")  # writes nothing, raises nothing
            self.assertFalse(t.enabled())

    def test_lease_example_copy_matches(self):
        a = support.ROOT / "skills" / "tlaplus-model" / "assets" / "trace" / "python" / "auspex_trace.py"
        b = LEASE / "code" / "auspex_trace.py"
        self.assertEqual(a.read_text(encoding="utf-8"), b.read_text(encoding="utf-8"))


@needs_community
class FoldersAndReasons(TempDirCase):
    def setUp(self):
        super().setUp()
        self.dir = self.tmp / "formal dir"
        write(self.dir / "Door.tla", DOOR_SPEC)
        self.cfg = write(self.dir / "trace.json", json.dumps(DOOR_TRACE_CFG))

    trace = Replay.trace

    def test_folder_of_traces(self):
        self.trace("a.ndjson", OK_TRACE)
        self.trace("b.ndjson", BAD_AT_3)
        r = run(TRACE_CHECK, self.cfg, self.tmp / "traces")
        self.assertExit(r, 1)
        self.assertIn("[accepted] a.ndjson", r.stdout)
        self.assertIn("[REJECTED] b.ndjson", r.stdout)

    def test_empty_folder_is_a_setup_error(self):
        (self.tmp / "empty").mkdir()
        r = run(TRACE_CHECK, self.cfg, self.tmp / "empty")
        self.assertExit(r, 2)
        self.assertIn("holds no .ndjson traces", r.stderr)

    def test_missing_community_modules_says_so(self):
        tools = self.tmp / "tools"
        tools.mkdir()
        import shutil
        # A copy, not a link: the jar's manifest can name CommunityModules-deps.jar next to it,
        # and Java resolves that from the link's target.
        shutil.copy(support.JAR, tools / "tla2tools.jar")
        r = run(TRACE_CHECK, self.cfg, self.trace("ok.ndjson", OK_TRACE),
                env_vars=support.env(AUSPEX_TOOLS=str(tools)))
        self.assertExit(r, 2)
        self.assertIn("CommunityModules-deps.jar is not in the tools dir", r.stdout)


if __name__ == "__main__":
    unittest.main()
