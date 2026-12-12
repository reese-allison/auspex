#!/usr/bin/env python3
"""Replay traces logged by real code against a spec, and say whether each one is a legal
behavior of the spec.

  trace_check.py trace.json run1.ndjson [run2.ndjson ...] [--json] [--keep DIR]

Each trace line is one step the code took, as written by the trace helper
(assets/trace/python/auspex_trace.py):

  {"action": "Grant", "args": {"w": "w1"}, "vars": {"holder": "w1", "token": 1}}

`action` names a spec action, `args` gives its parameters by name, and `vars` gives the
values of any spec variables the code can see after the step. A variable left out is not
checked, so TLC tries every value the spec allows.

trace.json says how to read the traces against the spec:

  {
    "spec": "Lease.tla",                         # next to trace.json
    "constants": {"Workers": "{\\"w1\\", \\"w2\\"}", "None": "\\"none\\"", "MaxToken": "20"},
    "sets": ["pending"],                         # variables logged as a JSON list
    "free_actions": ["Expire"],                  # spec steps the code can't log
    "free_budget": 2                             # at most this many between two logged steps
  }

Constants are TLA+ expressions. Use strings for anything the code logs as a string, since a
JSON string never equals a TLC model value.

The script writes a trace module that extends the spec, copies the spec folder to a temporary
place, and runs TLC there once per trace. A rejected trace is cut down to the longest prefix
the spec accepts, and the script prints the first step it refuses and the spec state before
it. Exit code: 0 if every trace is accepted, 1 if any is rejected, 2 on a setup or TLC error.
Plain Python 3.9+, standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TLC = HERE / "tlc.py"
SUMMARIZE = HERE / "tlc_summarize.py"
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def read_trace(path: Path) -> list[dict]:
    events = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError as e:
            raise SystemExit(f"{path}:{n}: not JSON ({e})")
        if not isinstance(ev, dict) or not isinstance(ev.get("action"), str):
            raise SystemExit(f"{path}:{n}: each line needs an \"action\" string")
        ev.setdefault("args", {})
        ev.setdefault("vars", {})
        events.append(ev)
    return events


def action_params(spec_text: str, action: str) -> list[str]:
    """Parameter names of an action definition, in order. [] for no parameters."""
    m = re.search(rf"^{re.escape(action)}\s*(\(([^)]*)\))?\s*==", spec_text, re.M)
    if not m:
        raise SystemExit(f"action {action} is not defined in the spec (definitions must start a line)")
    return [p.strip() for p in (m.group(2) or "").split(",") if p.strip()]


def spec_variables(spec_text: str) -> list[str]:
    names: list[str] = []
    for m in re.finditer(r"^\s*VARIABLES?\b(.*?)(?=^\s*$|^\S)", spec_text, re.M | re.S):
        body = re.sub(r"\\\*.*", "", m.group(1))
        body = re.sub(r"\(\*.*?\*\)", "", body, flags=re.S)
        names += [n.strip() for n in body.split(",") if NAME.match(n.strip())]
    return names


def to_tla(value) -> str:
    """A JSON value as a TLA+ expression, for the printed report only."""
    return json.dumps(value)


def trace_module(spec_mod: str, spec_text: str, actions: list[str], cfg: dict) -> str:
    variables = spec_variables(spec_text)
    sets = set(cfg.get("sets", []))
    free = cfg.get("free_actions", [])
    budget = int(cfg.get("free_budget", 1 if free else 0))
    disjuncts = []
    for a in actions:
        params = action_params(spec_text, a)
        call = a + (f"({', '.join(f'Ev.args.{p}' for p in params)})" if params else "")
        guard = " /\\ ".join(f'"{p}" \\in DOMAIN Ev.args' for p in params)
        disjuncts.append(f'    \\/ Ev.action = "{a}" /\\ ' + (f"{guard} /\\ " if guard else "") + call)
    matches = []
    for v in variables:
        rhs = f"{{Ev.vars.{v}[i] : i \\in DOMAIN Ev.vars.{v}}}" if v in sets else f"Ev.vars.{v}"
        matches.append(f'    /\\ ("{v}" \\in DOMAIN Ev.vars => {v}\' = {rhs})')
    lines = [
        f"---- MODULE Trace_{spec_mod} ----",
        "\\* Written by trace_check.py. Replays one logged trace through the spec.",
        f"EXTENDS {spec_mod}, Json, IOUtils, Sequences, Naturals, TLC",
        "",
        'TraceFile == IOEnv.AUSPEX_TRACE_FILE',
        "Trace == ndJsonDeserialize(TraceFile)",
        "",
        "VARIABLES l_, f_",
        "TVars_ == <<vars, l_, f_>>",
        "Ev == Trace[l_]",
        "",
        "MatchAction ==",
        *disjuncts,
        "",
        "MatchVars ==",
        *(matches or ["    TRUE"]),
        "",
        "TraceInit == Init /\\ l_ = 1 /\\ f_ = 0",
        "TraceNext ==",
        "    \\/ /\\ l_ <= Len(Trace)",
        "       /\\ MatchAction",
        "       /\\ MatchVars",
        "       /\\ l_' = l_ + 1",
        "       /\\ f_' = 0",
    ]
    if free and budget > 0:
        lines += [
            f"    \\/ /\\ f_ < {budget}",
            "       /\\ (" + " \\/ ".join(f"({x})" for x in free) + ")",
            "       /\\ UNCHANGED l_",
            "       /\\ f_' = f_ + 1",
        ]
    lines += [
        "TraceSpec == TraceInit /\\ [][TraceNext]_TVars_",
        "",
        "\\* TLC breaking this invariant means some behavior used up the whole trace.",
        "TraceIncomplete == l_ <= Len(Trace)",
        "====",
        "",
    ]
    return "\n".join(lines)


def trace_cfg(cfg: dict) -> str:
    consts = cfg.get("constants", {})
    out = ["SPECIFICATION TraceSpec"]
    if consts:
        out.append("CONSTANTS")
        out += [f"    {k} = {v}" for k, v in consts.items()]
    out += ["INVARIANT TraceIncomplete", "CHECK_DEADLOCK FALSE", ""]
    return "\n".join(out)


def run_tlc(work: Path, mod: str, trace_file: Path, out: Path) -> int:
    env = {**os.environ, "AUSPEX_TRACE_FILE": str(trace_file)}
    return subprocess.run(
        [sys.executable, str(TLC), f"{mod}.tla", "--config", f"{mod}.cfg", "--out", str(out)],
        cwd=work, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode


def write_prefix(events: list[dict], k: int, path: Path) -> Path:
    path.write_text("".join(json.dumps(e) + "\n" for e in events[:k]), encoding="utf-8")
    return path


def check_one(work: Path, mod: str, trace: Path, scratch: Path) -> dict:
    events = read_trace(trace)
    if not events:
        return {"trace": str(trace), "result": "accepted", "steps": 0}
    code = run_tlc(work, mod, trace, scratch / "full")
    if code == 12:
        return {"trace": str(trace), "result": "accepted", "steps": len(events)}
    if code != 0:
        log = scratch / "full" / "tlc.log"
        return {"trace": str(trace), "result": "error", "exit": code, "log": str(log)}
    # Rejected: find the longest prefix the spec accepts. Prefix 0 always is.
    lo, hi = 0, len(events) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        c = run_tlc(work, mod, write_prefix(events, mid, scratch / f"p{mid}.ndjson"), scratch / f"p{mid}")
        if c == 12:
            lo = mid
        elif c == 0:
            hi = mid - 1
        else:
            return {"trace": str(trace), "result": "error", "exit": c,
                    "log": str(scratch / f"p{mid}" / "tlc.log")}
    res = {"trace": str(trace), "result": "rejected", "steps": len(events),
           "accepted_prefix": lo, "first_refused": lo + 1, "event": events[lo]}
    if lo > 0:
        # Re-run the accepted prefix to show the spec state just before the refused step.
        out = scratch / "before"
        run_tlc(work, mod, write_prefix(events, lo, scratch / "before.ndjson"), out)
        r = subprocess.run([sys.executable, str(SUMMARIZE), str(out / "tlc.log")],
                           capture_output=True, text=True)
        res["state_before"] = relabel(r.stdout, events)
    return res


ROW = re.compile(r"^\| (\d+) \| `([^`]*)` \| (.*) \|$")
AUX = re.compile(r"(?:^|; )(l_|f_) = (\d+)")


def relabel(summary: str, events: list[dict]) -> str:
    """Turn tlc_summarize's table for the accepted prefix into one row per code step,
    naming the logged action and hiding the trace module's own counters."""
    out = ["| # | Step | Spec state that changed |", "|---|---|---|"]
    for line in summary.splitlines():
        m = ROW.match(line)
        if not m:
            continue
        n, action, changed = m.groups()
        aux = dict(AUX.findall(changed))
        changed = re.sub(r"(^|; )(l_|f_) = \d+", "", changed).lstrip("; ").strip()
        if action == "Init":
            label = "start"
        elif "l_" in aux and int(aux["l_"]) >= 2:
            ev = events[int(aux["l_"]) - 2]
            args = ", ".join(f"{v}" for v in ev["args"].values())
            label = f"{ev['action']}({args}), logged step {int(aux['l_']) - 1}"
        else:
            label = "unlogged spec step"
        out.append(f"| {n} | {label} | {changed or '(nothing)'} |")
    return "\n".join(out) if len(out) > 2 else summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("config", type=Path, help="trace.json next to the spec")
    ap.add_argument("traces", type=Path, nargs="+", help="ndjson traces from the trace helper")
    ap.add_argument("--json", action="store_true", help="print results as JSON")
    ap.add_argument("--keep", type=Path, help="keep the generated module and TLC logs here")
    a = ap.parse_args()

    cfg = json.loads(a.config.read_text(encoding="utf-8"))
    spec = (a.config.parent / cfg["spec"]).resolve()
    if not spec.is_file():
        print(f"spec not found: {spec}", file=sys.stderr)
        return 2
    spec_text = spec.read_text(encoding="utf-8")
    mod = spec.stem
    traces = [t.resolve() for t in a.traces]
    actions = sorted({e["action"] for t in traces for e in read_trace(t)})
    for x in cfg.get("free_actions", []):
        if not isinstance(x, str):
            print("free_actions must be TLA+ expressions, as strings", file=sys.stderr)
            return 2

    base = Path(tempfile.mkdtemp(prefix="auspex-trace-")) if not a.keep else a.keep.resolve()
    base.mkdir(parents=True, exist_ok=True)
    work = base / "spec"
    if work.exists():
        shutil.rmtree(work)
    shutil.copytree(spec.parent, work, ignore=shutil.ignore_patterns(".tlc-out", ".tlc-runs", "*.ndjson"))
    tmod = f"Trace_{mod}"
    (work / f"{tmod}.tla").write_text(trace_module(mod, spec_text, actions, cfg), encoding="utf-8")
    (work / f"{tmod}.cfg").write_text(trace_cfg(cfg), encoding="utf-8")

    results = []
    for i, t in enumerate(traces):
        scratch = base / f"run{i:02d}"
        scratch.mkdir(parents=True, exist_ok=True)
        results.append(check_one(work, tmod, t, scratch))
    if not a.keep:
        shutil.rmtree(base, ignore_errors=True)

    if a.json:
        print(json.dumps(results, indent=2))
    else:
        for r in results:
            name = Path(r["trace"]).name
            if r["result"] == "accepted":
                print(f"[accepted] {name}: all {r['steps']} steps are legal behavior of the spec")
            elif r["result"] == "rejected":
                ev = r["event"]
                print(f"[REJECTED] {name}: step {r['first_refused']} of {r['steps']} is not allowed by the spec")
                print(f"           {ev['action']} args={to_tla(ev['args'])} vars={to_tla(ev['vars'])}")
                if r.get("state_before"):
                    print("           How the spec got there (the refused step comes after the last row):")
                    print("\n".join("           " + ln for ln in r["state_before"].splitlines()))
            else:
                print(f"[error   ] {name}: TLC exit {r['exit']}; see {r['log'] if a.keep else 'a rerun with --keep DIR'}")
    if any(r["result"] == "error" for r in results):
        return 2
    return 1 if any(r["result"] == "rejected" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
