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
A trace with no steps, or a step that names an action, argument or variable the spec doesn't
have, is a setup error: it is reported before TLC runs.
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


class SetupError(Exception):
    """A problem with trace.json, a trace file or the spec: exit 2 with this message."""


def read_trace(path: Path) -> list[dict]:
    if not path.is_file():
        raise SetupError(f"trace not found: {path}")
    events = []
    for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError as e:
            raise SetupError(f"{path}:{n}: not JSON ({e})")
        if not isinstance(ev, dict) or not isinstance(ev.get("action"), str):
            raise SetupError(f"{path}:{n}: each line needs an \"action\" string")
        ev.setdefault("args", {})
        ev.setdefault("vars", {})
        for key in ("args", "vars"):
            if not isinstance(ev[key], dict):
                raise SetupError(f"{path}:{n}: \"{key}\" must be a JSON object of name: value")
        events.append(ev)
    return events


def action_params(spec_text: str, action: str) -> list[str]:
    """Parameter names of an action definition, in order. [] for no parameters."""
    m = re.search(rf"^{re.escape(action)}\s*(\(([^)]*)\))?\s*==", spec_text, re.M)
    if not m:
        raise SetupError(f"action {action} is not defined in the spec (definitions must start a line)")
    return [p.strip() for p in (m.group(2) or "").split(",") if p.strip()]


def load_config(path: Path) -> dict:
    """Read trace.json and check the shape of each field it may hold."""
    if not path.is_file():
        raise SetupError(f"trace config not found: {path}")
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise SetupError(f"{path} is not valid JSON: {e}")
    if not isinstance(cfg, dict) or not isinstance(cfg.get("spec"), str) or not cfg["spec"]:
        raise SetupError(f"{path} needs \"spec\": the .tla file next to it")
    consts = cfg.get("constants", {})
    if not isinstance(consts, dict) or not all(
            isinstance(v, (str, int)) and not isinstance(v, bool) for v in consts.values()):
        raise SetupError(f"{path}: \"constants\" must map each constant to a TLA+ expression string")
    for key in ("sets", "free_actions"):
        v = cfg.get(key, [])
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise SetupError(f"{path}: \"{key}\" must be a list of strings"
                             + (" (TLA+ expressions)" if key == "free_actions" else ""))
    budget = cfg.get("free_budget", 0)
    if isinstance(budget, str) and budget.strip().isdigit():
        budget = int(budget)
    if not isinstance(budget, int) or isinstance(budget, bool) or budget < 0:
        raise SetupError(f"{path}: \"free_budget\" must be a whole number, 0 or more")
    return cfg


def check_names(spec_text: str, trace: Path, events: list[dict]) -> None:
    """Every logged action, argument and variable must exist in the spec.

    A typo would otherwise be silent (an unknown variable is never compared) or would show
    up as a refused step that has nothing to do with the code's behavior.
    """
    if not events:
        raise SetupError(f"{trace} has no steps, so it shows nothing. Was AUSPEX_TRACE set "
                         "while the code ran, and does the code call step()?")
    variables = set(spec_variables(spec_text))
    params: dict[str, list[str]] = {}
    for n, ev in enumerate(events, 1):
        where = f"{trace} step {n} ({ev['action']})"
        if ev["action"] not in params:
            try:
                params[ev["action"]] = action_params(spec_text, ev["action"])
            except SetupError as e:
                raise SetupError(f"{where}: {e}")
        want, got = params[ev["action"]], list(ev["args"])
        extra = [x for x in got if x not in want]
        missing = [x for x in want if x not in got]
        if extra or missing:
            raise SetupError(
                f"{where}: args must be the action's parameters ({', '.join(want) or 'none'})"
                + (f"; unknown: {', '.join(extra)}" if extra else "")
                + (f"; missing: {', '.join(missing)}" if missing else ""))
        unknown = [v for v in ev["vars"] if v not in variables]
        if unknown:
            raise SetupError(f"{where}: {', '.join(unknown)} is not a variable of the spec "
                             f"(it has: {', '.join(sorted(variables)) or 'none found'})")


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
    env = {**os.environ, "AUSPEX_TRACE_FILE": str(trace_file), "PYTHONIOENCODING": "utf-8"}
    r = subprocess.run(
        [sys.executable, str(TLC), f"{mod}.tla", "--config", f"{mod}.cfg", "--out", str(out)],
        cwd=work, env=env, capture_output=True, encoding="utf-8", errors="replace",
    )
    if r.returncode not in (0, 12):  # keep what tlc.py printed, for error_reason
        out.mkdir(parents=True, exist_ok=True)
        (out / "tlc.stdout").write_text(r.stdout + r.stderr, encoding="utf-8")
    return r.returncode


def write_prefix(events: list[dict], k: int, path: Path) -> Path:
    path.write_text("".join(json.dumps(e) + "\n" for e in events[:k]), encoding="utf-8")
    return path


def error_reason(log: Path) -> str:
    """One line on why TLC stopped, read before the log is cleaned up."""
    text = ""
    for f in (log, log.with_name("tlc.stdout")):
        try:
            text += f.read_text(encoding="utf-8", errors="replace") + "\n"
        except OSError:
            pass
    if not text.strip():
        return "TLC wrote nothing (is Java installed? run doctor.py)"
    if re.search(r"Cannot find source file for module (Json|IOUtils)", text) or \
       re.search(r"module (Json|IOUtils)\b.*(not found|could not)", text, re.I):
        return ("the Json/IOUtils modules are missing: CommunityModules-deps.jar is not in the "
                "tools dir (run setup_tla.py)")
    for line in text.splitlines():
        if re.search(r"error|could not|cannot|unknown operator", line, re.I) and "Errors:" not in line:
            return line.strip()[:200]
    return ""


def check_one(work: Path, mod: str, trace: Path, scratch: Path) -> dict:
    events = read_trace(trace)
    code = run_tlc(work, mod, trace, scratch / "full")
    if code == 12:
        return {"trace": str(trace), "result": "accepted", "steps": len(events)}
    if code != 0:
        log = scratch / "full" / "tlc.log"
        return {"trace": str(trace), "result": "error", "exit": code, "log": str(log),
                "reason": error_reason(log)}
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
            log = scratch / f"p{mid}" / "tlc.log"
            return {"trace": str(trace), "result": "error", "exit": c, "log": str(log),
                    "reason": error_reason(log)}
    res = {"trace": str(trace), "result": "rejected", "steps": len(events),
           "accepted_prefix": lo, "first_refused": lo + 1, "event": events[lo]}
    if lo > 0:
        # Re-run the accepted prefix to show the spec state just before the refused step.
        out = scratch / "before"
        run_tlc(work, mod, write_prefix(events, lo, scratch / "before.ndjson"), out)
        r = subprocess.run([sys.executable, str(SUMMARIZE), str(out / "tlc.log")],
                           capture_output=True, text=True)
        spec_text = (work / f"{mod.removeprefix('Trace_')}.tla").read_text(encoding="utf-8")
        params = {}
        for e in events:
            try:
                params[e["action"]] = action_params(spec_text, e["action"])
            except SetupError:
                pass
        res["state_before"] = relabel(r.stdout, events, params)
    return res


ROW = re.compile(r"^\| (\d+) \| `([^`]*)` \| (.*) \|$")
AUX = re.compile(r"(?:^|; )(l_|f_) = (\d+)")


def relabel(summary: str, events: list[dict], params: dict[str, list[str]] | None = None) -> str:
    """Turn tlc_summarize's table for the accepted prefix into one row per code step,
    naming the logged action and hiding the trace module's own counters."""
    params = params or {}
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
            order = params.get(ev["action"], [])
            keys = [k for k in order if k in ev["args"]] + [k for k in ev["args"] if k not in order]
            args = ", ".join(f"{ev['args'][k]}" for k in keys)
            label = f"{ev['action']}({args}), logged step {int(aux['l_']) - 1}"
        else:
            label = "unlogged spec step"
        out.append(f"| {n} | {label} | {changed or '(nothing)'} |")
    return "\n".join(out) if len(out) > 2 else summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("config", type=Path, help="trace.json next to the spec")
    ap.add_argument("traces", type=Path, nargs="+",
                    help="ndjson traces from the trace helper, or folders of them (AUSPEX_TRACE_DIR)")
    ap.add_argument("--json", action="store_true", help="print results as JSON")
    ap.add_argument("--keep", type=Path, help="keep the generated module and TLC logs here")
    a = ap.parse_args()
    try:
        return run(a)
    except SetupError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def run(a) -> int:
    cfg = load_config(a.config)
    spec = (a.config.parent / cfg["spec"]).resolve()
    if not spec.is_file():
        print(f"spec not found: {spec}", file=sys.stderr)
        return 2
    spec_text = spec.read_text(encoding="utf-8")
    mod = spec.stem
    traces = []
    for t in a.traces:
        if t.is_dir():
            found = sorted(t.glob("*.ndjson"))
            if not found:
                raise SetupError(f"{t}: folder holds no .ndjson traces")
            traces += [f.resolve() for f in found]
        else:
            traces.append(t.resolve())
    for t in traces:
        check_names(spec_text, t, read_trace(t))
    actions = sorted({e["action"] for t in traces for e in read_trace(t)})

    base = Path(tempfile.mkdtemp(prefix="auspex-trace-")) if not a.keep else a.keep.resolve()
    base.mkdir(parents=True, exist_ok=True)
    work = base / "spec"
    if work.exists():
        shutil.rmtree(work)
    shutil.copytree(spec.parent, work, ignore=shutil.ignore_patterns(".tlc-out", ".tlc-runs", "*.ndjson",
                                                                  "evidence", "traces", "req"))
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
                if r.get("reason"):
                    print(f"           {r['reason']}")
    if any(r["result"] == "error" for r in results):
        return 2
    return 1 if any(r["result"] == "rejected" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
