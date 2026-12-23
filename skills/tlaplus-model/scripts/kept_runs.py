"""The verdicts of TLC runs, kept as they come, so that a script which was stopped goes on where it was.

`mutate.py run` always keeps them, so `stage.py finish check` takes over what you ran by hand. The suite
does it for `stage.py` only, which deletes the file once the stage has passed or failed.

One file in `.tlc-runs/` holds the verdicts of one set of inputs: `made_from` is a digest of all that
decides how those runs end, and a file made from anything else counts for nothing. A verdict whose log is
gone or edited doesn't count either.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import TypedDict

from suite_audit import CheckResult
from suite_manifest import Check
from suite_report import file_digest
from tla_env import make_run_folder

FORMAT = 1
SUITE_FILE = Path(".tlc-runs") / "kept-suite.json"
# These say what was wrong with the run, not with the spec. "error" can be a TLC that was killed.
NO_VERDICT = ("setup_error", "translate_error", "error")


class Row(TypedDict):
    """A CheckResult without its Check, and the log as it was."""

    result: str
    ok: bool
    note: str
    exit_code: int | None
    distinct_states: int | None
    violated: list[str]
    cfg_text: str
    log_file: str
    at_start: bool
    actions: Mapping[str, int]
    seconds: float
    log: tuple[str, str]  # its full path and digest


def sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def made_by(jars: Iterable[Path]) -> list[str]:
    """Digests of what gives the verdicts: the jars and the scripts."""
    return [file_digest(p) for p in (*jars, *sorted(Path(__file__).resolve().parent.glob("*.py")))]


def key(check: Check) -> str:
    """The run a verdict belongs to. mutate.py has line numbers in its names, which a new comment moves."""
    return sha(repr(replace(check, index=0, name="" if check.own_edit else check.name)))


class Kept:
    def __init__(self, path: Path, made_from: str, *, again: bool = False) -> None:
        self.path, self.made_from = path, made_from
        self.rows: dict[str, Row] = {} if again else self._read()

    def _read(self) -> dict[str, Row]:
        try:
            doc = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        good = isinstance(doc, dict) and (doc.get("format"), doc.get("made_from")) == (FORMAT, self.made_from)
        rows: dict[str, Row] = doc["rows"] if good else {}
        return rows

    def logs(self) -> set[Path]:
        return {Path(r["log"][0]) for r in self.rows.values()}

    def find(self, check: Check) -> CheckResult | None:
        r = self.rows.get(key(check))
        if r is None:
            return None
        log = Path(r["log"][0])
        if not log.is_file() or file_digest(log) != r["log"][1]:
            return None
        here = r["log_file"] if Path(r["log_file"]).resolve() == log else str(log)
        return CheckResult(check, r["result"], r["ok"], r["note"], r["exit_code"], r["distinct_states"],
                           r["violated"], r["cfg_text"], here, r["at_start"], r["actions"], r["seconds"])

    def add(self, r: CheckResult) -> None:
        if r.result in NO_VERDICT:
            return
        log = Path(r.log_file).resolve()
        self.rows[key(r.check)] = Row(
            result=r.result, ok=r.ok, note=r.note, exit_code=r.exit_code, distinct_states=r.distinct_states,
            violated=list(r.violated), cfg_text=r.cfg_text, log_file=r.log_file, at_start=r.at_start,
            actions=r.actions, seconds=r.seconds, log=(str(log), file_digest(log)))
        make_run_folder(self.path.parent)
        half = self.path.with_suffix(".part")  # whoever stops the script may do it right here
        half.unlink(missing_ok=True)
        half.write_text(json.dumps({"format": FORMAT, "made_from": self.made_from, "rows": self.rows}),
                        encoding="utf-8")
        half.replace(self.path)
