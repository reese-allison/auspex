"""What a suite run leaves behind: which files and tools it rests on, and the --json document."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from requirement_pages import RequirementPage, requirement_pages
from setup_tla import unpinned
from suite_approved import Difference, behaviors
from suite_audit import CITE_TAG, Audit, CheckResult, Problem
from suite_manifest import Manifest
from suite_strict import Generated
from tla_env import read_text
from tla_text import Spec
from tla_tokens import blank_comments
from tlc_output import tlc_version

RESULT_FORMAT = 1  # of the --json file; README.md says what may change without a new number
SRC_LINE = re.compile(rb"^[ \t]*\\\*[ \t]*src:.*\n", re.M)
PLUGIN = Path(__file__).resolve().parents[3] / ".claude-plugin" / "plugin.json"


def file_digest(path: Path) -> str:
    """SHA-256 of a file. Text is read with \\n line ends, so a Windows checkout matches, and a
    spec without its `\\* src:` tags, which conform adds without changing what was checked."""
    data = path.read_bytes()
    if b"\0" not in data[:4096]:
        data = data.replace(b"\r\n", b"\n")
        if path.suffix == ".tla":
            bare = SRC_LINE.sub(b"", data)
            # Inside a comment block such a line can end it (`\\* src: *)`), and then it counts.
            data = bare if code_lines(bare) == code_lines(data) else data
    return "sha256:" + hashlib.sha256(data).hexdigest()


def code_lines(data: bytes) -> list[str]:
    return [x for x in blank_comments(data.decode("utf-8", "replace")).splitlines() if x.strip()]


def input_files(manifest: Manifest) -> list[Path]:
    """The manifest, the spec's modules and the configs."""
    files = {manifest.path, *(m.path for m in Spec(manifest.spec).modules.values())}
    return sorted(files | {manifest.spec.parent / str(c.cfg) for c in manifest.checks if c.cfg_text is None})


def cited_pages(manifest: Manifest) -> list[RequirementPage]:
    """The requirement pages the spec or cites.map cites. The folder may hold other specs' pages."""
    conf = manifest.cites
    if not conf or not conf.requirements or not conf.requirements.is_dir():
        return []
    cites = [*CITE_TAG.findall(read_text(manifest.spec)), *(c for row in conf.by_name.values() for c in row)]
    ids = set(re.split(r"[,\s]+", " ".join(cites).upper()))
    return [p for p in requirement_pages(conf.requirements) if p.id in ids]


def relative(path: Path, folder: Path) -> str:
    """`path` seen from `folder`, with / on every system."""
    return os.path.relpath(path, folder).replace(os.sep, "/")


def input_digests(manifest: Manifest) -> dict[str, str]:
    """Every project file the suite's verdict rests on. Of a requirement page, what it asks for."""
    folder = manifest.path.parent
    return {**{relative(f, folder): file_digest(f) for f in input_files(manifest)},
            **{relative(p.path, folder): p.digest for p in cited_pages(manifest)}}


def plugin_version() -> str | None:
    try:
        return str(json.loads(PLUGIN.read_text(encoding="utf-8"))["version"])
    except (OSError, ValueError, KeyError):
        return None


def tool_info(classpath: str, results: Sequence[CheckResult]) -> dict[str, object]:
    """Which tools produced these results, so a later run can tell whether they are the same."""
    jars = [Path(p) for p in classpath.split(os.pathsep)]
    logs = (Path(r.log_file) for r in results if r.log_file)
    versions = (tlc_version(read_text(f)) for f in logs)
    other = unpinned(jars)
    return {"auspex": plugin_version(), "tlc": next(filter(None, versions), None),
            "python": sys.version.split(maxsplit=1)[0], "jars": {j.name: file_digest(j) for j in jars},
            "pinned": {j.name: j.name not in other for j in jars}}


@dataclass
class SuiteReport:
    """Everything one suite run found."""

    audit: Audit
    strict: bool
    started: str
    seconds: float
    tools: dict[str, object]
    inputs: dict[str, str]
    problems: list[str]
    approved: Path | None = None
    frozen: list[Difference] = field(default_factory=list)
    strict_problems: list[Problem] = field(default_factory=list)
    generated: list[Generated] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems and all(r.ok for r in self.audit.results)

    def definitions(self) -> dict[str, str]:
        """A digest of each checked property and behavior, with all it rests on."""
        spec = self.audit.spec
        names = [*self.audit.checked(), *behaviors([r.cfg_text for r in self.audit.passing_main])]
        return {n: spec.digest(n) for n in names if n in spec.defs}

    def as_json(self) -> dict[str, object]:
        manifest = self.audit.manifest
        return {
            "format": RESULT_FORMAT, "spec": relative(manifest.spec, manifest.path.parent), "ok": self.ok,
            "strict": self.strict, "started": self.started, "seconds": self.seconds, "tools": self.tools,
            "inputs": self.inputs, "definitions": self.definitions(),
            "approved": file_digest(self.approved) if self.approved else None,
            "results": [r.as_json() for r in self.audit.results],
            "generated": [g.as_json() for g in self.generated],
            "audit_problems": self.problems,
            "frozen_problems": [d.as_json() for d in self.frozen],
            "strict_problems": [{"key": p.key, "message": p.message} for p in self.strict_problems],
            "uncited_requirements": self.audit.uncited_requirements(),
            "waivers": manifest.waivers,
        }

    def write(self, out: Path) -> None:
        doc = self.as_json()
        for r in (r for key in ("results", "generated") for r in rows(doc, key)):
            log = Path(str(r.get("log_file") or ""))
            if log.parent.resolve() == out.resolve().parent:  # a kept folder can be moved
                r["log_file"] = log.name
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def rows(doc: dict[str, object], key: str) -> list[dict[str, object]]:
    value = doc.get(key)
    return value if isinstance(value, list) else []
