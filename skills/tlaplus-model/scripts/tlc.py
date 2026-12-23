#!/usr/bin/env python3
"""Parse (SANY) then model-check (TLC) a spec, save the log and trace, summarize the result.

  tlc.py Spec.tla [--config MC.cfg] [--out DIR] [--sany-only] [--pcal] [-- extra TLC args]

  --config F   TLC config (default: <Spec>.cfg next to the spec)
  --out DIR    where tlc.log, cex.json, trace.md go (default: <spec dir>/.tlc-out/<cfg name>)
  --sany-only  parse and level-check only (fast inner loop while writing)
  --pcal       translate PlusCal first (pcal.trans -nocfg)
  --workers N  TLC worker threads (default: one per core)
  --allow-host-access  let the spec load modules that run commands or read and write files
  after --     passed to TLC verbatim, e.g. -- -simulate num=100000 -depth 60

Exit code is TLC's: 0 ok, 10 assumption/postcondition false, 11 deadlock, 12 invariant,
13 temporal or action property, 14 assert/eval error, 150 parse/semantic error.
2 = usage/tooling error, also a crash of this script.

SANY only parses, so it runs first, and TLC doesn't start when SANY loaded a module that this
script didn't see in the spec.

Works on Windows, macOS and Linux. Needs only Python 3.9+ and Java 11+.
"""
from __future__ import annotations

import argparse
import contextlib
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from parse_tlc_trace import trace_table
from setup_tla import unpinned
from tla_env import (
    SetupError,
    add_host_flag,
    classpath,
    find_java,
    inside,
    jar_path,
    make_run_folder,
    no_java,
    read_text,
    run_script,
    tolerant_output,
    tools_dir,
)
from tla_text import PURE_MODULES, Spec, host_note

SETUP = Path(__file__).resolve().parent / "setup_tla.py"
PARSE_ERROR = 150

MESSAGES = {
    0: "no violation",
    10: "ASSUME or POSTCONDITION false (trace rejected?)",
    11: "deadlock",
    12: "invariant violated",
    13: "temporal/action property violated",
    14: "evaluation/assert error",
    150: "parse/config error",
    151: "parse/config error",
    152: "parse/config error",
    153: "parse/config error",
}
SUMMARY_LINE = re.compile(
    r"^Error:|violated|states generated|depth of the complete|Finished in|Warning:"
)
SUMMARY_LINES = 20
# SANY names every module it loads: `Parsing file /x/M.tla`, with ` (jar:...)` after it for a library module.
PARSED = re.compile(r"^Parsing file (.+?\.tla)( \(jar:.*\))?\s*$", re.M)
# SANY ends with 0 when a formula has the wrong level, such as `x''` or a prime in an invariant.
LEVEL_ERROR = re.compile(r"^\*\*\* Errors: [1-9]", re.M)
JAVA_FAILED = re.compile(r"^.*(?:UnsupportedClassVersionError|Could not find or load main class).*$", re.M)


@dataclass(frozen=True)
class Tla:
    """Java with the TLA+ jars on its classpath, run from the spec's folder."""

    java: str
    classpath: str
    folder: Path

    def command(self, *args: str) -> list[str]:
        return [self.java, "-cp", self.classpath, *args]

    def run(self, *args: str) -> int:
        return subprocess.run(self.command(*args), cwd=self.folder, check=False).returncode

    def capture(self, *args: str) -> tuple[int, str]:
        r = subprocess.run(self.command(*args), cwd=self.folder, check=False, capture_output=True,
                           text=True, errors="replace")
        return r.returncode, r.stdout + r.stderr

    def log(self, log: Path, *args: str) -> int:
        with log.open("w", encoding="utf-8", errors="replace") as fh:
            return subprocess.run([self.java, "-XX:+UseParallelGC", *self.command(*args)[1:]],
                                  cwd=self.folder, check=False, stdout=fh,
                                  stderr=subprocess.STDOUT).returncode


def find_tla(folder: Path) -> Tla:
    tools = tools_dir()
    java = find_java(tools)
    if not java:
        raise SetupError(f"{no_java()} ({SETUP})")
    jar = jar_path(tools)
    if not jar.is_file():
        named = [v for v in ("TLA2TOOLS_JAR", "TLA2TOOLS") if os.environ.get(v)]
        where = f"{named[0]} points at" if named else "looked for"
        raise SetupError(f"tla2tools.jar not found ({where} {jar}); run {SETUP}")
    path = classpath(jar, jar.parent, tools)
    warn_unpinned(path)
    return Tla(java, path, folder)


def warn_unpinned(path: str) -> None:
    """Say which jars of a classpath aren't the builds Auspex is checked with."""
    other = unpinned(map(Path, path.split(os.pathsep)))
    if other:
        print(f"warning: {', '.join(other)} isn't the build Auspex is checked with, so nothing vouches for "
              "its answers. setup_tla.py installs the right one", file=sys.stderr)


def check_loaded(printed: str, spec: Spec, folder: Path, *, allow_host: bool) -> None:
    """Compare the modules SANY says it loaded with the ones Spec read. Host access and every other
    check go by what Spec read, so when the two differ nothing may run."""
    if failed := JAVA_FAILED.search(printed):
        raise SetupError(f"Java can't start the TLA+ tools: {failed.group().strip()}")
    strange = []
    for file, from_jar in PARSED.findall(printed):
        name = Path(file).stem
        known = name in PURE_MODULES if from_jar else (
            name in spec.modules and Path(file).resolve().parent == folder.resolve())
        if not known and not allow_host:
            strange.append(name)
    if strange:
        raise SetupError(f"the TLA+ parser loads {', '.join(strange)}, which these scripts don't see in "
                         f"{spec.root}.tla or don't know. {host_note(strange)}")


def parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    extra: list[str] = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(
        prog="tlc.py",
        description="Run SANY then TLC on a spec and summarize the result.",
    )
    ap.add_argument("spec", help="the .tla file")
    ap.add_argument("--config", help="TLC config (default: <Spec>.cfg next to the spec)")
    ap.add_argument("--out", help="output dir (default: <spec dir>/.tlc-out/<cfg name>)")
    ap.add_argument("--sany-only", action="store_true", help="parse and level-check only")
    ap.add_argument("--pcal", action="store_true", help="translate PlusCal first")
    ap.add_argument("--workers", default="auto", help="TLC worker threads (default: one per core)")
    add_host_flag(ap)
    return ap.parse_args(argv), extra


def translate(tla: Tla, spec: Path) -> bool:
    old = inside(spec.parent, spec.with_suffix(".old"))  # the translator keeps the spec as it was there
    if tla.run("pcal.trans", "-nocfg", spec.name) != 0:
        return False
    old.unlink(missing_ok=True)
    return True


def resolve_config(cfg: str | None, spec_dir: Path, module: str) -> Path:
    if not cfg:
        return spec_dir / f"{module}.cfg"
    p = Path(cfg)
    if p.is_absolute():
        return p
    # The bash original resolved the config next to the spec; keep that first.
    if (spec_dir / p).is_file():
        return spec_dir / p
    return Path.cwd() / p


def parses(tla: Tla, spec: Path, *, allow_host: bool) -> bool:
    """Run SANY. Print only its complaints, not the list of modules it read."""
    code, printed = tla.capture("tla2sany.SANY", spec.name)
    check_loaded(printed, Spec(spec), spec.parent, allow_host=allow_host)
    if code == 0 and not LEVEL_ERROR.search(printed):
        return True
    for line in printed.splitlines():
        if line and not line.startswith(("Parsing file", "Semantic processing", "Linting of", "Picked up ")):
            print(line)
    print("RESULT: parse/semantic error (SANY)")
    return False


def model_check(tla: Tla, spec: Path, cfg: Path, out: Path, extra: list[str]) -> int:
    """Run TLC, print the lines of its log that matter, and write trace.md for a counterexample."""
    log, states = (inside(spec.parent, out / name) for name in ("tlc.log", "states"))
    make_run_folder(out)
    cex, trace = out / "cex.json", out / "trace.md"
    cex.unlink(missing_ok=True)
    trace.unlink(missing_ok=True)
    code = tla.log(log, "tlc2.TLC", "-config", str(cfg),
                   "-metadir", str(states), "-dumpTrace", "json", str(cex), *extra, spec.name)
    shutil.rmtree(states, ignore_errors=True)
    for f in spec.parent.glob(f"{spec.stem}_TTrace_*"):  # trace-explorer files TLC leaves behind
        with contextlib.suppress(OSError):
            f.unlink()

    text = read_text(log)
    shown = [line for line in text.splitlines()
             if SUMMARY_LINE.search(line) and not line.startswith("Error: The behavior up to")]
    for line in shown[:SUMMARY_LINES]:
        print(line)
    print(f"RESULT: exit {code} - {MESSAGES.get(code, 'TLC error (see log)')}")
    print(f"LOG:    {log}")

    # The log keeps TLA+ text as TLC printed it ({a, b}, model values bare); TLC's JSON dump
    # writes sets as lists and model values as strings. So read the log when it has the
    # trace, and fall back to the JSON dump.
    if not re.search(r"^State 1:", text, re.M):
        text = read_text(cex) if cex.is_file() else ""
    table = trace_table(text, spec) if text else None
    if table:
        trace.write_text(table + "\n", encoding="utf-8")
        print(f"TRACE:  {trace}")
        print(table)
    return code


def check(ns: argparse.Namespace, extra: list[str]) -> int:
    spec = Path(ns.spec)
    if not spec.is_file():
        raise SetupError(f"spec not found: {spec}")
    spec = spec.resolve()
    hosts = Spec(spec).host_modules()
    if hosts and not ns.allow_host_access:
        raise SetupError(host_note(hosts))
    tla = find_tla(spec.parent)
    if ns.pcal and not translate(tla, spec):
        return PARSE_ERROR
    if not parses(tla, spec, allow_host=ns.allow_host_access):
        return PARSE_ERROR
    if ns.sany_only:
        print("RESULT: SANY ok")
        return 0
    cfg = resolve_config(ns.config, spec.parent, spec.stem)
    if not cfg.is_file():
        raise SetupError(f"config not found: {cfg}")
    out = Path(ns.out).resolve() if ns.out else spec.parent / ".tlc-out" / cfg.stem
    return model_check(tla, spec, cfg, out, ["-workers", ns.workers, *extra])


if __name__ == "__main__":
    tolerant_output()
    sys.exit(run_script(lambda: check(*parse_args(sys.argv[1:]))))
