"""Read trace.json and trace files, and refuse what the spec can't have done. Used by trace_check.py.

Everything wrong with an input is a SetupError, raised before TLC runs.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from itertools import accumulate
from pathlib import Path

from tla_cfg import CFG_KEYWORDS, WORD, fits_cfg
from tla_env import SetupError, read_text
from tla_text import Spec
from tla_tokens import blank_comments, nesting, tokens

TRACE_FORMAT = 1  # of the trace files (assets/trace/FORMAT.md)
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# Words a free action's quantifier may use besides the spec's own.
PLAIN = {"DOMAIN", "SUBSET", "UNION", "TRUE", "FALSE", "BOOLEAN", "Nat", "Int", "Len", "Cardinality"}

INFINITE = {"Nat", "Int"}  # sets TLC can't run through, so a cfg may give them a smaller value


@dataclass(frozen=True)
class Event:
    """One line of a trace: a step the code took."""

    action: str
    args: dict[str, object] = field(default_factory=dict)
    vars: dict[str, object] = field(default_factory=dict)

    def as_json(self) -> dict[str, object]:
        return {"action": self.action, "args": self.args, "vars": self.vars}


@dataclass(frozen=True)
class Config:
    """trace.json."""

    spec: str
    constants: dict[str, str | int] = field(default_factory=dict)
    sets: Sequence[str] = ()
    free_actions: Sequence[str] = ()
    free_budget: int = 0
    next: str = "Next"  # the spec's next-state relation

    def expressions(self) -> dict[str, str]:
        """The constants whose value TLC's config has no form for. A module has to define them."""
        return {name: str(value) for name, value in self.constants.items() if not fits_cfg(str(value))}


# --------------------------------------------------------------------------- reading the inputs
def part(event: dict[str, object], key: str, where: str) -> dict[str, object]:
    value = event.get(key, {})
    if not isinstance(value, dict):
        raise SetupError(f"{where}: \"{key}\" must be a JSON object of name: value")
    return value


def is_header(line: object) -> bool:
    return isinstance(line, dict) and "auspex_trace" in line


def read_header(path: Path) -> dict[str, object]:
    """The header line of a trace, or {} for a file from before there was one."""
    first = next((line for line in read_text(path).splitlines() if line.strip()), "")
    try:
        doc = json.loads(first)
    except json.JSONDecodeError:
        return {}
    return doc if is_header(doc) else {}


def read_step(line: str, where: str) -> Event | None:
    """One line of a trace, or None for its header."""
    try:
        ev = json.loads(line)
    except json.JSONDecodeError as e:
        raise SetupError(f"{where}: not JSON ({e})") from e
    if is_header(ev):
        if ev["auspex_trace"] != TRACE_FORMAT:
            raise SetupError(f"{where}: trace format {ev['auspex_trace']}, but this script reads "
                             f"{TRACE_FORMAT}")
        return None
    if not isinstance(ev, dict) or not isinstance(ev.get("action"), str):
        raise SetupError(f"{where}: each line needs an \"action\" string")
    return Event(ev["action"], part(ev, "args", where), part(ev, "vars", where))


def read_trace(path: Path) -> list[Event]:
    if not path.is_file():
        raise SetupError(f"trace not found: {path}")
    events: list[Event] = []
    for n, line in enumerate(read_text(path).splitlines(), 1):
        if not line.strip():
            continue
        event = read_step(line, f"{path}:{n}")
        if event:
            events.append(event)
        elif events:
            raise SetupError(f"{path}:{n}: a second header: this file holds more than one trace")
    return events


def closed(text: str) -> bool:
    """Does each bracket close, and none that isn't open? Then brackets around it hold all of it."""
    depths = list(accumulate((nesting(t) for t in tokens(text)), initial=0))
    return min(depths) == depths[-1] == 0


def read_constants(raw: object, path: Path) -> dict[str, str | int]:
    if isinstance(raw, dict) and all(isinstance(v, (str, int)) and not isinstance(v, bool)
                                     for v in raw.values()):
        for name, value in raw.items():  # they are pasted into a cfg or a module, one to a line
            text = str(value)
            if not NAME.match(name) or "\n" in text or blank_comments(text) != text or not closed(text):
                raise SetupError(f"{path}: constant {name!r} must be a name with a one-line value, and its "
                                 "brackets must close")
            more = [w for w in WORD.findall(text) if w in CFG_KEYWORDS]
            if more:
                raise SetupError(f"{path}: the value of {name} holds {', '.join(more)}, which TLC would read "
                                 "as another line of its config")
        return raw
    raise SetupError(f"{path}: \"constants\" must map each constant to a TLA+ expression string")


def read_names(raw: object, key: str, path: Path) -> list[str]:
    if isinstance(raw, list) and all(isinstance(x, str) for x in raw):
        return raw
    raise SetupError(f"{path}: \"{key}\" must be a list of strings"
                     + (" (TLA+ expressions)" if key == "free_actions" else ""))


def read_budget(raw: object, path: Path) -> int:
    if isinstance(raw, str) and raw.strip().isdecimal():
        return int(raw)
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    raise SetupError(f"{path}: \"free_budget\" must be a whole number, 0 or more")


def load_config(path: Path) -> Config:
    """Read trace.json and check the shape of each field it may hold."""
    if not path.is_file():
        raise SetupError(f"trace config not found: {path}")
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise SetupError(f"{path} is not valid JSON: {e}") from e
    if not isinstance(cfg, dict) or not isinstance(cfg.get("spec"), str) or not cfg["spec"]:
        raise SetupError(f"{path} needs \"spec\": the .tla file next to it")
    free = read_names(cfg.get("free_actions", []), "free_actions", path)
    step = cfg.get("next", "Next")
    if not isinstance(step, str) or not NAME.match(step):
        raise SetupError(f"{path}: \"next\" must be the name of the spec's next-state relation")
    return Config(
        spec=cfg["spec"],
        constants=read_constants(cfg.get("constants", {}), path),
        sets=read_names(cfg.get("sets", []), "sets", path),
        free_actions=free,
        free_budget=read_budget(cfg.get("free_budget", 1 if free else 0), path),
        next=step,
    )


def find_traces(given: Iterable[Path]) -> list[Path]:
    """The trace files named on the command line, with each folder replaced by what it holds."""
    traces = []
    for t in given:
        found = sorted(t.glob("*.ndjson")) if t.is_dir() else [t]
        if not found:
            raise SetupError(f"{t}: folder holds no .ndjson traces")
        traces += [f.resolve() for f in found]
    return traces


# --------------------------------------------------------------------------- the spec's names
def action_params(spec: Spec, action: str) -> Sequence[str]:
    """Parameter names of an action definition, in order. [] for no parameters."""
    if action not in spec.defs:
        raise SetupError(f"action {action} is not defined in the spec")
    return spec.defs[action][0].params


def spec_actions(spec: Spec, cfg: Config, name: str) -> list[str]:
    """The actions that make up the next-state relation."""
    actions = spec.next_actions(cfg.next)
    if not actions:
        raise SetupError(f"{name} has no next-state relation {cfg.next} made of named actions; name it in "
                         "trace.json as \"next\"")
    return actions


def actions_in(expr: str, spec: Spec, actions: Sequence[str]) -> set[str] | None:
    """The actions a free_actions entry names, or None when it says anything besides an action of
    the spec with its quantifiers."""
    toks = tokens(expr)
    if "\n" in expr or any(t.text in ("'", "UNCHANGED", "\\A") for t in toks):
        return None
    words = [t.text for t in toks]
    bound = {t.text for before, t, after in zip(["", *words], toks, [*words[1:], ""])
             if t.kind == "id" and before in ("\\E", ",") and after in ("\\in", ",")}
    names = {t.text for t in toks if t.kind == "id" and not t.text.isdigit()} - bound - PLAIN
    here = names & set(actions)
    harmless = {n for n in names & spec.defs.keys() if not any(d.primes for d in spec.defs[n])}
    return here if here and names <= here | spec.constants | spec.variables | harmless else None


def check_constants(path: Path, cfg: Config, spec: Spec) -> None:
    """A value for any other name would replace a definition: a guard of the spec, or what the trace
    module compares the log with."""
    strange = sorted(cfg.constants.keys() - spec.constants - INFINITE)
    if strange:
        raise SetupError(f"{path}: \"constants\" names {', '.join(strange)}, which isn't a constant of the "
                         "spec")
    loose = sorted(spec.constants - cfg.constants.keys())
    if loose:
        raise SetupError(f"{path}: no value for the constants {', '.join(loose)}")


def free_actions(path: Path, cfg: Config, spec: Spec, actions: Sequence[str]) -> set[str]:
    """The spec's actions the code can't log.

    Anything else in the list would let trace.json invent a step that makes a bad trace legal, or
    call an operator the trace module loads to read the log (IOUtils can run commands).
    """
    used: set[str] = set()
    for expr in cfg.free_actions:
        here = actions_in(expr, spec, actions)
        if here is None:
            raise SetupError(f"{path}: free_actions entry {expr!r} must be one of the spec's actions "
                             f"({', '.join(actions)}) with its quantifiers, as written in the next-state "
                             "relation")
        used |= here
    return used


def check_event(event: Event, spec: Spec, actions: Sequence[str]) -> str | None:
    """What is wrong with the names in one logged step, or None."""
    params = action_params(spec, event.action)
    if event.action not in actions:
        return (f"{event.action} isn't part of the next-state relation, so the spec never takes it (its "
                f"actions: {', '.join(actions)})")
    extra = [x for x in event.args if x not in params]
    missing = [x for x in params if x not in event.args]
    if extra or missing:
        return (f"args must be the action's parameters ({', '.join(params) or 'none'})"
                + (f"; unknown: {', '.join(extra)}" if extra else "")
                + (f"; missing: {', '.join(missing)}" if missing else ""))
    variables = spec.own_variables()
    unknown = [v for v in event.vars if v not in variables]
    if unknown:
        return (f"{', '.join(unknown)} is not a variable of the spec "
                f"(it has: {', '.join(sorted(variables)) or 'none found'})")
    return None


def check_names(spec: Spec, trace: Path, events: list[Event], actions: Sequence[str]) -> None:
    """Every logged action, argument and variable must exist in the spec.

    A typo would otherwise be silent (an unknown variable is never compared) or would show
    up as a refused step that has nothing to do with the code's behavior.
    """
    if not events:
        raise SetupError(f"{trace} has no steps, so it shows nothing. Was AUSPEX_TRACE set "
                         "while the code ran, and does the code call step()?")
    for n, event in enumerate(events, 1):
        where = f"{trace} step {n} ({event.action})"
        try:
            problem = check_event(event, spec, actions)
        except SetupError as e:
            raise SetupError(f"{where}: {e}") from e
        if problem:
            raise SetupError(f"{where}: {problem}")
