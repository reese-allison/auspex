"""What each greenfield stage has to show, checked by running the other scripts. Used by stage.py."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TypedDict

import mutate
from concern import CommandRun, Concern, NotBuilt, read_json
from requirement_pages import ID_FORM
from suite_audit import find_cites
from suite_manifest import Check
from suite_report import file_digest
from survivors import MutantRow, explained, unexplained
from tla_cfg import cfg_names, claims, parse_cfg
from tla_env import HOST_FLAG, inside, jar_path, read_text, tools_dir
from tla_text import host_note

HERE = Path(__file__).resolve().parent
TLA = HERE.parents[1] / "tlaplus-model" / "scripts"
SHOWN = 5  # IDs a note lists before it stops
FINISHED = (0, 1)  # exit codes of a check script that ran to its end


class CheckRow(TypedDict):
    """The parts of a result in suite.json that this file reads."""

    name: str
    expect: str
    result: str
    ok: bool
    note: str


class KeyedProblem(TypedDict):
    key: str
    message: str


class FrozenProblem(TypedDict):
    id: str
    message: str


class SuiteDoc(TypedDict):
    results: list[CheckRow]
    audit_problems: list[str]
    strict_problems: list[KeyedProblem]
    frozen_problems: list[FrozenProblem]


class MutateDoc(TypedDict, total=False):
    made_from: str  # see Source.fingerprint in mutate.py
    limit_seconds: int
    unbroken: list[str]
    timed_out: list[str]
    mutants: list[MutantRow]


class TraceEvent(TypedDict):
    action: str


class TraceRow(TypedDict, total=False):
    trace: str
    result: str
    first_refused: int
    event: TraceEvent
    reason: str


class BrokenPointer(TypedDict):
    target: str
    function: str | None
    problem: str


class MapDoc(TypedDict):
    """The parts of correspondence_check.py --json that this file reads."""

    ok: bool
    broken: list[BrokenPointer]
    unfilled: list[BrokenPointer]
    not_built: list[str]
    actions_not_built: list[str]


class TraceDoc(TypedDict):
    command_exit: int
    actions_seen: list[str]
    actions_never_seen: list[str]
    variables_never_logged: list[str]
    constants_not_checked: dict[str, str]
    results: list[TraceRow]


class Run:
    """Collects what one `finish` did."""

    def __init__(self, concern: Concern, a: argparse.Namespace) -> None:
        self.c, self.a = concern, a
        self.why: list[str] = []
        self.notes: list[str] = []
        self.commands: list[CommandRun] = []
        self.not_built: NotBuilt = {"code": [], "actions": [], "properties": []}
        self.error = ""

    @property
    def host(self) -> list[str]:
        return [HOST_FLAG] if self.a.allow_host_access else []

    @property
    def workers(self) -> list[str]:
        return ["--workers", self.a.workers] if self.a.workers else []

    def to_write(self, name: str) -> Path:
        """The evidence file a script is about to write, with the last one gone: Python ends a crash
        with 1, like a check that failed, and then an old result must not pass for the new one."""
        path = inside(self.c.dir, self.c.dir / "evidence" / name)
        path.unlink(missing_ok=True)
        return path

    def command(self, script: Path, *args: str, what: str = "", cwd: Path | None = None) -> tuple[int, str]:
        """Run one script. With `what`, a failure is a reason the stage fails."""
        began = time.monotonic()
        with subprocess.Popen([sys.executable, str(script), *args], cwd=cwd or self.c.dir,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
                              errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"}) as r, \
                ThreadPoolExecutor(2) as pool:
            out, err = pool.map(keep, (r.stdout, r.stderr))
        self.commands.append({"command": [script.name, *(x.replace(str(self.c.dir), ".") for x in args)],
                              "exit": r.returncode, "seconds": round(time.monotonic() - began, 1)})
        if r.returncode and what:
            self.why.append(f"{what} (exit {r.returncode}): {last_lines(out + err, 3)}")
        self.error = last_lines(err, 2) or last_lines(out, 2)
        return r.returncode, out

    def need(self, ok: object, why: str) -> bool:
        if not ok:
            self.why.append(why)
        return bool(ok)


def keep(printed: Iterable[str] | None) -> str:
    """What a script prints, as it comes. A line that starts with "... " says how far the script is: it goes
    on to whoever waits, and isn't kept."""
    kept = []
    for line in printed or ():
        if line.startswith("... "):
            print(line, end="", file=sys.stderr, flush=True)
        else:
            kept.append(line)
    return "".join(kept)


def last_lines(text: str, count: int) -> str:
    return " / ".join([line for line in text.splitlines() if line.strip()][-count:])


# --------------------------------------------------------------------------- the stages
def do_purpose(run: Run) -> None:
    run.why += run.c.page.gaps()
    outside = run.c.page.pages_outside()
    if outside:
        more = ", ..." if len(outside) > SHOWN else ""
        run.notes.append(f"{len(outside)} requirement pages aren't part of this spec: "
                         f"{', '.join(outside[:SHOWN])}{more}. SPEC.md takes one in by naming it, and a page "
                         f"by `concern: {run.c.dir.name}` in its front matter")


def table_and_suite(run: Run) -> None:
    """Every property in SPEC.md's table is defined, named in the purpose and checked, and the spec
    cites the same requirements for it."""
    manifest, spec = run.c.manifest(), run.c.spec()
    text, mapped = read_text(manifest.spec), manifest.cites.by_name if manifest.cites else {}
    checked = {name for text in run.c.main_cfgs() for name in claims(text)}
    for name, row in run.c.page.properties().items():
        run.need(name in spec.defs, f"{name} is in SPEC.md but {manifest.spec.name} doesn't define it")
        run.need(name in manifest.purpose.properties,
                 f"{name} is in SPEC.md but not in purpose.properties of checks.json")
        run.need(name in checked, f"no main check in checks.json checks {name}")
        says = {i.upper() for i in row["cites"]}
        tags = [*(find_cites(text, name) or []), *mapped.get(name, [])]
        cites = {i.upper() for i in tags if ID_FORM.match(i)}
        run.need(says == cites or name not in spec.defs, f"{name} is for {listed(says)} in SPEC.md, and its "
                 f"@cite in {manifest.spec.name} says {listed(cites)}")


def listed(ids: set[str]) -> str:
    return ", ".join(sorted(ids)) or "nothing"


def do_draft(run: Run) -> None:
    hosts = run.c.spec().host_modules()
    if hosts and not run.host:
        run.why.append(host_note(hosts))
        return
    spec = os.path.relpath(run.c.manifest().spec, run.c.dir)
    run.command(TLA / "tlc.py", spec, "--sany-only", *run.host, what="the spec doesn't parse")
    table_and_suite(run)


def do_check(run: Run) -> None:
    table_and_suite(run)  # the check stage may change checks.json, so look again
    bugs = run.c.manifest().bug_model()
    run.need(bugs, 'give a main check in checks.json a "cfg" file, so mutate.py can plant bugs in that model')
    if bugs and not run.why:  # TLC would change nothing about these
        check_suite(run)
        if not run.why:
            note_bug_model(run, bugs)
            plant_bugs(run, str(bugs.cfg))


def note_bug_model(run: Run, bugs: Check) -> None:
    """Bugs planted in a model without liveness can't show that a liveness property fails."""
    spec = run.c.spec()

    def live(cfg_text: str) -> set[str]:
        return {p for p in cfg_names(parse_cfg(cfg_text), "PROPERTY") if spec.is_temporal(p)}

    lost = set().union(*map(live, run.c.main_cfgs()))
    if lost and not live(read_text(run.c.manifest().spec.parent / str(bugs.cfg))):
        run.notes.append(f"the bugs are planted in '{bugs.name}', which checks no liveness property, so a "
                         "dropped fairness always survives, and only hand-written mutants can break "
                         f"{listed(lost)}. "
                         'To plant them in another main check, name it in checks.json: "plant_bugs_in"')


def check_suite(run: Run) -> None:
    approved = ["--approved", str(run.c.approved_path)] if run.c.approved_path.is_file() else []
    report = run.to_write("suite.json")
    code, _ = run.command(TLA / "tlc_check.py", "suite", "checks.json", "--strict", "--evidence", "evidence",
                          *([] if run.a.again else ["--resume"]), *run.host, *run.workers, *approved)
    if not run.need(code in FINISHED and report.is_file(),
                    f"tlc_check.py suite couldn't run (exit {code}): {run.error}"):
        return
    doc: SuiteDoc = json.loads(report.read_text(encoding="utf-8"))
    for r in doc["results"]:
        run.need(r["ok"], f"'{r['name']}': expected {r['expect']}, got {r['result']}"
                 + (f" ({r['note']})" if r.get("note") else ""))
    if any(r["expect"] == "pass" and not r["ok"] for r in doc["results"]):
        run.notes.append("a check that has to pass failed, so the rules that build on it aren't listed. TLC "
                         "stops at the first broken property, so check the others one at a time")
        return
    # A waiver asked for in checks.json, or a changed definition, waits for a person. The rest fails.
    waiting = {item["id"] for item in run.c.pending("check")}
    asked = {f"{p['message']} [{p['key']}]" for p in doc["strict_problems"]
             if f"waiver:{p['key']}" in waiting}
    asked |= {p["message"] for p in doc["frozen_problems"] if p["id"] in waiting}
    run.why += [p for p in doc["audit_problems"] if p not in asked]


def planted_before(run: Run, made_from: str) -> bool:
    """Are the bugs `mutate.py` planted last time the ones it would plant now? Only a file that still
    is what the last check stage wrote counts."""
    if run.a.again:
        return False
    path, nothing = run.c.dir / "evidence" / "mutate.json", MutateDoc()
    last = run.c.results.get("check")
    kept = last["evidence"].get(run.c.key(path)) if last else None
    return (path.is_file() and file_digest(path) == kept
            and read_json(path, nothing).get("made_from") == made_from)


def plant_bugs(run: Run, cfg: str) -> None:
    path = run.c.dir / "evidence" / "mutate.json"
    made_from = mutate.load(run.c.manifest().spec, cfg).fingerprint(jar_path(tools_dir()))
    if planted_before(run, made_from):
        run.notes.append(f"planted bugs not run again: the behavior, the properties and {cfg} haven't "
                         "changed")
    else:
        run.to_write("mutate.json")
        spec = os.path.relpath(run.c.manifest().spec, run.c.dir)
        code, _ = run.command(TLA / "mutate.py", "run", spec, "--cfg", cfg, "--log-dir",
                              str(Path(".tlc-runs") / "mutate"), "--json", "evidence/mutate.json",
                              *(["--again"] if run.a.again else []), *run.host, *run.workers)
        if not run.need(code in FINISHED and path.is_file(),
                        f"mutate.py couldn't run (exit {code}): {run.error}"):
            return
    note_mutants(run, json.loads(path.read_text(encoding="utf-8")))


def note_mutants(run: Run, m: MutateDoc) -> None:
    """What a person has to know about the planted bugs. None of it fails the stage."""
    ended: dict[str, list[str]] = {}
    for x in m["mutants"]:
        ended.setdefault(x["status"], []).append(x["id"])
    if m["unbroken"]:
        run.notes.append(f"only hand-written mutants break {', '.join(m['unbroken'])}")
    if m["timed_out"]:
        run.notes.append(f"planted bugs with no verdict after {m['limit_seconds']} seconds: "
                         f"{', '.join(m['timed_out'])}; a finite range for every counter in TypeOK stops "
                         "them")
    if "error" in ended:
        run.notes.append(f"planted bugs TLC couldn't judge (evaluation error): {', '.join(ended['error'])}; "
                         "they show nothing, so SPEC.md must not count them as caught")
    said = run.c.page.section("Survivors")
    run.notes += [*unexplained(m["mutants"], said), *explained(m["mutants"], said)]


def do_handoff(run: Run) -> None:
    planted = read_json(run.c.dir / "evidence" / "mutate.json", MutateDoc())
    run.notes += unexplained(planted.get("mutants", []), run.c.page.section("Survivors"))
    run.command(HERE / "correspondence_check.py", ".", "--root", run.a.root, "--handoff",
                what="the map isn't complete")
    if run.need((run.c.dir / "trace.json").is_file(), "trace.json is missing"):
        _, out = run.command(TLA / "trace_check.py", "trace.json", "--config-only", *run.host,
                             what="trace.json doesn't fit the spec")
        run.notes += [line for line in out.splitlines() if line.startswith("Constants with another value")]


def do_conform(run: Run) -> None:
    check_map(run)
    spec, waiting = run.c.spec(), set(run.not_built["actions"])
    run.not_built["properties"] = [name for name in run.c.page.properties()
                                   if waiting & set(spec.writers(name))]
    if waiting and not set(spec.next_actions()) - waiting - set(run.c.not_traced()):
        run.notes.append("no action of the spec is built yet, so no trace was replayed")
    elif run.need(run.a.run, "give the command that runs the traced tests: finish <folder> conform --run "
                  "CMD"):
        replay_traces(run, waiting)


def check_map(run: Run) -> None:
    """Every mapped piece of code is there and logs its action, or was never there yet."""
    inside(run.c.dir, run.c.dir / "evidence" / "code.json")
    code, out = run.command(HERE / "correspondence_check.py", ".", "--root", run.a.root, "--partial",
                            "--record", "evidence/code.json", "--json")
    if not run.need(code in FINISHED and out.startswith("{"),
                    f"correspondence_check.py couldn't run (exit {code}): {run.error}"):
        return
    doc: MapDoc = json.loads(out)
    for p in doc["broken"]:
        place = p["target"] + (f"#{p['function']}" if p["function"] else "")
        run.why.append(f"the map doesn't match the code: {place}: {p['problem']}")
    run.why += [f"the map gives no function or lines for {p['target']}" for p in doc["unfilled"]]
    run.need(doc["ok"] or run.why, "the map doesn't match the code: it points at no code at all")
    run.not_built["code"], run.not_built["actions"] = doc["not_built"], doc["actions_not_built"]


def replay_traces(run: Run, waiting: set[str]) -> None:
    """Replay what the tests log. `waiting` has the actions whose code isn't there yet."""
    evidence = run.to_write("traces.json").parent
    for old in inside(run.c.dir, evidence / "traces").glob("*.ndjson"):
        old.unlink()
    code, out = run.command(TLA / "trace_check.py", str(run.c.dir / "trace.json"), "--json", *run.host,
                            "--save-traces", str(evidence / "traces"), "--all-actions", "--run", *run.a.run,
                            cwd=Path.cwd())
    if not out.strip().startswith("{"):
        run.why.append(f"trace_check.py couldn't replay a trace (exit {code}): {run.error}")
        return
    doc: TraceDoc = json.loads(out)
    names = [Path(r["trace"]).name for r in doc["results"]]
    run.c.write_json(evidence / "traces.json", {**doc, "results": [
        {**r, "trace": f"traces/{name}"} for r, name in zip(doc["results"], names)]})
    run.need(not doc["command_exit"], f"the command failed with exit {doc['command_exit']}")
    for r, name in zip(doc["results"], names):
        if r["result"] == "rejected":
            run.why.append(f"{name}: the spec refuses step {r['first_refused']} ({r['event']['action']})")
        elif r["result"] == "error":
            run.why.append(f"{name}: TLC stopped: {r.get('reason')}")
    unseen = [a for a in doc["actions_never_seen"] if a not in waiting]
    run.need(not unseen, f"no trace shows {', '.join(unseen)}")
    stray = sorted(waiting & set(doc["actions_seen"]))
    run.need(not stray, f"a trace shows {', '.join(stray)}, and the function that should log it isn't there: "
             "correct the map")
    if doc["constants_not_checked"]:
        run.notes.append("Constants with another value than in checks.json: "
                         + ", ".join(f"{k} = {v}" for k, v in doc["constants_not_checked"].items())
                         + ". Larger sizes are fine; a switch that turns a rule off is not")
    if doc["variables_never_logged"]:
        run.notes.append(f"no trace logs {', '.join(doc['variables_never_logged'])}, so nothing compares "
                         "them with the code")


CHECKS: dict[str, Callable[[Run], None]] = {
    "purpose": do_purpose, "draft": do_draft, "check": do_check, "handoff": do_handoff, "conform": do_conform}
