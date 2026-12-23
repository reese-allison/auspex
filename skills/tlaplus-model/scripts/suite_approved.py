"""What a person approved must still be what is checked.

approved.json is written by `stage.py approve` and `stage.py answer`:

  {"format": 1, "reader": 1, "properties": {"OneHolder": {"digest": "sha256:...", "definition": "..."}},
   "spec": "Lease.tla", "behavior": {"Spec": {"digest": "sha256:...", "definition": "..."}},
   "bounds": [["MaxToken=3", "Workers={w1,w2}"]], "waivers": {"<key>": "<reason>"},
   "answers": {"Q1": {"question": "sha256:...", "choice": "a"}},
   "approvals": [{"by": "ann", "source": "PR 12", "assumed": false, "items": ["waiver:<key>", "Q1"], ...}]}

A value counts as approved when the newest record that lists it has a name and a source and isn't
assumed. Nothing here can check that the name is true: whoever can write this file can write any
name in it. A caller that doesn't trust the folder keeps the file elsewhere and passes `--approved FILE`.

`reader` is the version of the TLA+ reader that made the digests (tla_text.READER). A file without it
is from reader 1.

What the file holds is compared with the suite in every mode, assumed or not.
"""
from __future__ import annotations

import copy
import json
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict, cast

from suite_audit import Audit, CheckResult
from tla_cfg import BEHAVIOR, cfg_constants, cfg_names, cfg_overrides, claims, parse_cfg
from tla_env import SetupError
from tla_text import READER, Spec

FORMAT = 1


class ApprovedProperty(TypedDict, total=False):
    kind: str
    meaning: str
    cites: list[str]
    digest: str
    definition: str


class ApprovedBehavior(TypedDict):
    digest: str
    definition: str


class Answer(TypedDict):
    question: str  # a digest of the question and its choices
    choice: str


class Approval(TypedDict, total=False):
    stage: str
    by: str
    source: str  # where to look the decision up
    at: str
    assumed: bool
    items: list[str]


class Approved(TypedDict, total=False):
    """approved.json."""

    format: int
    reader: int
    properties: dict[str, ApprovedProperty]
    behavior: dict[str, ApprovedBehavior]
    bounds: list[list[str]]
    waivers: dict[str, str]
    left_out: dict[str, str]
    requirements: dict[str, str]
    purpose: str
    assumptions: str
    fairness: list[str]
    not_traced: list[str]
    spec: str
    answers: dict[str, Answer]
    approvals: list[Approval]


SHAPES: dict[str, type] = {
    "properties": dict, "behavior": dict, "bounds": list, "waivers": dict, "left_out": dict,
    "requirements": dict, "purpose": str, "assumptions": str, "fairness": list, "not_traced": list,
    "spec": str, "answers": dict, "approvals": list}
# An approved item goes by an id: `purpose`, or `behavior:Spec` for one entry of a table. A property
# has two, for what SPEC.md says about it and for how the spec defines it. An answer goes by `Q1`.
TABLES = {"behavior": "behavior", "waiver": "waivers", "left_out": "left_out"}
PROPERTY_PARTS = {"property": ("kind", "meaning", "cites"), "definition": ("digest", "definition")}
WHOLE = ("requirements", "purpose", "assumptions", "fairness", "not_traced", "spec", "bounds")


def load_approved(path: Path) -> Approved:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SetupError(f"error: can't read the approved file: {e}") from e
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise SetupError(f"error: {path} isn't an approved.json this version reads (format {FORMAT})")
    if doc.get("reader", 1) != READER:
        raise SetupError(f"{path} holds digests from version {doc['reader']} of the TLA+ reader, and this is "
                         f"version {READER}. That they differ says nothing about the spec. Use the Auspex "
                         "that wrote the file, or have the definitions approved again")
    wrong = [key for key, shape in SHAPES.items() if key in doc and not isinstance(doc.get(key), shape)]
    if wrong:
        raise SetupError(f"error: {path}: {', '.join(wrong)} doesn't have the shape stage.py writes")
    return cast("Approved", doc)


# --------------------------------------------------------------------------- who approved what
def held(doc: Approved) -> Iterator[str]:
    """The id of everything the file holds."""
    raw = cast("Mapping[str, Mapping[str, Mapping[str, object]]]", doc)
    for name, entry in raw.get("properties", {}).items():
        yield from (f"{kind}:{name}" for kind, parts in PROPERTY_PARTS.items() if entry.keys() & set(parts))
    for kind, table in TABLES.items():
        yield from (f"{kind}:{name}" for name in raw.get(table, {}))
    yield from raw.get("answers", {})
    yield from (key for key in WHOLE if key in raw)


def newest(doc: Approved) -> dict[str, Approval]:
    """The last record of each item."""
    return {item: x for x in doc.get("approvals", []) for item in x.get("items", [])}


def undecided(doc: Approved) -> list[str]:
    """What the file holds that no person is on record for: assumed, or without a name or a source."""
    records = newest(doc)
    return sorted(i for i in held(doc) if not (
        (x := records.get(i)) and x.get("by") and x.get("source") and not x.get("assumed")))


def without(doc: Approved, items: Collection[str]) -> Approved:
    """The document as if these had never been approved."""
    raw = cast("dict[str, dict[str, dict[str, object]]]", copy.deepcopy(doc))
    for item in items:
        kind, _, name = item.partition(":")
        if kind in PROPERTY_PARTS:
            entry = raw["properties"][name]
            raw["properties"][name] = {k: v for k, v in entry.items() if k not in PROPERTY_PARTS[kind]}
        elif kind in TABLES:
            raw[TABLES[kind]].pop(name)
        elif kind in WHOLE:
            raw.pop(kind)
        else:
            raw["answers"].pop(item)
    return cast("Approved", raw)


def granted_waivers(doc: Approved | None) -> dict[str, str]:
    """The waivers a person is on record for. One that nobody decided never counts."""
    if not doc:
        return {}
    nobody = undecided(doc)
    return {key: why for key, why in doc.get("waivers", {}).items() if f"waiver:{key}" not in nobody}


# --------------------------------------------------------------------------- is it still what is checked?
@dataclass(frozen=True)
class Difference:
    """`id` is the one stage.py uses when it asks a person to approve the change."""

    id: str
    message: str

    def as_json(self) -> dict[str, str]:
        return {"id": self.id, "message": self.message}


def bounds(cfg_text: str, spec: Spec) -> list[str]:
    """The constants of a cfg. One set with `<-` carries the definition it points at."""
    swaps = cfg_overrides(cfg_text)
    plain = [c for c in cfg_constants(cfg_text) if c.split("<-")[0] not in swaps]
    return sorted(plain + [f"{a}<-{spec.text(b) or b}" for a, b in swaps.items()])


def behaviors(cfg_texts: Sequence[str]) -> list[str]:
    """The names these cfgs give as SPECIFICATION, or INIT and NEXT."""
    return list(dict.fromkeys(name for text in cfg_texts for key in BEHAVIOR
                              for name in cfg_names(parse_cfg(text), key)))


def differences(approved: Approved, audit: Audit) -> list[Difference]:
    """Differences between what was approved and what this suite checks."""
    passing, spec, name = audit.passing_main, audit.spec, audit.manifest.spec.name
    out = [*property_differences(approved, passing, spec, name)]
    if approved.get("spec", name) != name:
        out.append(Difference("spec", f"the suite checks {name}, but {approved['spec']} was approved"))
    out += behavior_differences(approved, passing, spec)
    have = [bounds(r.cfg_text, spec) for r in passing]
    out += [Difference("bounds", f"no passing main check uses the approved bounds {', '.join(sorted(want))}")
            for want in approved.get("bounds", []) if sorted(want) not in have]
    return out


def property_differences(approved: Approved, passing: Sequence[CheckResult], spec: Spec,
                         spec_name: str) -> Iterator[Difference]:
    checked = {n for r in passing for n in claims(r.cfg_text)}
    for name, want in approved.get("properties", {}).items():
        if name not in spec.defs:
            yield Difference(f"property:{name}",
                             f"approved property {name} is no longer defined in {spec_name}")
            continue
        if name not in checked:
            yield Difference(f"property:{name}",
                             f"approved property {name} isn't checked by any passing main check")
        if want.get("digest") and spec.digest(name) != want["digest"]:
            yield Difference(f"definition:{name}",
                             f"approved property {name} changed since it was approved: it, or something it "
                             "rests on, has a different definition (stage.py status shows both)")


def behavior_differences(approved: Approved, passing: Sequence[CheckResult],
                         spec: Spec) -> Iterator[Difference]:
    known = approved.get("behavior", {})
    for name, want in known.items():
        if name not in spec.defs or spec.digest(name) != want.get("digest"):
            yield Difference(f"behavior:{name}", f"approved behavior {name} changed since it was approved")
    for r in passing if known else []:
        for name in behaviors([r.cfg_text]):
            if name not in known:
                yield Difference(f"behavior:{name}",
                                 f"'{r.check.name}' checks the behavior {name}, which wasn't approved")
