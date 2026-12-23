"""The suite-level rules: is a set of passing checks evidence, or could it pass by saying nothing?

These rules always apply. They cost no extra TLC run, and an honest suite meets them without
trying. Each one yields a Problem unless the manifest waives it with a reason. suite_strict.py
adds the rules of `--strict`, where a waiver counts only when a person approved it.
"""
from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from requirement_pages import ID_FORM, markdown_files, requirement_pages
from suite_manifest import Check, Cites, Manifest, effective_cfg
from tla_cfg import (
    NARROWING,
    assignments,
    cfg_constants,
    cfg_names,
    checked_names,
    claims,
    model_of,
    parse_cfg,
)
from tla_text import Spec

CITE_TAG = re.compile(r"@cite\s+([^\s*)][^\n*)]*)")


@dataclass(frozen=True)
class CheckResult:
    """How one check went."""

    check: Check
    result: str  # one of tlc_output's kinds, or setup_error / translate_error
    ok: bool
    note: str = ""
    exit_code: int | None = None
    distinct_states: int | None = None
    violated: Sequence[str] = ()
    cfg_text: str = ""  # empty when the check never ran
    log_file: str = ""
    at_start: bool = False  # the initial state already breaks it
    actions: Mapping[str, int] = field(default_factory=dict)  # how often each was taken, with -coverage
    seconds: float = 0.0

    def as_json(self) -> dict[str, object]:
        return {"name": self.check.name, "kind": self.check.kind, "expect": self.check.expect,
                "result": self.result, "exit_code": self.exit_code, "ok": self.ok,
                "distinct_states": self.distinct_states, "violated": list(self.violated),
                "at_start": self.at_start, "constants": sorted(cfg_constants(self.cfg_text)),
                "actions": dict(self.actions), "seconds": self.seconds,
                "targets": list(self.check.targets),
                "cfg_text": self.cfg_text, "log_file": self.log_file, "note": self.note}


def foreseen(manifest: Manifest) -> list[CheckResult]:
    """Each check as if it ended the way it has to, and broke all it can. A rule that fails on these fails
    whatever TLC finds, so there is no need to run anything first."""
    out = []
    for c in manifest.checks:
        text = effective_cfg(c, manifest.spec.parent)
        out.append(CheckResult(c, "safety" if c.expect == "violation" else c.expect, ok=True, cfg_text=text,
                               violated=[] if c.expect == "pass" else checked_names(parse_cfg(text))))
    return out


@dataclass(frozen=True)
class Problem:
    """A broken rule. `key` is the manifest key of the waiver that lets it through; "" means
    nothing can."""

    message: str
    key: str = ""

    def with_key(self) -> str:
        return f"{self.message} [{self.key}]" if self.key else self.message


class Audit:
    """The rules every suite has to meet, read off the results of its checks."""

    def __init__(self, manifest: Manifest, results: Sequence[CheckResult]) -> None:
        self.manifest = manifest
        self.results = results
        self.spec = Spec(manifest.spec)
        self.passing_main = [r for r in results if r.ok and is_claim(r.check)]
        self.failed_main = [r.check.name for r in results if not r.ok and is_claim(r.check)]
        self.caught = [r for r in results if r.ok and is_planted_bug(r.check)]

    def broken_rules(self) -> list[Problem]:
        """Every broken rule, waived or not."""
        return [*self.evidence(), *self.purpose(), *self.same_bounds(), *self.cites(), *self.cfgs(),
                *self.empty_talk(), *self.dead_actions()]

    def problems(self) -> list[str]:
        """What no waiver in the manifest covers, each with the waiver that would."""
        return [p.message + (f' (waive with "waivers": {{"{p.key}": "<reason>"}})' if p.key else "")
                for p in self.broken_rules() if not (p.key and p.key in self.manifest.waivers)]

    def checked(self) -> list[str]:
        """The properties the passing main checks rely on, type invariants aside."""
        return list(dict.fromkeys(n for r in self.passing_main for n in claims(r.cfg_text)))

    def evidence(self) -> Iterator[Problem]:
        """The suite needs a claim that holds, a hard case it reaches and a bug it catches."""
        checks = [r.check for r in self.results]
        if not any(c.kind == "witness" for c in checks):
            yield Problem("no reachability witness: nothing shows the model reaches its hard cases",
                          "witness")
        if not any(map(is_planted_bug, checks)):
            yield Problem("no planted-bug mutant: nothing shows the properties can catch a bug", "mutant")
        temporal = [n for r in self.passing_main for n in cfg_names(parse_cfg(r.cfg_text), "PROPERTY")]
        if not any(map(self.spec.is_temporal, temporal)):
            yield Problem("no passing check includes a PROPERTY that says something happens in the end "
                          "(<>, ~> or fairness): liveness/termination is unchecked", "liveness")
        if self.failed_main:
            yield Problem(f"main check failed ({', '.join(self.failed_main)}): fix the spec or the design "
                          "first; until it passes, the witness and mutant results above don't show much")
        if not self.passing_main:
            yield Problem("no check that should pass did pass: nothing establishes the real claim",
                          "passing_main")

    def purpose(self) -> Iterator[Problem]:
        """Every purpose property holds in a main check, and a planted bug breaks it."""
        purpose = self.manifest.purpose
        if not purpose.statement:
            yield Problem("no purpose statement: nothing records why the algorithm exists", "purpose")
            return
        if not purpose.properties:
            yield Problem("purpose lists no properties", "purpose_properties")
        checked = self.checked()
        for prop in purpose.properties:
            if prop not in checked:
                yield Problem(f"purpose property {prop} isn't checked by any passing check",
                              f"purpose:{prop}")
            if not any(breaks(r, prop) for r in self.caught):
                yield Problem(f"no caught mutant targets purpose property {prop}", f"purpose_mutant:{prop}")

    def same_bounds(self) -> Iterator[Problem]:
        """A witness or mutant only speaks for a main run that explores what it explored.

        A mutant caught in a bigger model, or a witness reached outside the main run's
        CONSTRAINT, says nothing about the model the real claim was checked in.
        """
        if self.failed_main or not self.passing_main:
            return  # already reported
        mains = [model_of(r.cfg_text) for r in self.passing_main]
        for r in self.results:
            if r.check.kind == "main" or not r.cfg_text:
                continue
            here = model_of(r.cfg_text)
            if any(here.speaks_for(m) for m in mains):
                continue
            same_constants = any(here.constants == m.constants for m in mains)
            differs = ("without the CONSTRAINT or VIEW of" if same_constants
                       else "with different constants from")
            yield Problem(f"'{r.check.name}' runs {differs} every passing main check, so it doesn't show "
                          "anything about the checked model", f"same_bounds:{r.check.name}")

    def cites(self) -> Iterator[Problem]:
        """Cite check, on when the manifest has a "cites" section.

        Every invariant and property that a passing main check relies on (TypeOK aside) and
        every purpose property must carry `\\* @cite REQ-n` (or ADR-n, a raw/ path or a URL)
        next to its definition, or an entry in cites.map for operators the spec can't
        annotate (such as PlusCal's generated Termination). With cites.requirements set,
        every ID must have a page (REQ-1.md) in that folder.
        """
        conf = self.manifest.cites
        if not conf:
            return
        pages = requirement_ids(conf.requirements)
        if conf.requirements and pages is None:
            yield Problem(f"cites.requirements points at {conf.requirements}, which isn't a folder")
        for name, cites in self.cited(conf).items():
            if cites is None:
                yield Problem(f"{name} is checked but not defined in {self.manifest.spec.name}, so it can't "
                              "carry a cite (add it to cites.map)", f"cite:{name}")
            elif not cites:
                yield Problem(f"{name} has no @cite: say which requirement or decision it encodes",
                              f"cite:{name}")
            for cite in cites or []:
                if gone := dangling(cite, conf, pages):
                    yield Problem(f"{name} cites {cite}, which {gone}")

    def cited(self, conf: Cites) -> dict[str, list[str] | None]:
        """What each checked or purpose property cites; None when the spec doesn't define it."""
        spec_text = self.manifest.spec.read_text(encoding="utf-8")
        out: dict[str, list[str] | None] = {}
        for name in dict.fromkeys([*self.checked(), *self.manifest.purpose.properties]):
            found = find_cites(spec_text, name)
            missing = found is None and name not in conf.by_name
            out[name] = None if missing else [*conf.by_name.get(name, []), *(found or [])]
        return out

    def uncited_requirements(self) -> list[str]:
        """Requirement pages at level "must" that no checked property cites. Not a problem by
        itself: one folder often serves several specs, and only SPEC.md says which are in scope."""
        conf = self.manifest.cites
        if not conf or not conf.requirements or not conf.requirements.is_dir():
            return []
        cited = {c.upper() for cites in self.cited(conf).values() for c in cites or []}
        return [p.id for p in requirement_pages(conf.requirements) if p.level == "must" and p.id not in cited]

    def cfgs(self) -> Iterator[Problem]:
        """Cfg settings that make a clean run mean less than it looks."""
        for r in self.results:
            name, s = r.check.name, parse_cfg(r.cfg_text)
            deadlock = [w.upper() for w in s.get("CHECK_DEADLOCK", [])]
            if "FALSE" in deadlock and not r.check.deadlock_off_reason:
                yield Problem(f"'{name}': CHECK_DEADLOCK FALSE without 'deadlock_off_reason'")
            if cfg_names(s, "PROPERTY") and (s.get("SYMMETRY") or s.get("CONSTRAINT")):
                yield Problem(f"'{name}': PROPERTY combined with SYMMETRY/CONSTRAINT: liveness "
                              "results are unreliable. Use a separate liveness model")
            yield from self.swaps(r)
        for r in self.passing_main:
            yield from left_out(r)

    def swaps(self, r: CheckResult) -> Iterator[Problem]:
        """A cfg may give the constants their values. Anything else it names, it changes."""
        given = (a for a, _, _ in assignments(parse_cfg(r.cfg_text).get("CONSTANT", [])))
        for a in (a for a in given if a not in self.spec.constants):
            what = f"'{r.check.name}': its cfg replaces {a}, which"
            if a in self.spec.defs:
                yield Problem(f"{what} the spec defines, so TLC checks something else")
            else:
                yield Problem(f"{what} isn't a constant of the spec, so TLC doesn't read the spec as it is "
                              "written", f"swap:{a}")

    def empty_talk(self) -> Iterator[Problem]:
        """Properties no run could break, and failures that show nothing about the behavior."""
        for name in self.checked():
            if name in self.spec.defs and not self.spec.mentions_state(name):
                yield Problem(f"{name} mentions no variable, so no behavior can break it", f"constant:{name}")
        for r in self.results:
            if r.check.kind != "main" and r.ok and r.at_start:
                yield Problem(f"'{r.check.name}' fails in the first state, before any step is taken, so it "
                              "shows nothing about the behavior", f"at_start:{r.check.name}")

    def dead_actions(self) -> Iterator[Problem]:
        """An action no main check ever takes: a guard that can't hold, or a model too small for it."""
        taken: dict[str, int] = {}
        for r in self.passing_main:
            for name, count in r.actions.items():
                taken[name] = taken.get(name, 0) + count
        for name in sorted(n for n, count in taken.items() if not count):
            yield Problem(f"action {name} never happens in any main check", f"action:{name}")


def left_out(r: CheckResult) -> Iterator[Problem]:
    """What a passing main check says it didn't look at."""
    s = parse_cfg(r.cfg_text)
    cuts = [f"{word} {' '.join(s[word])}" for word in NARROWING if s.get(word)]
    if cuts:
        yield Problem(f"'{r.check.name}' uses {', '.join(cuts)}, which leaves states out",
                      f"narrowed:{r.check.name}")
    if "-simulate" in r.check.tlc_args:
        yield Problem(f"'{r.check.name}' passes -simulate: it samples some behaviors and doesn't check them "
                      "all", f"args:{r.check.name}")


def is_claim(check: Check) -> bool:
    """Only a main check that expects a pass says anything about the spec as written."""
    return check.kind == "main" and check.expect == "pass"


def is_planted_bug(check: Check) -> bool:
    """A mutant that expects a pass shows that a change is harmless, not that a bug is caught."""
    return check.kind == "mutant" and check.expect != "pass"


def breaks(caught: CheckResult, prop: str) -> bool:
    """Did this mutant break `prop`? Both have to say so: `targets`, and what TLC reported."""
    return prop in caught.check.targets and prop in caught.violated


# --------------------------------------------------------------------------- cites
def find_cites(spec_text: str, name: str) -> list[str] | None:
    """The @cite entries attached to operator `name`, or None if it isn't defined.

    A cite counts when it sits in the comment lines directly above the definition, on
    the definition line, or in its body (up to the next blank line).
    """
    lines = spec_text.splitlines()
    definition = re.compile(rf"^\s*{re.escape(name)}\s*(\(.*\))?\s*==")
    at = next((i for i, line in enumerate(lines) if definition.match(line)), None)
    if at is None:
        return None
    start = at
    while start > 0 and re.match(r"^\s*(\\\*|\(\*|\*)", lines[start - 1]):
        start -= 1
    end = at
    while end + 1 < len(lines) and lines[end + 1].strip():
        end += 1
    tags = [m.group(1) for line in lines[start:end + 1] for m in CITE_TAG.finditer(line)]
    return [cite for tag in tags for cite in re.split(r"[,\s]+", tag) if cite]


def requirement_ids(folder: Path | None) -> set[str] | None:
    """IDs that have a requirement page: the file stem of every Markdown file, upper-cased.
    None when there is no such folder."""
    if folder is None or not folder.is_dir():
        return None
    return {p.stem.upper() for p in markdown_files(folder)}


def dangling(cite: str, conf: Cites, pages: set[str] | None) -> str | None:
    """Why a cite leads nowhere, or None when it is fine or can't be checked."""
    if ID_FORM.match(cite):
        missing = pages is not None and cite.upper() not in pages
        return f"has no page in {conf.requirements}" if missing else None
    if "/" in cite and "://" not in cite and conf.requirements:
        base = conf.requirements.parent
        return None if (base / cite).exists() else f"doesn't exist under {base}"
    return None
