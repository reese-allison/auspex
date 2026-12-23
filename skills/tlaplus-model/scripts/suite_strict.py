"""The rules of `tlc_check.py suite --strict`: evidence the suite's author can't supply by hand.

On top of suite_audit.py's rules, strict mode

  - lets a rule go only when approved.json holds the same waiver with the same reason, and a person
    and a source for it,
  - wants every checked property broken by a planted bug, in the model where it passes,
  - refuses models too small to matter and cfg settings that change what TLC explores,
  - wants the pinned build of TLC, and no assumption about whole runs besides fairness,
  - runs checks it writes itself: does each left side of `=>` and `~>` ever happen, does each set a
    property speaks about ever have a member, and can any run meet the fairness conditions? These
    are the only rules here that cost a TLC run.
"""
from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Protocol

from suite_approved import Approved, behaviors, granted_waivers
from suite_audit import Audit, CheckResult, Problem, is_claim
from suite_manifest import SAFE_ARGS
from tla_cfg import CHECKING, Model, cfg_constants, cfg_names, claims, model_of, parse_cfg, without_sections
from tla_text import HOST_MODULES, PURE_MODULES, LeftSide
from tla_tokens import tokens

MIN_STATES = 50
# Operators that change what TLC explores, or that give a different answer on each run.
ENGINE = {"TLCSet", "TLCGet", "TLCGetOrDefault", "TLCGetAndSet", "RandomElement", "RandomSubset",
          "RandomSetOfSubsets", "TestRandomSetOfSubsets", "JavaTime", "PickSuccessor"}
ONE_ACTOR = re.compile(r"\{[^,{}]*\}|(\d+)\.\.\1")  # a set of one, or 1..1
NEVER = "AuspexNever"
MODULE = "AuspexGenerated"


class RunCheck(Protocol):
    """Runs one check of a generated module that extends the spec."""

    def __call__(self, name: str, module: str, cfg_text: str, expect: str) -> CheckResult: ...


@dataclass(frozen=True)
class Generated:
    """One run built from the spec, and what it was for."""

    run: CheckResult
    prop: str | None = None  # None for the fairness check
    left_side: str = ""

    def as_json(self) -> dict[str, object]:
        r = self.run
        return {"name": r.check.name, "property": self.prop, "left_side": self.left_side, "result": r.result,
                "ok": r.ok, "distinct_states": r.distinct_states, "log_file": r.log_file}


class Strict:
    def __init__(self, audit: Audit, approved: Approved | None, *, translated: bool = True,
                 unpinned: Sequence[str] = ()) -> None:
        self.unpinned = unpinned
        self.audit, self.spec, self.manifest = audit, audit.spec, audit.manifest
        self.mains, self.translated = audit.passing_main, translated
        self.waived = {key for key, why in granted_waivers(approved).items()
                       if self.manifest.waivers.get(key) == why}
        self.generated: list[Generated] = []
        # Each property, and the main check its evidence comes from.
        self.where = {p: self.home(p) or next(iter(self.homes(p).values())) for p in audit.checked()}

    def problems(self, run: RunCheck) -> list[Problem]:
        """Every broken rule that no approved waiver covers."""
        found = [*self.unapproved(), *self.audit.broken_rules(), *self.manifest_rules(), *self.check_rules(),
                 *self.what_tlc_explores(), *self.breakable(), *self.big_enough(), *self.same_model(),
                 *self.left_sides(run), *self.fairness(run)]
        return [p for p in found if not (p.key and p.key in self.waived)]

    # ----------------------------------------------------------------- the manifest
    def unapproved(self) -> Iterator[Problem]:
        for key, reason in self.manifest.waivers.items():
            yield Problem(f"waiver '{key}' isn't approved ({reason})", key)

    def manifest_rules(self) -> Iterator[Problem]:
        if self.unpinned:
            yield Problem(f"{', '.join(self.unpinned)} isn't the build Auspex is checked with, so nothing "
                          "vouches for its answers. setup_tla.py installs the right one", "tools:unpinned")
        if not (self.manifest.cites and self.manifest.cites.requirements):
            yield Problem("no cites.requirements: nothing ties the properties to requirement pages", "cites")
        if not self.translated:
            yield Problem("--no-translate with a PlusCal spec: the translation may not match the algorithm",
                          "translate")
        if not self.audit.checked():
            yield Problem("no main check has a property besides type invariants", "properties")

    # ----------------------------------------------------------------- one check at a time
    def check_rules(self) -> Iterator[Problem]:
        for r in self.audit.results:
            c = r.check
            if c.kind == "main" and not is_claim(c):
                yield Problem(f"main check '{c.name}' is expected to fail", f"expects_failure:{c.name}")
            if c.kind == "witness" and r.ok and not (r.result == "safety" and r.violated):
                yield Problem(f"witness '{c.name}' ends in {r.result}, not in a broken invariant, so it "
                              "shows no case", f"unnamed:{c.name}")
            args = [a for a in c.tlc_args if a.startswith("-") and a not in SAFE_ARGS]
            if args:
                yield Problem(f"'{c.name}' passes {' '.join(args)} to TLC, which can change what is explored",
                              f"args:{c.name}")
            s = parse_cfg(r.cfg_text)
            if c.deadlock_off_reason and "FALSE" in s.get("CHECK_DEADLOCK", []):
                yield Problem(f"'{c.name}' turns deadlock checking off ({c.deadlock_off_reason})",
                              f"deadlock:{c.name}")
            if is_claim(c) and r.ok and s.get("SYMMETRY"):
                sets = " ".join(s["SYMMETRY"])
                yield Problem(f"'{c.name}' uses SYMMETRY {sets}, which leaves states out",
                              f"narrowed:{c.name}")

    # ----------------------------------------------------------------- the spec
    def what_tlc_explores(self) -> Iterator[Problem]:
        for name in sorted((PURE_MODULES | HOST_MODULES) & self.spec.modules.keys()):
            yield Problem(f"{name}.tla beside the spec stands in for the library module {name}",
                          f"shadow:{name}")
        # Everywhere, not only under the properties: a type invariant or an ASSUME can switch TLC off too.
        words = {t.text for m in self.spec.modules.values() for t in m.toks}
        for op in sorted((words & ENGINE) - self.spec.defs.keys()):
            yield Problem(f"the spec uses {op}, which can change what TLC explores", f"engine:{op}")
        for name in behaviors([r.cfg_text for r in self.mains]):
            if assumed := self.spec.assumptions(name):
                yield Problem(f"{name} takes for granted what a liveness property has to show: "
                              f"{'; '.join(assumed)}. Say it with WF_ or SF_ on an action", f"assumes:{name}")

    def homes(self, prop: str) -> dict[Model, CheckResult]:
        """The passing main checks that check `prop`, by what they explore."""
        return {model_of(r.cfg_text): r for r in self.mains if prop in claims(r.cfg_text)}

    def home(self, prop: str) -> CheckResult | None:
        """A passing main check of `prop` in a model where a planted bug also breaks it."""
        homes = self.homes(prop)
        killers = [r for r in self.audit.caught if prop in r.violated and r.check.kind == "mutant"]
        return next((homes[m] for m in (model_of(k.cfg_text) for k in killers) if m in homes), None)

    def breakable(self) -> Iterator[Problem]:
        for prop in self.audit.checked():
            if self.home(prop) is None:
                yield Problem(f"no planted bug breaks {prop} in the same model it passes in, so nothing "
                              "shows it can fail", f"breakable:{prop}")

    def covering(self) -> list[CheckResult]:
        """The main checks the evidence comes from, one for each model."""
        return list({model_of(r.cfg_text): r for r in self.where.values()}.values())

    def big_enough(self) -> Iterator[Problem]:
        for r in self.covering():
            n = r.distinct_states or 0
            if n < MIN_STATES:
                yield Problem(f"'{r.check.name}' has {n} distinct states, under the minimum of {MIN_STATES}",
                              f"size:{r.check.name}")
            for constant in sorted(cfg_constants(r.cfg_text)):
                name = re.split("=|<-", constant)[0]
                if self.one_actor(name, constant[len(name):]):
                    yield Problem(f"{constant}: with fewer than two, nothing can interfere", f"one:{name}")

    def one_actor(self, name: str, given: str) -> bool:
        """Is this constant a set of one, or the number 1 that the spec counts its actors up to?"""
        value, seen = given.lstrip("=<-"), set[str]()
        while given.startswith("<-") and value in self.spec.defs and value not in seen:
            seen.add(value)
            value = "".join(t.text for t in self.spec.defs[value][0].body)
        if value in ("0", "1"):
            words = " ".join(t.text for m in self.spec.modules.values() for t in m.toks)
            counted = rf"(1 \.\.|0 \.\.(?= {name} - 1\b)) {name}(?!\w)"
            return re.search(rf"(?<!\S){counted}", words) is not None
        return ONE_ACTOR.fullmatch(value) is not None

    def same_model(self) -> Iterator[Problem]:
        """Same constants is not enough here: a witness may not run under another SPECIFICATION."""
        mains = {model_of(r.cfg_text) for r in self.mains}
        for r in self.audit.results:
            if r.check.kind != "main" and r.ok and model_of(r.cfg_text) not in mains:
                yield Problem(f"'{r.check.name}' explores a different model from every passing main check",
                              f"same_model:{r.check.name}")

    # ----------------------------------------------------------------- runs built from the spec
    def state(self) -> str:
        """All variables of the spec as one tuple, whatever its own `vars` says."""
        return "<<" + ", ".join(sorted(self.spec.own_variables())) + ">>"

    def reads_state(self, text: str) -> bool:
        return any(self.spec.mentions_state(t.text) for t in tokens(text) if t.kind == "id")

    def never(self, formula: str) -> str:
        """A module that says `formula` holds throughout."""
        return f"---- MODULE {MODULE} ----\nEXTENDS {self.spec.root}\n{NEVER} ==\n  {formula}\n====\n"

    def left_sides(self, run: RunCheck) -> Iterator[Problem]:
        """`A => B` says nothing when A never happens, so ask TLC for a run where it does. The same for
        "for all x in S" when S is always empty."""
        for prop in self.where:
            for i, side in enumerate(self.spec.left_sides(prop), 1):
                if self.reads_state(side.text):
                    yield from self.left_side(f"left side {i} of {prop}", prop, side, run)

    def left_side(self, name: str, prop: str, side: LeftSide, run: RunCheck) -> Iterator[Problem]:
        cfg = without_sections(self.where[prop].cfg_text, (*CHECKING, "SYMMETRY"))
        if side.action:
            module = self.never(f"[][{side.formula}]_{self.state()}")
            got = run(name, module, f"{cfg}PROPERTY {NEVER}\n", "liveness")
        else:
            got = run(name, self.never(side.formula), f"{cfg}INVARIANT {NEVER}\n", "safety")
        self.generated.append(Generated(got, prop, side.text))
        if got.result == "pass":
            yield Problem(f"the left side of {prop} never happens ({side.text}), so {prop} holds without "
                          "saying anything", f"vacuous:{prop}")
        elif not got.ok:
            yield Problem(f"couldn't check whether the left side of {prop} ever happens ({side.text}): TLC "
                          f"said {got.result}", f"vacuous:{prop}")

    def fairness(self, run: RunCheck) -> Iterator[Problem]:
        """Every liveness property holds when no run is fair, so look for one that is."""
        for r in self.covering():
            if not cfg_names(parse_cfg(r.cfg_text), "PROPERTY"):
                continue
            cfg = without_sections(r.cfg_text, (*CHECKING, "SYMMETRY"))
            state = self.state()
            got = run("fairness can be met", self.never(f"[]<>(FALSE /\\ {state} = {state})"),
                      f"{cfg}PROPERTY {NEVER}\n", "liveness")
            self.generated.append(Generated(got))
            if got.result == "pass":
                yield Problem("no run of the spec meets its fairness conditions, so every liveness property "
                              "holds without saying anything", "fairness")
            elif not got.ok:
                yield Problem("couldn't check that the fairness conditions can be met: TLC said "
                              f"{got.result}", "fairness")
