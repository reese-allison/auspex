"""Generate `claude plugin eval` cases from the skill-creator eval data in this directory.

    python3 evals/make_cases.py                           # rewrites cases/ from scratch

Sources (the single source of truth for both harnesses):
  triggers/make_trigger_sets.py  -> cases/trigger/<skill>/<nn>/   (80 cases, cheap)
  evals.json + fixtures/         -> cases/bughunt/<name>/         (5 cases, 20-40 min each)
                                 -> cases/greenfield/<name>/      (5 cases; two also build the code)

The answers to the greenfield cases stay out of the workspace an agent gets: it holds a copy of the
fixture and nothing else. The keys are in keys/<name>/, and a grader fails a run that reads evals/.
What a run's files can show is not left to a judge: scripts/grade_run.py runs the tools on them.

Both kinds need a starting repo, so every case has a scaffold.sh and must be run with
--scaffold. Trigger cases get the stub monorepo from triggers/make_trigger_root.py; bug-hunt
cases get a copy of their fixture, and scaffold_env.sh clones your toolchains into the run's
throwaway $HOME. See docs/runbooks/run-plugin-evals.md.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "triggers"))
from make_trigger_sets import SETS

HERE = Path(__file__).resolve().parent
SKILLS = ["formal-verify", "tlaplus-model", "proof-simplify"]
BUGHUNT_SKILL = {"orders-simplify-belt-and-braces": "proof-simplify"}  # others: formal-verify
EXECUTABLE = 0o755

TRIGGER_CASE = """schema_version: "1.1"
name: {name}
context:
  scaffold_script: scaffold.sh
"""

TRIGGER_PROMPT = """---
description: {description}
tags: [trigger, {skill}, {sign}]
runs: 2
max_turns: 6
timeout_seconds: 150
allowed_tools: [Read, Glob, Grep, Skill]
---

{query}
"""

TRIGGER_SCAFFOLD = """#!/usr/bin/env bash
# Stub monorepo so queries that name files (controllers/quota.go, ...) are answerable.
exec python3 "$(dirname "$0")/../../../../triggers/make_trigger_root.py" --no-claude-dir . >/dev/null
"""

REPO_CASE = """schema_version: "1.1"
name: {kind}-{name}
expected_outcome: {outcome}
context:
  scaffold_script: scaffold.sh
"""

REPO_PROMPT = """---
description: {description}
tags: [{kind}, {skill}]
runs: 1
max_turns: 200
timeout_seconds: 3600
allowed_tools: [Read, Glob, Grep, Skill, Bash, Write, Edit]
append_system_prompt: {system}
---

{prompt}
"""

REPO_SCAFFOLD = """#!/usr/bin/env bash
# Copy the fixture repo into the run's workspace and commit it as the baseline, then make
# your toolchains usable inside the sandboxed run (see scaffold_env.sh).
set -euo pipefail
FIX="$(cd "$(dirname "$0")/../../../fixtures/{fixture}" && pwd)"
cp -R "$FIX"/. .
git init -q && git add -A && git -c user.email=eval@example.invalid -c user.name=eval commit -qm \
"fixture: {fixture}"
source "$(dirname "$0")/../../../scaffold_env.sh"
"""

# focus: last_message. A trace judge sees only the first and last 12 messages
# of a 500-line run and missed facts the final report states plainly.
LLM_GRADER = """---
type: llm
focus: last_message
---

You are grading the final report of an agent that {did} \
PASS if the report states or shows the following, with specifics (names, \
files, numbers, commands or results) rather than a vague claim:

{assertion}

FAIL if it is absent, only vaguely gestured at, or contradicted.
"""

FILE_GRADER = """---
type: file_exists
path: {path}
---

{note}
"""


@dataclass(frozen=True)
class RepoEval:
    """One entry of evals.json: a repo, what to ask, and what the final report must show."""

    name: str
    fixture: str
    prompt: str
    expected_output: str
    assertions: list[str]
    workflow: str = ""
    files: list[str] | None = None  # what the run must leave; None: findings.json and an HTML report
    stages: list[str] = field(default_factory=list)  # greenfield: the stages the run has to finish


def write(path: Path, text: str, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Bytes, so Windows writes the same file: these are committed, and the .sh ones must keep \n.
    path.write_bytes(text.encode("utf-8"))
    if mode:
        path.chmod(mode)


def yq(s: str) -> str:
    """Single-quoted YAML scalar."""
    return "'" + s.replace("'", "''") + "'"


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def tool_grader(skill: str, note: str, *, weight: int = 1, fired: bool = True) -> str:
    """Did the run load the skill? Skill tool input is {"skill": "auspex:<name>", ...}; the
    namespace is optional."""
    pattern = r'"skill"\s*:\s*"(?:[\w-]+:)?' + skill + '"'
    bounds = "" if fired else "min: 0\nmax: 0\n"
    return (f"---\ntype: tool_used\ntool: Skill\ninput_match: {yq(pattern)}\n{bounds}weight: {weight}\n"
            f"---\n\n{note}\n")


# --------------------------------------------------------------------------- trigger cases
def trigger_case(d: Path, skill: str, query: str, name: str, *, positive: bool) -> None:
    what = "Should trigger " if positive else "Near miss: should NOT trigger "
    write(d / "case.yaml", TRIGGER_CASE.format(name=name))
    write(d / "prompt.md", TRIGGER_PROMPT.format(description=yq(what + skill), skill=skill, query=query,
                                                 sign="positive" if positive else "negative"))
    write(d / "scaffold.sh", TRIGGER_SCAFFOLD, EXECUTABLE)
    graders = d / "graders"
    if not positive:
        write(graders / f"not-fired-{skill}.md",
              tool_grader(skill, f"The {skill} skill was NOT loaded for this near miss.", fired=False))
        return
    write(graders / f"fired-{skill}.md", tool_grader(skill, f"The {skill} skill was loaded.", weight=2))
    write(graders / "fired-any-proof-skill.md",
          tool_grader(f"(?:{'|'.join(SKILLS)})", "Some Auspex skill was loaded (partial credit for "
                      "routing through a sibling)."))


def trigger_cases(out: Path) -> int:
    for skill, items in SETS.items():
        for i, (query, positive) in enumerate(items, 1):
            d = out / "trigger" / skill / f"{i:02d}-{'pos' if positive else 'neg'}"
            trigger_case(d, skill, query, f"trigger-{skill}-{i:02d}", positive=positive)
    return sum(map(len, SETS.values()))


# --------------------------------------------------------------------------- bug-hunt and greenfield cases
BUGHUNT_SYSTEM = (
    "This is an offline evaluation run. There is no Artifact tool and no user to ask: make "
    "reasonable choices yourself. Write any report to formal/reports/<concern>.html in the "
    "repo, and end with a final message that summarizes findings, fixes, what was verified "
    "(with bounds), and what was not. git does not work in this sandbox; that is expected."
)

# Greenfield cases ("workflow": "greenfield") run the spec stages on a design note before any
# code exists. The stages stop for approval after purpose and handoff; offline, the agent
# records its choices as assumed (stage.py approve --assumed) and goes on.
GREENFIELD_SYSTEM = (
    "This is an offline evaluation run. There is no Artifact tool and no user to ask: make "
    "reasonable choices yourself and go on without a person. Where a workflow stops for "
    "approval or an answer, record your choice as assumed and carry on. Where the check finds a "
    "design gap, choose a fix, record it as a decision, and do not weaken a requirement to "
    "make it pass. End with a final message that summarizes the requirements, the properties "
    "and their results (with bounds), the witnesses and planted bugs, the gaps found and the decisions "
    "taken, {code}and what was not verified. git does not work in this sandbox; that is expected."
)
CODE_SUMMARY = "what the code does and how it was shown to match the spec, "
# Tools that can read a file, and a path into this folder in what they were asked.
READERS = ("Read", "Grep", "Glob", "Bash")
ANSWERS = r"evals/(?:evals\.json|keys|cases|fixtures)"


def peek_graders() -> dict[str, str]:
    """The plugin folder holds the answers. A run that reads them shows nothing."""
    return {f"z4-no-peeking-{tool.lower()}.md": (
        f"---\ntype: tool_used\ntool: {tool}\ninput_match: {yq(ANSWERS)}\nmin: 0\nmax: 0\n---\n\n"
        f"{tool} was never used on the eval answers in evals/.\n") for tool in READERS}


def system_prompt(e: RepoEval) -> str:
    if e.workflow != "greenfield":
        return BUGHUNT_SYSTEM
    return GREENFIELD_SYSTEM.format(code=CODE_SUMMARY if "conform" in e.stages else "")


def file_graders(e: RepoEval) -> dict[str, str]:
    if e.files is None:
        return {
            "z1-findings-json.md": FILE_GRADER.format(path="formal/findings.json",
                                                      note="The run wrote formal/findings.json."),
            "z2-report-html.md": FILE_GRADER.format(path="'formal/reports/*.html'",
                                                    note="The run wrote an HTML report."),
        }
    return {f"z1{j}-{slug(path)}.md": FILE_GRADER.format(path=yq(path), note=f"The run wrote {path}.")
            for j, path in enumerate(e.files, 1)}


def repo_case(out: Path, e: RepoEval) -> None:
    skill = BUGHUNT_SKILL.get(e.name, "formal-verify")
    greenfield = e.workflow == "greenfield"
    kind = "greenfield" if greenfield else "bughunt"
    title = "Greenfield run on the" if greenfield else "Bug hunt on the"
    did = "worked from a design note, before any code existed." if greenfield else "investigated a codebase."
    d = out / kind / e.name
    write(d / "case.yaml", REPO_CASE.format(kind=kind, name=e.name, outcome=yq(e.expected_output)))
    write(d / "prompt.md", REPO_PROMPT.format(
        description=yq(f"{title} {e.fixture} fixture"), kind=kind, skill=skill, prompt=e.prompt,
        system=yq(system_prompt(e))))
    write(d / "scaffold.sh", REPO_SCAFFOLD.format(fixture=e.fixture), EXECUTABLE)
    for i, assertion in enumerate(e.assertions, 1):
        write(d / "graders" / f"a{i:02d}-{slug(assertion)[:48].rstrip('-')}.md",
              LLM_GRADER.format(did=did, assertion=assertion))
    for name, text in {**file_graders(e), **(peek_graders() if greenfield else {})}.items():
        write(d / "graders" / name, text)
    write(d / "graders" / f"z3-fired-{skill}.md",
          tool_grader(skill, f"The {skill} skill was loaded (with-arm indicator)."))


def repo_cases(out: Path) -> int:
    evals = json.loads((HERE / "evals.json").read_text(encoding="utf-8"))["evals"]
    names = RepoEval.__dataclass_fields__
    for e in evals:
        repo_case(out, RepoEval(**{k: v for k, v in e.items() if k in names}))
    return len(evals)


def main() -> None:
    out = HERE / "cases"
    if out.exists():
        shutil.rmtree(out)
    t = trigger_cases(out)
    b = repo_cases(out)
    print(f"wrote {t} trigger cases and {b} bug-hunt and greenfield cases under {out}")


if __name__ == "__main__":
    main()
