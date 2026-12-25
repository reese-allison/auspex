#!/usr/bin/env python3
"""Replay traces logged by real code against a spec, and say whether each one is a legal
behavior of the spec.

  trace_check.py trace.json traces/ [run2.ndjson ...] [--json] [--keep DIR]
  trace_check.py trace.json --all-actions --run python -m pytest -q      # --run goes last

With --run the script runs that command itself in a fresh trace folder and replays what it
wrote. That is the form to trust: a trace file passed by hand could have been typed.

A trace starts with a header line and then has one line per step the code took
(assets/trace/FORMAT.md; the helpers for Python, Go, TypeScript and Rust sit beside it):

  {"auspex_trace": 1, "helper": "python", "name": "test_expiry", "run": ""}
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

Constants are TLA+ values. Use strings for anything the code logs as a string, since a JSON string
never equals a TLC model value. A bare name is a model value, as in a TLC config. A value that a TLC
config has no form for (a record, a function, a sequence, a set of those, 1..3) may use what the spec
defines and its other constants: {"Trees": "{[up |-> [t \\in Tickets |-> None]]}"}.

With a checks.json beside trace.json, the replay has to use the spec and the next-state relation its
main checks use: a trace that fits a looser one shows nothing. Constants with another value than in
those checks are listed.

The script writes a trace module that extends the spec, copies the spec folder to a temporary
place, and runs TLC there once per trace. A rejected trace is cut down to the longest prefix
the spec accepts, and the script prints the first step it refuses and the spec state before
it. It also lists the spec's actions that no trace showed; --all-actions fails on them.
Exit code: 0 if every trace is accepted, 1 if any is rejected, the --run command failed or
--all-actions found one missing, 2 on a setup or TLC error or a crash.
A trace with no steps, or a step that names an action, argument or variable the spec doesn't
have, is a setup error: it is reported before TLC runs.
Plain Python 3.9+, standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from suite_approved import behaviors
from suite_audit import is_claim
from suite_manifest import effective_cfg, load_manifest
from tla_cfg import cfg_constants, cfg_overrides
from tla_env import (
    HOST_FLAG,
    SetupError,
    add_host_flag,
    inside,
    read_text,
    run_script,
    scratch_dir,
    tolerant_output,
)
from tla_text import Spec, host_note
from tla_tokens import normal, tokens
from tlc_output import violated_names
from tlc_summarize import Limits, summarize_log
from trace_inputs import (
    Config,
    Event,
    action_params,
    check_constants,
    check_names,
    find_traces,
    free_actions,
    load_config,
    read_header,
    read_trace,
    spec_actions,
)

TLC = Path(__file__).resolve().parent / "tlc.py"
RESULT_FORMAT = 1  # of --json

# tlc.py's exit code for the generated harness. Its only invariant says the trace isn't used
# up, so breaking it means the spec allows every step.
ACCEPTED = 12
REFUSED = 0
USED_UP = "TraceIncomplete"  # the name of that invariant


# --------------------------------------------------------------------------- the trace module
def match_action(spec: Spec, action: str) -> str:
    """`Ev` is a step of `action`, and the spec takes that step."""
    params = action_params(spec, action)
    terms = [f'Ev.action = "{action}"', *(f'"{p}" \\in DOMAIN Ev.args' for p in params),
             action + (f"({', '.join(f'Ev.args.{p}' for p in params)})" if params else "")]
    return "    \\/ " + " /\\ ".join(terms)


def match_variable(name: str, *, is_set: bool) -> str:
    """If the step logged the variable, the spec's next state has the same value."""
    logged = f"Ev.vars.{name}"
    value = f"{{{logged}[i] : i \\in DOMAIN {logged}}}" if is_set else logged
    return f'    /\\ ("{name}" \\in DOMAIN Ev.vars => {name}\' = {value})'


def values_module(spec: Spec, cfg: Config) -> str:
    """The spec with a definition for each constant whose value a cfg can't hold.

    It is a module of its own, below the one that reads the trace, so that no value can use what that one
    loads (IOUtils can run commands). The brackets keep a value from being more than one expression.
    """
    return "\n".join([
        f"---- MODULE Values_{spec.root} ----",
        "\\* Written by trace_check.py from the constants in trace.json.",
        f"EXTENDS {spec.root}, Sequences, Naturals, TLC",
        "",
        *(f"Const_{name} == ({value})" for name, value in cfg.expressions().items()),
        "====",
        "",
    ])


def trace_module(spec: Spec, actions: Sequence[str], cfg: Config) -> str:
    matches = [match_variable(v, is_set=v in cfg.sets) for v in spec.own_variables()]
    # Each step must also be one the whole next-state relation allows: a guard may sit there
    # and not in the action itself.
    legal = f"       /\\ ({cfg.next} \\/ UNCHANGED vars)"
    free = [] if not cfg.free_actions or cfg.free_budget == 0 else [
        f"    \\/ /\\ f_ < {cfg.free_budget}",
        "       /\\ (" + " \\/ ".join(f"({x})" for x in cfg.free_actions) + ")",
        legal,
        "       /\\ UNCHANGED l_",
        "       /\\ f_' = f_ + 1",
    ]
    return "\n".join([
        f"---- MODULE Trace_{spec.root} ----",
        "\\* Written by trace_check.py. Replays one logged trace through the spec.",
        f"EXTENDS Values_{spec.root}, Json, IOUtils, Sequences, Naturals, TLC",
        "",
        "TraceFile == IOEnv.AUSPEX_TRACE_FILE",
        "Trace == ndJsonDeserialize(TraceFile)",
        "",
        "VARIABLES l_, f_",
        "TVars_ == <<vars, l_, f_>>",
        "Ev == Trace[l_]",
        "",
        "MatchAction ==",
        *(match_action(spec, a) for a in actions),
        "",
        "MatchVars ==",
        *(matches or ["    TRUE"]),
        "",
        "TraceInit == Init /\\ l_ = 1 /\\ f_ = 0",
        "TraceNext ==",
        "    \\/ /\\ l_ <= Len(Trace)",
        "       /\\ MatchAction",
        "       /\\ MatchVars",
        legal,
        "       /\\ l_' = l_ + 1",
        "       /\\ f_' = 0",
        *free,
        "TraceSpec == TraceInit /\\ [][TraceNext]_TVars_",
        "",
        "\\* TLC breaking this invariant means some behavior used up the whole trace.",
        f"{USED_UP} == l_ <= Len(Trace)",
        "====",
        "",
    ])


def trace_cfg(cfg: Config) -> str:
    defined = cfg.expressions()
    constants = [f"    {k} <- Const_{k}" if k in defined else f"    {k} = {v}"
                 for k, v in cfg.constants.items()]
    return "\n".join(["SPECIFICATION TraceSpec", *(["CONSTANTS", *constants] if constants else []),
                      f"INVARIANT {USED_UP}", "CHECK_DEADLOCK FALSE", ""])


# --------------------------------------------------------------------------- replaying one trace
class ReplayError(Exception):
    """TLC stopped before it could say whether the trace is allowed."""

    def __init__(self, code: int, log: Path) -> None:
        self.code, self.log, self.reason = code, log, error_reason(log)
        super().__init__(self.reason)


@dataclass(frozen=True)
class Verdict:
    """What the replay of one trace showed."""

    trace: Path
    steps: int
    accepted_prefix: int = 0
    event: Event | None = None  # the first step the spec refuses
    state_before: str = ""
    error: ReplayError | None = None

    @property
    def result(self) -> str:
        if self.error:
            return "error"
        return "rejected" if self.event else "accepted"

    def as_json(self) -> dict[str, object]:
        out: dict[str, object] = {"trace": str(self.trace), "result": self.result}
        if self.error:
            return {**out, "exit": self.error.code, "log": str(self.error.log), "reason": self.error.reason}
        out["steps"] = self.steps
        if self.event:
            out.update(accepted_prefix=self.accepted_prefix, first_refused=self.accepted_prefix + 1,
                       event=self.event.as_json())
            if self.state_before:
                out["state_before"] = self.state_before
        return out


def error_reason(log: Path) -> str:
    """One line on why TLC stopped, read before the log is cleaned up."""
    text = "\n".join(read_text(f) for f in (log, log.with_name("tlc.stdout")) if f.is_file())
    if not text.strip():
        return "TLC wrote nothing (is Java installed? run doctor.py)"
    if re.search(r"Cannot find source file for module (Json|IOUtils)", text) or \
       re.search(r"module (Json|IOUtils)\b.*(not found|could not)", text, re.I):
        return ("the Json/IOUtils modules are missing: CommunityModules-deps.jar is not in the "
                "tools dir (run setup_tla.py)")
    for line in text.splitlines():
        if re.search(r"error|could not|cannot|unknown operator", line, re.I) and "Errors:" not in line:
            return line.strip()[:200]
    return next(line for line in reversed(text.splitlines()) if line.strip()).strip()[:200]


class Replay:
    """Runs the generated module on traces, each run in its own folder under `scratch`."""

    def __init__(self, work: Path, module: str, spec: Spec, scratch: Path) -> None:
        self.work, self.module, self.spec, self.scratch = work, module, spec, scratch

    def allows(self, events: list[Event], name: str) -> bool:
        """Does the spec allow this whole list of steps?"""
        out = self.scratch / name
        out.mkdir(parents=True, exist_ok=True)
        trace = out / "trace.ndjson"
        trace.write_text("".join(json.dumps(e.as_json()) + "\n" for e in events), encoding="utf-8")
        r = subprocess.run(
            [sys.executable, str(TLC), f"{self.module}.tla", "--config", f"{self.module}.cfg",
             "--out", str(out), HOST_FLAG],  # it reads the trace; the spec itself was checked before
            cwd=self.work, env={**os.environ, "AUSPEX_TRACE_FILE": str(trace), "PYTHONIOENCODING": "utf-8"},
            capture_output=True, encoding="utf-8", errors="replace", check=False,
        )
        log = out / "tlc.log"
        # Another broken invariant ends TLC with the same code, and says nothing about the trace.
        broke = r.returncode == ACCEPTED and log.is_file() and violated_names(read_text(log)) == [USED_UP]
        if not broke and r.returncode != REFUSED:  # keep what tlc.py printed, for error_reason
            (out / "tlc.stdout").write_text(r.stdout + r.stderr, encoding="utf-8")
            raise ReplayError(r.returncode, log)
        return broke

    def longest_prefix(self, events: list[Event]) -> int:
        """How many steps of a refused trace the spec still allows. Prefix 0 always is."""
        low, high = 0, len(events) - 1
        while low < high:
            middle = (low + high + 1) // 2
            if self.allows(events[:middle], f"p{middle}"):
                low = middle
            else:
                high = middle - 1
        return low

    def check(self, trace: Path, events: list[Event]) -> Verdict:
        try:
            if self.allows(events, "full"):
                return Verdict(trace, len(events))
            k = self.longest_prefix(events)
            # Re-run the accepted prefix to show the spec state just before the refused step.
            before = self.state_after(events, k) if k else ""
        except ReplayError as e:
            return Verdict(trace, len(events), error=e)
        return Verdict(trace, len(events), k, events[k], before)

    def state_after(self, events: list[Event], k: int) -> str:
        self.allows(events[:k], "before")
        summary = summarize_log(read_text(self.scratch / "before" / "tlc.log"), Limits())
        return relabel(summary, events, {e.action: action_params(self.spec, e.action) for e in events})


ROW = re.compile(r"^\| (\d+) \| `([^`]*)` \| (.*) \|$")
AUX = re.compile(r"(?:^|; )(l_|f_) = (\d+)")


def step_label(event: Event, n: int, order: Sequence[str]) -> str:
    keys = [k for k in order if k in event.args] + [k for k in event.args if k not in order]
    return f"{event.action}({', '.join(str(event.args[k]) for k in keys)}), logged step {n}"


def relabel(summary: str, events: list[Event], params: dict[str, Sequence[str]] | None = None) -> str:
    """Turn tlc_summarize's table for the accepted prefix into one row per code step,
    naming the logged action and hiding the trace module's own counters."""
    rows = []
    for m in filter(None, map(ROW.match, summary.splitlines())):
        number, action, changed = m.groups()
        logged = int(dict(AUX.findall(changed)).get("l_", 0)) - 1  # l_ is the next line to read
        changed = AUX.sub("", changed).lstrip("; ").strip()
        if action == "Init":
            label = "start"
        elif logged >= 1:
            event = events[logged - 1]
            label = step_label(event, logged, (params or {}).get(event.action, []))
        else:
            label = "unlogged spec step"
        rows.append(f"| {number} | {label} | {changed or '(nothing)'} |")
    return "\n".join(["| # | Step | Spec state that changed |", "|---|---|---|", *rows]) if rows else summary


# --------------------------------------------------------------------------- printing and copying
def print_verdict(v: Verdict, *, kept: bool) -> None:
    name = v.trace.name
    if v.error:
        where = v.error.log if kept else "a rerun with --keep DIR"
        print(f"[error   ] {name}: TLC exit {v.error.code}; see {where}")
        if v.error.reason:
            print(f"           {v.error.reason}")
    elif v.event:
        print(f"[REJECTED] {name}: step {v.accepted_prefix + 1} of {v.steps} is not allowed by the spec")
        print(f"           {v.event.action} args={json.dumps(v.event.args)} vars={json.dumps(v.event.vars)}")
        if v.state_before:
            print("           How the spec got there (the refused step comes after the last row):")
            print("\n".join("           " + line for line in v.state_before.splitlines()))
    else:
        print(f"[accepted] {name}: all {v.steps} steps are legal behavior of the spec")


def unreadable(printed: str) -> str:
    """The first thing SANY has against a module. Warnings and its stack may follow."""
    lines = printed.strip().splitlines()
    for i, line in enumerate(lines):
        if line.startswith(("Semantic errors", "***Parse Error")):
            lines = lines[i + 1:i + 4]
            break
    return " / ".join(lines[-3:])


def refuse_other_modules(module: str, folder: Path, *, allow_host: bool) -> None:
    """Let SANY read the spec and the constants, and say which modules they load: the replay itself has to
    allow host access."""
    r = subprocess.run([sys.executable, str(TLC), f"{module}.tla", "--sany-only",
                        *([HOST_FLAG] if allow_host else [])], cwd=folder, capture_output=True,
                       encoding="utf-8", errors="replace", check=False)
    if r.returncode:
        raise SetupError(unreadable(r.stderr.strip() or r.stdout))


def replay_all(spec: Spec, cfg: Config, traces: dict[Path, list[Event]], base: Path, *,
               allow_host: bool) -> list[Verdict]:
    """Write the trace module beside a copy of the spec's modules and replay each trace there."""
    work, module = base / "spec", f"Trace_{spec.root}"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    for f in spec.modules[spec.root].path.parent.glob("*.tla"):
        if f.is_file():
            shutil.copy2(f, work / f.name)
    (work / f"Values_{spec.root}.tla").write_text(values_module(spec, cfg), encoding="utf-8")
    refuse_other_modules(f"Values_{spec.root}", work, allow_host=allow_host)
    actions = sorted({e.action for events in traces.values() for e in events})
    (work / f"{module}.tla").write_text(trace_module(spec, actions, cfg), encoding="utf-8")
    (work / f"{module}.cfg").write_text(trace_cfg(cfg), encoding="utf-8")
    verdicts = []
    for i, (trace, events) in enumerate(traces.items()):
        print(f"... trace {i + 1} of {len(traces)}: {trace.name}", file=sys.stderr, flush=True)
        verdicts.append(Replay(work, module, spec, base / f"run{i:02d}").check(trace, events))
    return verdicts


# --------------------------------------------------------------------------- running the code
def run_command(cmd: Sequence[str], folder: Path) -> tuple[list[Path], int]:
    """Run the code under test with tracing on. Only traces it wrote in this run come back."""
    exe = shutil.which(cmd[0])
    if not exe:
        raise SetupError(f"--run: command not found: {cmd[0]}")
    folder.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(8)
    code = subprocess.run([exe, *cmd[1:]], check=False, stdout=sys.stderr, env={
        **os.environ, "AUSPEX_TRACE_DIR": str(folder), "AUSPEX_TRACE": str(folder / "run.ndjson"),
        "AUSPEX_TRACE_RUN": token}).returncode
    found = sorted(folder.glob("*.ndjson"))
    if not found:
        raise SetupError(f"--run: the command (exit {code}) wrote no trace. Does the code call step()?")
    for f in found:
        if read_header(f).get("run") != token:
            raise SetupError(f"--run: {f.name} wasn't written by a trace helper in this run")
    # A test that never reaches traced code leaves a header and no steps. Skip those, unless all are.
    return [f for f in found if read_trace(f)] or found, code


@dataclass(frozen=True)
class Shown:
    """What the traces say about the spec, whether or not it allows them."""

    actions: list[str]
    never: list[str]  # actions of the spec, free ones aside, that no trace shows
    free: list[str]
    unlogged: list[str]  # variables no trace logs
    other: dict[str, str]  # constants that don't have the value of any main check in checks.json


def what_traces_show(traces: dict[Path, list[Event]], spec: Spec, known: Sequence[str],
                     free: set[str], other: dict[str, str]) -> Shown:
    events = [e for steps in traces.values() for e in steps]
    seen = {e.action for e in events}
    logged = {v for e in events for v in e.vars}
    if not logged:
        raise SetupError("the traces log no spec variable, so replaying them would only check the order of "
                         "steps")
    return Shown(sorted(seen), [a for a in known if a not in seen and a not in free], sorted(free),
                 [v for v in spec.own_variables() if v not in logged], other)


# --------------------------------------------------------------------------- the command
def print_shown(shown: Shown, *, all_actions: bool) -> None:
    if shown.never:
        fails = " (--all-actions fails on this)" if all_actions else ""
        print(f"No trace showed: {', '.join(shown.never)}{fails}")
    if shown.free:
        print(f"Traces can't show: {', '.join(shown.free)} (free_actions), so nothing here tests them")
    if shown.unlogged:
        print(f"Never compared: {', '.join(shown.unlogged)} (no trace logs them)")
    print_other(shown.other)


def print_other(other: dict[str, str]) -> None:
    if other:
        print("Constants with another value than in checks.json: "
              + ", ".join(f"{name} = {value}" for name, value in other.items()))


def read_spec(path: Path, cfg: Config, *, allow_host: bool) -> Spec:
    """The spec trace.json names, once it is known to be safe to load and to have what the file names."""
    where = (path.parent / cfg.spec).resolve()
    if not where.is_file():
        raise SetupError(f"spec not found: {where}")
    spec = Spec(where)
    hosts = spec.host_modules()
    if hosts and not allow_host:
        raise SetupError(host_note(hosts))
    unknown = [name for name in cfg.sets if name not in spec.own_variables()]
    if unknown:
        raise SetupError(f"{path}: \"sets\" names {', '.join(unknown)}, which isn't a variable of the spec")
    check_constants(path, cfg, spec)
    return spec


def main_cfgs(path: Path, cfg: Config) -> list[str]:
    """The cfg text of each main check in the checks.json beside trace.json, or [] when there is none."""
    where = path.parent / "checks.json"
    if not where.is_file():
        return []
    manifest = load_manifest(where)
    if manifest.spec != (path.parent / cfg.spec).resolve():
        raise SetupError(f"{path} replays against {cfg.spec}, and checks.json checks {manifest.spec.name}")
    return [effective_cfg(c, manifest.spec.parent) for c in manifest.checks if is_claim(c)]


def check_behavior(path: Path, cfg: Config, spec: Spec, cfgs: Sequence[str]) -> None:
    """The replay has to start and step as the checked behavior does."""
    for text in cfgs:
        names = behaviors([text])  # a SPECIFICATION, or an INIT and a NEXT
        steps = {x for name in names for x in spec.steps(name)} or {*names[1:]}
        if steps == {cfg.next} and any("Init" in spec.closure(name) for name in names):
            return
    if cfgs:
        raise SetupError(f"{path}: no main check in checks.json checks a behavior that starts in Init and "
                         f"steps by {cfg.next} alone, as in Init /\\ [][{cfg.next}]_vars. A trace that fits "
                         f"{cfg.next} would say nothing about what was checked")


def other_constants(cfg: Config, spec: Spec, cfgs: Sequence[str]) -> dict[str, str]:
    """The constants whose value isn't one the main checks use, quotes aside: a string here often stands
    for a model value there. A value that no cfg can hold stands there in a definition, as in `A <- B`."""
    def plain(text: str) -> str:
        return re.sub(r'["\s]', "", text)

    checked = {plain(c) for text in cfgs for c in cfg_constants(text)}
    checked |= {f"{a}={plain(normal(d.body))}" for text in cfgs for a, b in cfg_overrides(text).items()
                for d in spec.defs.get(b, [])}
    defined = cfg.expressions()

    def same(name: str, value: str) -> bool:
        if name in defined:
            return f"{name}={plain(normal(tokens(value)))}" in checked
        return bool({plain(c) for c in cfg_constants(f"CONSTANT {name} = {value}")} & checked)

    given = {name: str(value) for name, value in cfg.constants.items()}
    return {name: value for name, value in given.items() if cfgs and not same(name, value)}


def gather(a: argparse.Namespace, folder: Path) -> tuple[list[Path], int]:
    """The traces to replay, and the exit code of the --run command (0 without one)."""
    if not a.run:
        return find_traces(a.traces), 0
    traces, code = run_command(a.run, folder)
    if a.save_traces:
        a.save_traces.mkdir(parents=True, exist_ok=True)
        for t in traces:
            (a.save_traces / t.name).unlink(missing_ok=True)  # it may be a link
            shutil.copy2(t, a.save_traces / t.name)
    return traces, code


def report(a: argparse.Namespace, verdicts: Sequence[Verdict], shown: Shown, command_exit: int) -> int:
    results = {v.result for v in verdicts}
    ok = results == {"accepted"} and not command_exit and not (a.all_actions and shown.never)
    if a.json:
        print(json.dumps({"format": RESULT_FORMAT, "ok": ok, "ran": a.run or None,
                          "command_exit": command_exit,
                          "actions_seen": shown.actions, "actions_never_seen": shown.never,
                          "variables_never_logged": shown.unlogged, "free_actions": shown.free,
                          "constants_not_checked": shown.other,
                          "results": [v.as_json() for v in verdicts]}, indent=2))
    else:
        for v in verdicts:
            print_verdict(v, kept=bool(a.keep))
        print_shown(shown, all_actions=a.all_actions)
        if command_exit:
            print(f"The command failed with exit {command_exit}")
    if "error" in results:
        return 2
    return 0 if ok else 1


def run(a: argparse.Namespace) -> int:
    for folder in filter(None, (a.save_traces, a.keep)):
        inside(a.config.resolve().parent, folder)
    cfg = load_config(a.config)
    spec = read_spec(a.config, cfg, allow_host=a.allow_host_access)
    known = spec_actions(spec, cfg, Path(cfg.spec).name)
    free = free_actions(a.config, cfg, spec, known)
    cfgs = main_cfgs(a.config, cfg)
    check_behavior(a.config, cfg, spec, cfgs)
    other = other_constants(cfg, spec, cfgs)
    if a.config_only:
        print(f"trace.json fits {Path(cfg.spec).name}: {len(known)} actions, {len(free)} of them free")
        print_other(other)
        return 0
    if bool(a.traces) == bool(a.run):
        raise SetupError("pass trace files or folders, or --run CMD, and not both")
    with scratch_dir("auspex-run-") as folder:
        files, command_exit = gather(a, folder)
        traces = {t: read_trace(t) for t in files}
        for trace, events in traces.items():
            check_names(spec, trace, events, known)
        shown = what_traces_show(traces, spec, known, free, other)
        with nullcontext(a.keep.resolve()) if a.keep else scratch_dir("auspex-trace-") as base:
            verdicts = replay_all(spec, cfg, traces, base, allow_host=a.allow_host_access)
    return report(a, verdicts, shown, command_exit)


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n", maxsplit=1)[0])
    ap.add_argument("config", type=Path, help="trace.json next to the spec")
    ap.add_argument("traces", type=Path, nargs="*",
                    help="ndjson traces from the trace helper, or folders of them (AUSPEX_TRACE_DIR)")
    ap.add_argument("--json", action="store_true", help="print results as JSON")
    ap.add_argument("--all-actions", action="store_true",
                    help="fail when an action of the spec (free ones aside) shows up in no trace")
    ap.add_argument("--config-only", action="store_true", help="check trace.json against the spec and stop")
    ap.add_argument("--run", nargs=argparse.REMAINDER, metavar="CMD",
                    help="run this command with tracing on and replay only what it writes; must come last")
    ap.add_argument("--save-traces", type=Path, help="with --run, copy the traces here")
    add_host_flag(ap)
    ap.add_argument("--keep", type=Path, help="keep the generated module and TLC logs here")
    a = ap.parse_args()
    tolerant_output()
    return run_script(lambda: run(a))


if __name__ == "__main__":
    sys.exit(main())
