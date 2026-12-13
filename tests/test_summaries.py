"""tlc_summarize.py and parse_tlc_trace.py on hand-written TLC output."""
from __future__ import annotations

import json
import unittest

import support
from support import TempDirCase, run, write

import parse_tlc_trace as ptt
import tlc_summarize as ts

SUMMARIZE = support.TLA_SCRIPTS / "tlc_summarize.py"
PARSE = support.TLA_SCRIPTS / "parse_tlc_trace.py"

PASS_LOG = """TLC2 Version 2.19
Model checking completed. No error has been found.
  Estimates of the probability that TLC did not check all reachable states
7 states generated, 4 distinct states found, 0 states left on queue.
The depth of the complete state graph search is 4.
Finished in 01s at (2026-12-12 10:00:00)
"""

SAFETY_LOG = """TLC2 Version 2.19
Error: Invariant NoLostUpdate is violated.
Error: The behavior up to this point is:
State 1: <Initial predicate>
/\\ pc = (p1 :> "Read" @@ p2 :> "Read")
/\\ count = 0

State 2: <Read line 12, col 5 to line 15, col 20 of module Lost>
/\\ pc = (p1 :> "Write" @@ p2 :> "Read")
/\\ count = 0

State 3: <Write line 17, col 5 to line 20, col 20 of module Lost>
/\\ pc = (p1 :> "Done" @@ p2 :> "Read")
/\\ count = 1

9 states generated, 6 distinct states found, 2 states left on queue.
The depth of the complete state graph search is 3.
"""

CONFIG_LOG = """TLC2 Version 2.19
Error: The invariant Nope specified in the configuration file
is not defined in the specification.
Finished in 00s at (2026-12-12 23:30:40)
"""

ASSUME_LOG = """TLC2 Version 2.19
Error: Assumption line 5, col 8 to line 5, col 12 of module Act is false.
Finished in 00s
"""

EVAL_LOG = """TLC2 Version 2.19
Error: Attempted to apply the operator overridden by the Java method
but it produced the following error:
Cannot cast tlc2.value.impl.StringValue to tlc2.value.impl.IntValue
	at tlc2.module.Integers.Plus(Integers.java:120)
While working on the initial state:
x = 0
"""

PARSE_LOG = """***Parse Error***
Was expecting "==== or more Module body"
Encountered "Beginning of definition" at line 3, column 1 in module Broken
*** Errors: 1
"""

LIVENESS_LOG = """Error: Temporal properties Reaches and Also were violated.

Error: The following behavior constitutes a counter-example:

State 1: <Initial predicate>
x = 0

State 2: <Next line 5, col 9 to line 5, col 27 of module Live>
x = 1

State 3: Stuttering
3 states generated, 3 distinct states found, 0 states left on queue.
"""


class Classify(unittest.TestCase):
    def test_each_kind(self):
        for text, want in ((PASS_LOG, "pass"), (SAFETY_LOG, "safety"), (CONFIG_LOG, "config_error"),
                           (ASSUME_LOG, "assumption"), (EVAL_LOG, "eval_error"), (PARSE_LOG, "parse_error"),
                           (LIVENESS_LOG, "liveness"), ("Error: Deadlock reached.", "deadlock"),
                           ("[tlc_check] TIMEOUT after 5s", "timeout"), ("", "error")):
            self.assertEqual(ts.classify(text), want, text[:40])

    def test_violated(self):
        self.assertEqual(ts.violated(LIVENESS_LOG), ["Reaches", "Also"])
        self.assertEqual(ts.violated(SAFETY_LOG), ["NoLostUpdate"])


class SummarizeLog(unittest.TestCase):
    def test_safety_diffs_functions_by_key(self):
        out = ts.summarize_log(SAFETY_LOG, 20, 100, set())
        self.assertIn("Result: invariant violated: NoLostUpdate", out)
        self.assertIn("States: 6 distinct, depth 3", out)
        self.assertIn("| 2 | `Read` | pc[p1] = \"Write\" |", out)
        self.assertIn("pc[p1] = \"Done\"; count = 1", out)
        self.assertIn("The last state breaks NoLostUpdate.", out)

    def test_hide(self):
        out = ts.summarize_log(SAFETY_LOG, 20, 100, {"pc"})
        self.assertNotIn("pc", out.split("| # |")[1])

    def test_config_error_is_not_called_an_evaluation_error(self):
        out = ts.summarize_log(CONFIG_LOG, 20, 100, set())
        self.assertIn("Result: the cfg is wrong", out)
        self.assertIn("is not defined in the specification.", out)
        self.assertNotIn("evaluation error", out)

    def test_assumption_has_no_counterexample_line(self):
        out = ts.summarize_log(ASSUME_LOG, 20, 100, set())
        self.assertIn("Result: an ASSUME is false", out)
        self.assertIn("Assumption line 5", out)
        self.assertNotIn("No counterexample found", out)

    def test_eval_error_drops_stack_traces(self):
        out = ts.summarize_log(EVAL_LOG, 20, 100, set())
        self.assertIn("An evaluation error isn't a property failure", out)
        self.assertIn("Cannot cast", out)
        self.assertNotIn("Integers.java", out)

    def test_liveness_stuttering(self):
        out = ts.summarize_log(LIVENESS_LOG, 20, 100, set())
        self.assertIn("temporal property violated: Reaches, Also", out)
        self.assertIn("stuttering", out)

    def test_long_trace_is_cut(self):
        states = "".join(f"State {i}: <Step line 1, col 1 to line 1, col 2 of module M>\nx = {i}\n\n"
                         for i in range(1, 41))
        out = ts.summarize_log("Error: Invariant Inv is violated.\n" + states, 10, 100, set())
        self.assertIn("30 steps left out", out)
        self.assertIn("| 40 |", out)
        self.assertNotIn("| 20 |", out)

    def test_long_values_are_clipped(self):
        big = "{" + ", ".join(str(i) for i in range(200)) + "}"
        log = f"Error: Invariant Inv is violated.\nState 1: <Initial predicate>\nx = {big}\n\n"
        out = ts.summarize_log(log, 20, 30, set())
        self.assertIn("…", out)


class SummarizeCommandLine(TempDirCase):
    def test_missing_file(self):
        r = run(SUMMARIZE, self.tmp / "nope.log")
        self.assertExit(r, 2)
        self.assertIn("no such file", r.stderr)

    def test_exit_codes(self):
        self.assertExit(run(SUMMARIZE, write(self.tmp / "p.log", PASS_LOG)), 0)
        self.assertExit(run(SUMMARIZE, write(self.tmp / "s.log", SAFETY_LOG)), 1)
        self.assertExit(run(SUMMARIZE, write(self.tmp / "e.log", "")), 1)

    def test_follows_the_log_line_from_tlc_py(self):
        full = write(self.tmp / "out dir" / "tlc.log", SAFETY_LOG)
        short = write(self.tmp / "short.txt", f"RESULT: exit 12 - invariant violated\nLOG:    {full}\n")
        r = run(SUMMARIZE, short)
        self.assertExit(r, 1)
        self.assertIn("(exit 12)", r.stdout)
        self.assertIn("pc[p1]", r.stdout)

    def test_results_json(self):
        log = write(self.tmp / "logs" / "m.log", SAFETY_LOG)
        doc = {"spec": "/x/Lost.tla", "ok": False, "audit_problems": ["no witness"], "results": [
            {"name": "main", "ok": True, "expect": "pass", "result": "pass"},
            {"name": "mutant", "ok": False, "expect": "liveness", "result": "safety",
             "note": "wrong kind", "log_file": str(log)},
            {"name": "gone", "ok": False, "expect": "pass", "result": "error", "log_file": str(self.tmp / "x")}]}
        r = run(SUMMARIZE, write(self.tmp / "r.json", json.dumps(doc)))
        self.assertExit(r, 1)
        self.assertIn("Suite for Lost.tla: FAILED", r.stdout)
        self.assertIn("## mutant: expected liveness, got safety (wrong kind)", r.stdout)
        self.assertIn("## gone: expected pass, got error", r.stdout)
        self.assertNotIn("## main", r.stdout)
        self.assertIn("- no witness", r.stdout)
        ok = write(self.tmp / "ok.json", json.dumps({"spec": "a.tla", "ok": True, "results": []}))
        self.assertExit(run(SUMMARIZE, ok), 0)

    def test_console_without_utf8(self):
        big = "{" + ", ".join(str(i) for i in range(200)) + "}"
        log = write(self.tmp / "big.log", f"Error: Invariant Inv is violated.\nState 1: <Initial predicate>\n"
                                          f"x = {big}\n\n")
        r = run(SUMMARIZE, log, "--max-value", "20", env_vars=support.env(PYTHONIOENCODING="ascii"))
        self.assertExit(r, 1)
        self.assertNoTraceback(r)


CEX = {"counterexample": {
    "action": [
        [[1, {"holder": "none", "owned": {"w1": 0, "w2": 0}}],
         {"name": "Grant", "parameters": ["w"], "context": {"w": "w1"},
          "location": {"module": "Lease"}},
         [2, {"holder": "w1", "owned": {"w1": 1, "w2": 0}}]],
        [[2, {"holder": "w1", "owned": {"w1": 1, "w2": 0}}],
         {"name": "Expire", "location": {"module": "Lease"}},
         [3, {"holder": "none", "owned": {"w1": 1, "w2": 0}}]]],
    "state": []}}

LEASE_SPEC = """---- MODULE Lease ----
\\* src: code/lease.py:10-20
Grant(w) == TRUE

Expire ==
    TRUE \\* src: code/lease.py:30
====
"""


class ParseTrace(TempDirCase):
    def test_from_json(self):
        steps, module = ptt.from_json(CEX)
        self.assertEqual(module, "Lease")
        self.assertEqual([s["action"] for s in steps], ["Init", "Grant", "Expire"])
        self.assertEqual(steps[1]["params"], '"w1"')

    def test_from_text(self):
        steps, module = ptt.from_text(SAFETY_LOG)
        self.assertEqual(module, "Lost")
        self.assertEqual([s["action"] for s in steps], ["Init", "Read", "Write"])
        self.assertEqual(steps[2]["state"]["count"], "1")

    def test_changed_keys_only(self):
        ch = ptt.changed({"owned": {"w1": 0, "w2": 0}}, {"owned": {"w1": 1, "w2": 0}})
        self.assertEqual(ch, {"owned": "w1 |-> 1 (changed keys)"})

    def test_markdown_with_code_pointers(self):
        write(self.tmp / "Lease.tla", LEASE_SPEC)
        cex = write(self.tmp / "cex.json", json.dumps(CEX))
        r = run(PARSE, cex)
        self.assertExit(r, 0)
        self.assertIn('| 2 | `Grant("w1")` | code/lease.py:10-20 |', r.stdout)
        self.assertIn("| 3 | `Expire` ⚠ | code/lease.py:30 |", r.stdout)
        self.assertIn("w1 \\|-> 1", r.stdout)  # the cell bar is escaped

    def test_json_format_and_hide(self):
        cex = write(self.tmp / "cex.json", json.dumps(CEX))
        r = run(PARSE, cex, "--format", "json", "--hide", "owned", "--spec", write(self.tmp / "L.tla", LEASE_SPEC))
        self.assertExit(r, 0)
        doc = json.loads(r.stdout)
        self.assertEqual(doc[1]["actor"], '"w1"')
        self.assertTrue(doc[-1]["violation"])
        self.assertTrue(all("owned" not in d["changed"] for d in doc))

    def test_text_log(self):
        r = run(PARSE, write(self.tmp / "out.txt", SAFETY_LOG))
        self.assertExit(r, 0)
        self.assertIn("`Write` ⚠", r.stdout)

    def test_no_counterexample(self):
        r = run(PARSE, write(self.tmp / "p.log", PASS_LOG))
        self.assertExit(r, 1)
        self.assertIn("no counterexample found", r.stderr)

    def test_json_that_is_not_an_object(self):
        for text in ("[1, 2]", "42", '"text"', '{"counterexample": [1]}'):
            with self.subTest(text):
                r = run(PARSE, write(self.tmp / "odd.json", text))
                self.assertExit(r, 1)
                self.assertNoTraceback(r)

    def test_missing_file(self):
        r = run(PARSE, self.tmp / "nope.json")
        self.assertExit(r, 2)
        self.assertIn("no such file", r.stderr)
        self.assertNoTraceback(r)

    def test_console_without_utf8(self):
        r = run(PARSE, write(self.tmp / "cex.json", json.dumps(CEX)), env_vars=support.env(PYTHONIOENCODING="cp1252"))
        self.assertExit(r, 0)
        self.assertNoTraceback(r)
        self.assertIn("`Expire` ? |", r.stdout)



LASSO_LOG = """Error: Temporal properties were violated.

Error: The following behavior constitutes a counter-example:

State 1: <Initial predicate>
/\\ x = 0
/\\ s = {}

State 2: <Next line 5, col 9 to line 5, col 25 of module L>
/\\ x = 1
/\\ s = {a}

Back to state 1: <Next line 5, col 9 to line 5, col 25 of module L>

"""

STUTTER_LOG = """Error: The following behavior constitutes a counter-example:

State 1: <Initial predicate>
x = 0

State 2: Stuttering
"""


class LivenessRows(TempDirCase):
    def table(self, text):
        return run(PARSE, write(self.tmp / "tlc.log", text)).stdout

    def test_loop_back_is_a_row(self):
        out = self.table(LASSO_LOG)
        self.assertIn("`Next, back to state 1`", out)
        self.assertIn("`s` = {}", out.splitlines()[-1])  # the state it loops back to
        self.assertIn("`s` = {a}", out)                  # sets stay sets, model values stay bare

    def test_stuttering_is_a_row(self):
        out = self.table(STUTTER_LOG)
        self.assertIn("`Stuttering`", out)
        self.assertIn("(stutter)", out)


if __name__ == "__main__":
    unittest.main()
