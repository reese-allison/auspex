#!/usr/bin/env python3
"""Finish a greenfield spec stage: run its checks, and write the result where a program can read it.

  stage.py finish  formal/lease check [--strict] [--note TEXT] [--run CMD...]  # --run: conform, goes last
  stage.py verify  formal/lease --approved FILE [--to handoff] [--run CMD...]  # every stage, from nothing
  stage.py status  formal/lease [--json]                      # done, stale or waiting; what is next
  stage.py ask     formal/lease --question TEXT --choice TEXT --choice TEXT [--story TEXT] [--log FILE]
  stage.py answer  formal/lease Q1 a --by NAME --source WHERE # a person, or a program acting for one
  stage.py approve formal/lease --by NAME --source WHERE      # approve what the last result asks for

`finish` checks the stage itself, by running the other scripts, then writes stage.json
(assets/stage.schema.json) and one line in log.md. Nobody writes stage.json by hand. When purpose or
draft was finished before and no longer holds, `finish` of a later stage finishes it again first, and
stops there if it doesn't pass: `last` in stage.json names the stage the exit code is about.
`finish check` that was stopped, or waited for a person, goes on where it was when no file changed.

`verify` believes nothing an earlier run left: it drops stage.json's results and evidence/, and runs each
stage again under --strict. It needs --approved, the file people's decisions are kept in.

Exit codes: 0 passed; 1 failed, with the reasons; 2 usage or setup error; 3 waiting for a
person, with what to approve in stage.json and what to answer in questions.json; 4 (conform only)
good so far, and part of the design isn't built yet: stage.json names it.

An approval or an answer needs the name of whoever decided, and a source that somebody else can look
up: a commit, a link to a comment, a ticket, the date of the chat. It counts only from approved.json;
what questions.json says about itself doesn't. With nobody present, stop at 3. If you were told to go
on without a person, use `approve --assumed` and `answer --assumed`: every result then says so, a
waiver can't be assumed, and nothing assumed counts under --strict.

This script can't tell who runs it. An agent with a shell can put any name on an approval, and can
rewrite every file here. A caller that doesn't trust the agent runs `verify` itself, with an approved.json
the agent can't write, and looks the sources up.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tlaplus-model" / "scripts"))
import doctor
from concern import (
    FAILED,
    PARTIAL,
    PASSED,
    STAGES,
    STATUS_FORMAT,
    WAITING,
    Concern,
    Item,
    Question,
    StageResult,
    question_digest,
)
from kept_runs import SUITE_FILE
from stage_checks import CHECKS, TLA, Run
from stage_text import explain, list_changes, print_result, print_waiting, summary
from suite_approved import Approved
from suite_report import file_digest, plugin_version
from tla_env import SetupError, add_host_flag, inside, run_script, tolerant_output, tools_dir

EXIT = {PASSED: 0, FAILED: 1, WAITING: 3, PARTIAL: 4}
EVIDENCE = {"check": ("*.log", "suite.json", "mutate.json"),
            "conform": ("code.json", "traces.json", "traces/*")}
NOBODY = "nobody; assumed"
CHEAP = 2  # purpose and draft take seconds, so a later stage finishes a stale one again by itself


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(c: Concern, stage: str, text: str) -> None:
    today = datetime.now(timezone.utc).astimezone().date()
    with inside(c.dir, c.dir / "log.md").open("a", encoding="utf-8") as f:
        f.write(f"{today.isoformat()} {stage}: {' '.join(text.split())}\n")


# --------------------------------------------------------------------------- finish
def need_earlier_stage(run: Run, stage: str) -> None:
    """A stage rests on the one before it, which has to have passed and still describe the files."""
    if stage == STAGES[0]:
        return
    before = STAGES[STAGES.index(stage) - 1]
    last = run.c.results.get(before)
    run.need(last and last["state"] == PASSED, f"the {before} stage hasn't passed")
    moved = [explain(run.c, key, change) for key, change in run.c.changes(before).items()]
    run.need(not moved, f"the {before} result is stale, so finish it again: {'; '.join(moved)}")


def evidence(c: Concern, stage: str) -> dict[str, str]:
    return {f.relative_to(c.dir).as_posix(): file_digest(f) for pattern in EVIDENCE.get(stage, ())
            for f in sorted((c.dir / "evidence").glob(pattern))}


def check_questions(run: Run) -> None:
    """An answer counts from approved.json only, and a question can't go away by itself."""
    for i in run.c.withdrawn():
        run.why.append(f"{i} was waiting for an answer, and questions.json no longer asks it that way. "
                       "Put it back; `stage.py answer` is what closes a question")
    for q in run.c.open_questions():
        if q["status"] != "open":
            run.notes.append(f"{q['id']} is marked as answered in questions.json, and approved.json has no "
                             "answer that counts. Record it with `stage.py answer`")


def result_of(run: Run, stage: str) -> StageResult:
    c = run.c
    check_questions(run)
    pending = [] if run.why else c.pending(stage)
    blocking = sorted({*c.blocking(), *c.withdrawn()})
    try:
        inputs = c.inputs(stage)
    except SetupError:
        inputs = {}
    good = PARTIAL if run.not_built["code"] else PASSED
    return {"stage": stage, "state": FAILED if run.why else WAITING if pending or blocking else good,
            "auspex": plugin_version() or "unknown", "strict": c.strict, "at": now(),
            "why": run.why, "notes": run.notes, "not_built": run.not_built, "needs_approval": pending,
            "open_questions": [q["id"] for q in c.open_questions()], "blocking_questions": blocking,
            "decisions": c.decisions(), "assumed": [] if run.why else c.assumed(stage),
            "commands": run.commands, "inputs": inputs, "evidence": evidence(c, stage)}


def redo_earlier(c: Concern, a: argparse.Namespace) -> int:
    """Finish purpose and draft again where their last result no longer holds. Each asks a person for all
    it would ask for by itself, and the first one that doesn't pass ends the run."""
    for before in STAGES[:min(CHEAP, STAGES.index(a.stage))]:
        last = c.results.get(before)
        if last and (last["state"] != PASSED or c.changed(before)):
            code = finish(c, argparse.Namespace(**{**vars(a), "stage": before, "note": None}))
            if code:
                return code
    return 0


def finish(c: Concern, a: argparse.Namespace) -> int:
    code = redo_earlier(c, a)
    if code:
        return code
    run = Run(c, a)
    need_earlier_stage(run, a.stage)
    missing = doctor.what_to_do(doctor.survey(tools_dir()))
    if missing and a.stage != "purpose" and not run.why:
        raise SetupError(f"nothing was checked, because something isn't found. {missing}")
    if not run.why:
        CHECKS[a.stage](run)
    r = result_of(run, a.stage)
    c.doc["concern"], c.doc["last"] = c.dir.name, a.stage
    c.results[a.stage] = r
    c.write_json(c.dir / "stage.json", c.doc)
    if a.stage == "check" and r["state"] != WAITING:  # it is over: the next one starts from nothing
        inside(c.dir, c.dir / SUITE_FILE).unlink(missing_ok=True)
    log(c, a.stage, summary(r) + (f". {a.note}" if a.note else ""))
    print_result(c, r)
    return EXIT[r["state"]]


def verify(c: Concern, a: argparse.Namespace) -> int:
    """Every stage again. Nothing in stage.json or evidence/ is taken from an earlier run."""
    c.doc["stages"] = {}
    for old in (name for stage in EVIDENCE for name in evidence(c, stage)):
        inside(c.dir, c.dir / old).unlink()
    code = 0
    for stage in STAGES[:STAGES.index(a.to) + 1]:
        code = finish(c, argparse.Namespace(**{**vars(a), "stage": stage, "note": "verify", "again": True}))
        if code:
            break
    return code


# --------------------------------------------------------------------------- approve
def record(c: Concern, doc: Approved, item: Item) -> None:
    """Write one approved item into approved.json's document. The value comes from the files, which
    `approve` has just compared with what was shown."""
    kind, _, name = item["id"].partition(":")
    if kind in ("property", "definition"):
        record_property(c, doc, kind, name)
    elif kind == "behavior":
        known = doc.setdefault("behavior", {})
        if item["now"] is None:
            known.pop(name)
        else:
            known[name] = {"digest": c.spec().digest(name), "definition": c.spec().text(name)}
    elif kind == "requirements":
        words, moved = c.page.wording(), item["now"] if isinstance(item["now"], dict) else {}
        kept = {**doc.get("requirements", {}), **{i: words[i] for i in moved if i in words}}
        doc["requirements"] = {i: text for i, text in sorted(kept.items()) if i in words or i not in moved}
    elif kind == "waiver":
        doc.setdefault("waivers", {})[name] = c.manifest().waivers[name]
    elif kind == "left_out":
        doc.setdefault("left_out", {})[name] = c.page.left_out()[name]
    else:
        record_design(c, doc, kind)


def record_property(c: Concern, doc: Approved, kind: str, name: str) -> None:
    known = doc.setdefault("properties", {})
    row = c.page.properties().get(name)
    if kind == "definition":
        known[name].update({"digest": c.spec().digest(name), "definition": c.spec().text(name)})
    elif row is None:
        known.pop(name)
    else:
        entry = known.setdefault(name, {})
        entry["kind"], entry["meaning"], entry["cites"] = row["kind"], row["meaning"], row["cites"]


def record_design(c: Concern, doc: Approved, kind: str) -> None:
    if kind == "purpose":
        doc["purpose"] = c.page.section("Purpose")
    elif kind == "assumptions":
        doc["assumptions"] = c.page.section("Assumptions")
    elif kind == "not_traced":
        doc["not_traced"] = c.not_traced()
    elif kind == "fairness":
        doc["fairness"] = c.fairness()
    elif kind == "spec":
        doc["spec"] = c.manifest().spec.name
    elif kind == "bounds":
        doc["bounds"] = c.bounds()


def decided(c: Concern, a: argparse.Namespace, stage: str, items: list[str]) -> str:
    """Put on record who decided these items, and keep approved.json. Returns the words for log.md."""
    by, source = (NOBODY, "") if a.assumed else (a.by, a.source)
    c.approved.setdefault("approvals", []).append(
        {"stage": stage, "by": by, "source": source, "at": now(), "assumed": a.assumed, "items": items})
    c.write_json(c.approved_path, c.approved)
    return f"{by} ({source})" if source else by


def approve(c: Concern, a: argparse.Namespace) -> int:
    r = c.last()
    if not r or not r["needs_approval"]:
        raise SetupError("the last stage result asks for no approval")
    c.strict = r["strict"]
    if a.assumed and c.strict:
        raise SetupError(f"the {r['stage']} stage was finished with --strict, where an assumption "
                         "doesn't count. A person has to approve it")
    stage, moved = r["stage"], c.changed(r["stage"])
    if moved:
        raise SetupError(f"{', '.join(moved)} changed since the {stage} result was written. "
                         "Finish the stage again, so what is approved is what was shown")
    items = c.pending(stage)
    if items != r["needs_approval"]:
        raise SetupError("what needs approval no longer matches stage.json. "
                         f"Finish the {stage} stage again")
    if a.assumed:
        items = [x for x in items if not x["id"].startswith("waiver:")]
    for x in items:
        record(c, c.approved, x)
    who = decided(c, a, stage, [x["id"] for x in items])
    log(c, stage, f"{len(items)} items approved by {who}")
    print(f"approved {len(items)} items; run `stage.py finish {a.folder} {stage}` again to record it")
    return 0


# --------------------------------------------------------------------------- questions
def counterexample(tlc_log: Path) -> str:
    r = subprocess.run([sys.executable, str(TLA / "tlc_summarize.py"), str(tlc_log)], check=False,
                       capture_output=True, encoding="utf-8", errors="replace",
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return r.stdout.strip()


def ask(c: Concern, a: argparse.Namespace) -> int:
    if len(a.choice) <= 1:
        raise SetupError("give at least two --choice")
    q: Question = {
        "id": f"Q{len(c.questions['questions']) + 1}", "stage": a.stage or c.doc.get("last") or STAGES[0],
        "question": a.question, "story": a.story or "", "blocking": not a.not_blocking,
        "choices": [{"id": chr(ord("a") + i), "text": t} for i, t in enumerate(a.choice)],
        "recommended": a.recommend, "status": "open"}
    if a.log:
        q["counterexample"] = counterexample(a.log)
    c.questions["questions"].append(q)
    c.write_json(c.dir / "questions.json", c.questions)
    log(c, q["stage"], f"{q['id']} asked: {a.question}")
    print(f"{q['id']} written to questions.json")
    return 0


def answer(c: Concern, a: argparse.Namespace) -> int:
    q = next((q for q in c.questions["questions"] if q["id"] == a.id), None)
    if not q:
        raise SetupError(f"no question {a.id} in questions.json")
    choices = {x["id"]: x["text"] for x in q["choices"]}
    if a.choice not in choices:
        raise SetupError(f"{a.id} has the choices {', '.join(choices)}, not {a.choice}")
    c.approved.setdefault("answers", {})[a.id] = {"question": question_digest(q), "choice": a.choice}
    who = decided(c, a, q["stage"], [a.id])
    q.update({"status": "answered", "answer": a.choice, "note": a.note or "", "at": now(),
              "by": NOBODY if a.assumed else a.by, "source": a.source or "", "assumed": a.assumed})
    c.write_json(c.dir / "questions.json", c.questions)
    log(c, q["stage"], f"{q['id']} answered {a.choice} by {who}: {choices[a.choice]}"
        + (f". Why: {a.note}" if a.note else ""))
    return 0


# --------------------------------------------------------------------------- status
def next_stage(c: Concern) -> str | None:
    """The stage after the last one that passed and is current. It rests on all the earlier ones."""
    current = [s for s in STAGES if s in c.results and c.results[s]["state"] == PASSED and not c.changed(s)]
    if not current:
        return STAGES[0]
    after = STAGES.index(current[-1]) + 1
    return STAGES[after] if after < len(STAGES) else None


def assumed(c: Concern, stage: str) -> list[str]:
    return c.results[stage]["assumed"] if stage in c.results else []


def status(c: Concern, a: argparse.Namespace) -> int:
    rows = [(s, c.results[s]["state"] if s in c.results else "not started", c.changed(s)) for s in STAGES]
    moved = list_changes(c)
    last, following = c.last(), next_stage(c)
    waiting = last["needs_approval"] if last else []
    if a.json:
        stages = [{"stage": s, "state": state, "stale": stale, "assumed": assumed(c, s)}
                  for s, state, stale in rows]
        print(json.dumps({"format": STATUS_FORMAT, "concern": c.dir.name, "stages": stages,
                          "changes": moved, "next": following, "needs_approval": waiting,
                          "open_questions": c.open_questions()},
                         indent=2, ensure_ascii=False))
        return 0
    if not c.dir.is_dir():
        print(f"no folder {a.folder} yet. Make it, and write SPEC.md from assets/SPEC.md\n")
    for s, state, stale in rows:
        ended = summary(c.results[s]) if state in EXIT and state != FAILED else state
        print(f"{s:<8} {ended}" + (f", stale: {', '.join(stale)}" if stale else ""))
    for x in moved:
        print(f"\nstale: {x['advice']}")
    print_waiting(waiting)
    print(f"\nnext: {following or 'nothing; every stage passed'}")
    return 0


# --------------------------------------------------------------------------- command line
COMMANDS = {"finish": finish, "verify": verify, "status": status, "approve": approve, "ask": ask,
            "answer": answer}


def add_finish(p: argparse.ArgumentParser) -> None:
    p.add_argument("stage", choices=STAGES)
    p.add_argument("--strict", action="store_true",
                   help="nothing assumed counts: a person has to have approved and answered everything")
    p.add_argument("--note", help="what the stage produced, for log.md")
    p.add_argument("--again", action="store_true",
                   help="check: run everything, also what an earlier or stopped run has a verdict for")
    add_running(p)


def add_running(p: argparse.ArgumentParser) -> None:
    """What `finish` and `verify` need to start the other scripts."""
    p.add_argument("--workers", help="TLC worker threads (default: one per core)")
    p.add_argument("--root", default=".",
                   help="repo root the code paths start from, relative to where you are")
    add_host_flag(p)
    p.add_argument("--run", nargs=argparse.REMAINDER, metavar="CMD",
                   help="conform: the command that runs the traced tests")


def add_verify(p: argparse.ArgumentParser) -> None:
    p.add_argument("--to", choices=STAGES, default=STAGES[-1],
                   help="the last stage to run; handoff when there is no code yet")
    add_running(p)


def add_ask(p: argparse.ArgumentParser) -> None:
    p.add_argument("--question", required=True)
    p.add_argument("--choice", action="append", default=[], help="repeat for each one")
    p.add_argument("--recommend", help="the letter of the choice you would take")
    p.add_argument("--story", help="what goes wrong, in the words of the people it happens to")
    p.add_argument("--log", type=Path, help="the TLC log whose counterexample to attach")
    p.add_argument("--stage", choices=STAGES)
    p.add_argument("--not-blocking", action="store_true", help="the stage may pass while this is open")


def add_decision(p: argparse.ArgumentParser) -> None:
    who = p.add_mutually_exclusive_group(required=True)
    who.add_argument("--by", help="who decided")
    who.add_argument("--assumed", action="store_true", help="nobody decided; you were told to go on anyway")
    p.add_argument("--source", metavar="WHERE", help="where to look the decision up: a commit, a link to a "
                   "comment, a ticket, the date of the chat; needed with --by")


def parse_args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    base = argparse.ArgumentParser(add_help=False)
    base.add_argument("folder", type=Path, help="the concern, e.g. formal/lease")
    base.add_argument("--approved", type=Path, help="approved.json, when it is kept outside the folder")
    add_finish(sub.add_parser("finish", parents=[base]))
    add_verify(sub.add_parser("verify", parents=[base]))
    sub.add_parser("status", parents=[base]).add_argument("--json", action="store_true")
    add_decision(sub.add_parser("approve", parents=[base]))
    p = sub.add_parser("answer", parents=[base])
    p.add_argument("id")
    p.add_argument("choice")
    p.add_argument("--note")
    add_decision(p)
    add_ask(sub.add_parser("ask", parents=[base]))
    a = ap.parse_args(argv)
    if a.cmd in ("approve", "answer") and not a.assumed and not (a.by.strip() and (a.source or "").strip()):
        ap.error("--by needs a name, and --source says where to look the decision up")
    if a.cmd == "verify" and not a.approved:
        ap.error("verify needs --approved FILE, the approved.json that people's decisions are kept in. Only "
                 "one that an agent can't write says anything about the agent's work")
    if a.cmd in ("finish", "verify"):
        try:
            a.root = os.path.relpath(Path(a.root).resolve(), a.folder.resolve()).replace(os.sep, "/")
        except ValueError:  # Windows has no relative path from one drive to another
            ap.error("the repo root and the concern must be on one drive")
    return a


def main(argv: list[str]) -> int:
    a = parse_args(argv)
    tolerant_output()
    strict = a.cmd == "verify" or (a.cmd == "finish" and a.strict)
    concern = Concern(a.folder, a.approved, strict=strict, must_exist=a.cmd != "status")
    return COMMANDS[a.cmd](concern, a)


if __name__ == "__main__":
    sys.exit(run_script(lambda: main(sys.argv[1:])))
