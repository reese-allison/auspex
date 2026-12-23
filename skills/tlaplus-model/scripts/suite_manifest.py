"""Read checks.json, the manifest of a TLC check suite, and refuse one that can't mean what it says.

Everything wrong with a manifest is a SetupError, raised before TLC runs.
"""
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from tla_env import SetupError, inside, read_text
from tlc_output import VIOLATIONS

# "action" is for a mutant aimed at an action property ([][A]_v). TLC ends with the same exit code for
# those as for a temporal property (13), and "action" and "liveness" are met by either.
EXPECT_VALUES = VIOLATIONS | {"pass", "violation"}
KINDS = {"main", "witness", "mutant"}
DEFAULT_TIMEOUT, LONGEST_TIMEOUT = 900, 3600
# The TLC options a manifest may pass, and the value each one takes. Others swap the config, hide a
# deadlock or write files where they like.
SAFE_ARGS = dict.fromkeys(("-coverage", "-fp", "-fpmem", "-fpbits", "-seed", "-maxSetSize", "-checkpoint"),
                          r"-?\d+(\.\d+)?")
ALLOWED_ARGS = {**SAFE_ARGS, "-depth": r"\d+", "-simulate": r"num=\d+", "-lncheck": "default|final|seqfinal"}
# JVM options a manifest may set. Others (-javaagent, -XX:OnError=...) can run programs.
SAFE_JAVA_OPT = re.compile(r"-(Xmx|Xms|Xss)\d+[kKmMgG]?|-XX:\+Use\w+GC|-XX:MaxDirectMemorySize=\d+[kKmMgG]?"
                           r"|-XX:MaxRAMPercentage=[\d.]+")


class Fields:
    """One JSON object of the manifest, read field by field with messages that say where it is."""

    def __init__(self, raw: object, where: str) -> None:
        if not isinstance(raw, dict):
            raise SetupError(f"error: {where} must be a JSON object, not {type(raw).__name__}")
        self.raw: dict[str, object] = raw
        self.where = where

    def bad(self, key: str, want: str) -> SetupError:
        return SetupError(f"error: {self.where}: {key} must be {want}")

    def text(self, key: str) -> str | None:
        value = self.raw.get(key)
        if value is None or isinstance(value, str):
            return value
        raise self.bad(key, "a string")

    def texts(self, key: str) -> list[str]:
        """A list of strings. One string alone counts as a list of one."""
        value = self.raw.get(key)
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        if isinstance(value, list) and all(isinstance(x, str) for x in value):
            return value
        raise self.bad(key, "a list of strings")

    def whole(self, key: str, unit: str = "") -> int | None:
        value = self.raw.get(key)
        if value is None:
            return None
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().isdecimal():
            return int(value)
        raise self.bad(key, f"a whole number{unit}")

    def section(self, key: str) -> Fields:
        value = self.raw.get(key)
        return Fields({} if value is None else value, f"{self.where}: {json.dumps(key)}")


@dataclass(frozen=True)
class Mutation:
    """Text to replace in a copy of the spec. `old` must occur exactly once."""

    old: str
    new: str
    file: str | None = None  # None: the suite's own spec


@dataclass(frozen=True)
class Check:
    """One TLC run and what it must show."""

    name: str
    kind: str = "main"
    expect: str = "pass"
    cfg: str | None = None
    cfg_text: str | None = None
    cfg_append: Sequence[str] = ()
    mutate: Sequence[Mutation] = ()
    targets: Sequence[str] = ()
    expect_property: str | None = None
    min_distinct_states: int | None = None
    timeout: int = DEFAULT_TIMEOUT
    deadlock_off_reason: str | None = None
    tlc_args: Sequence[str] = ()
    index: int = 1
    retranslate: bool = False  # set by mutate.py to translate PlusCal for an unmutated run
    own_edit: bool = False  # set by mutate.py: the edit is one of its operators, not somebody's text


@dataclass(frozen=True)
class Purpose:
    statement: str = ""
    properties: Sequence[str] = ()


@dataclass(frozen=True)
class Cites:
    requirements: Path | None = None
    by_name: dict[str, list[str]] = field(default_factory=dict)  # the manifest's cites.map


@dataclass(frozen=True)
class Manifest:
    path: Path
    spec: Path
    checks: Sequence[Check]
    waivers: dict[str, str] = field(default_factory=dict)
    purpose: Purpose = field(default_factory=Purpose)
    cites: Cites | None = None
    jar: str | None = None
    java_opts: Sequence[str] = ()
    plant_bugs_in: str | None = None

    def bug_model(self) -> Check | None:
        """The main check mutate.py plants its bugs in: the one the manifest names, else the first that has
        its config in a file."""
        return next((c for c in self.checks if c.kind == "main" and c.expect == "pass" and c.cfg
                     and self.plant_bugs_in in (None, c.name)), None)

    def unsafe_settings(self) -> list[str]:
        """Settings in the manifest itself that would run code of its author's choosing."""
        jar = [f'"jar": {self.jar}'] if self.jar else []
        return jar + [f"java option {o}" for o in self.java_opts if not SAFE_JAVA_OPT.fullmatch(o)]


# --------------------------------------------------------------------------- one check
def parse_mutations(fields: Fields) -> list[Mutation]:
    raw = fields.raw.get("mutate") or []
    good = isinstance(raw, list) and all(
        isinstance(m, dict) and isinstance(m.get("old"), str) and isinstance(m.get("new"), str)
        and isinstance(m.get("file", ""), str) for m in raw)
    if not isinstance(raw, list) or not good:
        raise fields.bad("mutate", 'a list of {"old": "...", "new": "..."} objects (with an optional "file")')
    return [Mutation(m["old"], m["new"], m.get("file")) for m in raw]


def refuse_empty_evidence(check: Check, *, expect_given: bool) -> None:
    """Stop a check that would count as evidence without showing anything."""
    where = f"error: check '{check.name}'"
    if check.kind == "witness" and check.expect == "pass":
        raise SetupError(f"{where}: a witness has to fail to show its case is reached. Say which "
                         "failure it expects, usually \"expect\": \"safety\"")
    if check.kind == "mutant" and not expect_given:
        raise SetupError(f"{where}: a mutant needs \"expect\": the failure its planted bug must cause")
    if check.kind != "mutant" and check.mutate:
        raise SetupError(f"{where}: a {check.kind} check runs the spec as written; only a mutant can "
                         "have \"mutate\"")
    if "-deadlock" in check.tlc_args:
        raise SetupError(f"{where} passes -deadlock. Use CHECK_DEADLOCK FALSE in its cfg plus "
                         "'deadlock_off_reason' instead, so the choice is recorded.")
    refused = refused_args(check.tlc_args)
    if refused:
        raise SetupError(f"{where} passes {' '.join(refused)}. Allowed are {', '.join(ALLOWED_ARGS)}, each "
                         "with its value (-simulate num=100000): others would make TLC check something the "
                         "suite doesn't see, or write files")


def refused_args(args: Sequence[str]) -> list[str]:
    """The TLC arguments that aren't an allowed option followed by a value of its kind."""
    out, rest = [], list(args)
    while rest:
        option, value = rest.pop(0), rest[0] if rest else ""
        if option in ALLOWED_ARGS and re.fullmatch(ALLOWED_ARGS[option], value):
            rest.pop(0)
        else:
            out.append(option)
    return out


def parse_check(raw: object, index: int) -> Check:
    name = Fields(raw, f"check {index}").text("name") or f"check-{index}"
    fields = Fields(raw, f"check '{name}'")
    timeout = fields.whole("timeout", " of seconds")
    if timeout is not None and not 1 <= timeout <= LONGEST_TIMEOUT:
        raise fields.bad("timeout", f"from 1 to {LONGEST_TIMEOUT} seconds")
    check = Check(
        name=name,
        kind=fields.text("kind") or "main",
        expect=fields.text("expect") or "pass",
        cfg=fields.text("cfg"),
        cfg_text=fields.text("cfg_text"),
        cfg_append=fields.texts("cfg_append"),
        mutate=parse_mutations(fields),
        targets=fields.texts("targets"),
        expect_property=fields.text("expect_property"),
        min_distinct_states=fields.whole("min_distinct_states"),
        timeout=DEFAULT_TIMEOUT if timeout is None else timeout,
        deadlock_off_reason=fields.text("deadlock_off_reason"),
        tlc_args=fields.texts("tlc_args"),
        index=index,
    )
    if check.kind not in KINDS:
        raise fields.bad("kind", f"one of {sorted(KINDS)}, not {check.kind!r}")
    if check.expect not in EXPECT_VALUES:
        raise fields.bad("expect", f"one of {sorted(EXPECT_VALUES)}")
    if check.cfg is None and check.cfg_text is None:
        raise SetupError(f"error: check '{name}' needs 'cfg' or 'cfg_text'")
    refuse_empty_evidence(check, expect_given="expect" in fields.raw)
    return check


def check_files(checks: Sequence[Check], spec: Path) -> None:
    """Stop before running anything if a check names a cfg or mutation file that isn't there."""
    seen: set[str] = set()
    for c in checks:
        if c.name in seen:
            raise SetupError(f"error: two checks are named '{c.name}'; give each a different name")
        seen.add(c.name)
        if c.cfg_text is None and not (spec.parent / str(c.cfg)).is_file():
            raise SetupError(f"error: check '{c.name}': cfg not found: {spec.parent / str(c.cfg)}")
        for m in c.mutate:
            if m.file and m.file != Path(m.file).name:
                raise SetupError(f"error: check '{c.name}': a mutation's \"file\" is the name of a file "
                                 f"beside the spec, not a path: {m.file}")
            target = inside(spec.parent, spec.parent / (m.file or spec.name))
            if not target.is_file() or target.suffix not in (".tla", ".cfg"):
                raise SetupError(f"error: check '{c.name}': mutation file not found next to the spec: "
                                 f"{target}")


# --------------------------------------------------------------------------- the whole manifest
def parse_waivers(fields: Fields) -> dict[str, str]:
    """A waiver turns a rule off, so each one has to say why."""
    waivers = {}
    for key, reason in fields.section("waivers").raw.items():
        if not isinstance(reason, str) or not reason.strip():
            raise SetupError(f"error: {fields.where}: waiver {json.dumps(key)} needs a reason in words")
        waivers[key] = reason
    return waivers


def parse_cites(fields: Fields, folder: Path) -> Cites | None:
    if not fields.raw.get("cites"):
        return None
    cites = fields.section("cites")
    by_name = cites.section("map")
    requirements = cites.text("requirements")
    pages = inside(folder, folder / requirements).resolve() if requirements else None
    if pages in folder.resolve().parents:
        raise cites.bad("requirements", "the folder of the requirement pages, and this folder holds the "
                        f"manifest and more: {requirements}")
    return Cites(pages, {name: by_name.texts(name) for name in by_name.raw})


def load_manifest(path: Path) -> Manifest:
    path = path.resolve()
    if not path.is_file():
        raise SetupError(f"error: manifest not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise SetupError(f"error: {path} is not valid JSON: {e}") from e
    if not isinstance(raw, dict):
        raise SetupError(f"error: {path} must hold a JSON object with \"spec\" and \"checks\"")
    fields = Fields(raw, str(path))
    name = fields.text("spec")
    if not name:
        raise SetupError(f"error: {path} needs \"spec\": the .tla file, relative to the manifest")
    checks = raw.get("checks", [])
    if not isinstance(checks, list):
        raise fields.bad('"checks"', "a list")
    purpose = fields.section("purpose")
    manifest = Manifest(
        path=path,
        spec=(path.parent / name).resolve(),
        checks=[parse_check(c, i) for i, c in enumerate(checks, 1)],
        waivers=parse_waivers(fields),
        purpose=Purpose(purpose.text("statement") or "", purpose.texts("properties")),
        cites=parse_cites(fields, path.parent),
        jar=fields.text("jar"),
        java_opts=fields.texts("java_opts"),
        plant_bugs_in=fields.text("plant_bugs_in"),
    )
    if not manifest.spec.is_file():
        raise SetupError(f"error: spec not found: {manifest.spec}")
    if not manifest.checks:
        raise SetupError("error: manifest has no checks")
    if manifest.plant_bugs_in and not manifest.bug_model():
        raise fields.bad("plant_bugs_in", "the name of a main check that expects a pass and has a \"cfg\" "
                         f"file, not {manifest.plant_bugs_in!r}")
    check_files(manifest.checks, manifest.spec)
    return manifest


def effective_cfg(check: Check, spec_dir: Path) -> str:
    """The cfg text a check runs with."""
    text = check.cfg_text if check.cfg_text is not None else read_text(spec_dir / str(check.cfg))
    if check.cfg_append:
        text = text.rstrip("\n") + "\n" + "\n".join(check.cfg_append) + "\n"
    return text
