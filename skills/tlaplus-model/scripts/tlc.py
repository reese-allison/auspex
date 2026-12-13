#!/usr/bin/env python3
"""Parse (SANY) then model-check (TLC) a spec, save the log and trace, summarize the result.

  tlc.py Spec.tla [--config MC.cfg] [--out DIR] [--sany-only] [--pcal] [-- extra TLC args]

  --config F   TLC config (default: <Spec>.cfg next to the spec)
  --out DIR    where tlc.log, cex.json, trace.md go (default: <spec dir>/.tlc-out/<cfg name>)
  --sany-only  parse and level-check only (fast inner loop while writing)
  --pcal       translate PlusCal first (pcal.trans -nocfg)
  after --     passed to TLC verbatim, e.g. -- -simulate num=100000 -depth 60

Exit code is TLC's: 0 ok, 10 assumption/postcondition false, 11 deadlock, 12 invariant,
13 temporal or action property, 14 assert/eval error, 150 parse/semantic error.
2 = usage/tooling error.

Works on Windows, macOS and Linux. Needs only Python 3.9+ and Java 11+.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

MESSAGES = {
    0: "no violation",
    10: "ASSUME or POSTCONDITION false (trace rejected?)",
    11: "deadlock",
    12: "invariant violated",
    13: "temporal/action property violated",
    14: "evaluation/assert error",
}
SUMMARY_LINE = re.compile(
    r"^Error:|violated|states generated|depth of the complete|Finished in|Warning:"
)


def tools_dir() -> Path:
    """Where setup_tla.py puts the jars and the portable JRE."""
    for var in ("AUSPEX_TOOLS", "PROOF_SKILLS_TOOLS"):
        if os.environ.get(var):
            return Path(os.environ[var]).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "auspex"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "auspex"


def find_java(tools: Path) -> str | None:
    """Java on PATH if it runs, else the portable JRE from setup_tla.py --with-jre."""
    java = shutil.which("java")
    if java:
        try:
            if subprocess.run([java, "-version"], capture_output=True).returncode == 0:
                return java
        except OSError:
            pass
    exe = "java.exe" if os.name == "nt" else "java"
    jre = tools / "jre"
    if jre.is_dir():
        for p in sorted(jre.rglob(exe)):
            if p.parent.name == "bin" and p.is_file():
                return str(p)
    return None


def jar_path(tools: Path) -> Path:
    """tla2tools.jar: $TLA2TOOLS when set, else the one in the tools dir."""
    return Path(os.environ.get("TLA2TOOLS") or tools / "tla2tools.jar")


def classpath(tools: Path) -> str | None:
    jar = jar_path(tools)
    if not jar.is_file():
        return None
    parts = [str(jar)]
    deps = tools / "CommunityModules-deps.jar"
    if deps.is_file():
        parts.append(str(deps))
    return os.pathsep.join(parts)  # ";" on Windows, ":" elsewhere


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
    ns = ap.parse_args(argv)
    return ns, extra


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


def tolerant_output() -> None:
    """Print characters the console can't show as "?" instead of crashing.

    A Windows console or pipe often uses a code page such as cp1252, which has no "⚠".
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv: list[str]) -> int:
    tolerant_output()
    try:
        ns, extra = parse_args(argv)
    except SystemExit as e:  # argparse error or --help
        return 0 if e.code == 0 else 2

    spec = Path(ns.spec)
    if not spec.is_file():
        print(f"spec not found: {spec}", file=sys.stderr)
        return 2
    spec = spec.resolve()
    spec_dir, spec_file, module = spec.parent, spec.name, spec.stem

    tools = tools_dir()
    java = find_java(tools)
    if not java:
        print(f"no Java found; run {HERE / 'setup_tla.py'} --with-jre", file=sys.stderr)
        return 2
    cp = classpath(tools)
    if not cp:
        where = "TLA2TOOLS points at" if os.environ.get("TLA2TOOLS") else "looked for"
        print(f"tla2tools.jar not found ({where} {jar_path(tools)}); run {HERE / 'setup_tla.py'}",
              file=sys.stderr)
        return 2

    def java_run(args: list[str], **kw) -> subprocess.CompletedProcess:
        return subprocess.run([java, *args], cwd=spec_dir, **kw)

    if ns.pcal:
        if java_run(["-cp", cp, "pcal.trans", "-nocfg", spec_file]).returncode != 0:
            return 150

    sany = java_run(["-cp", cp, "tla2sany.SANY", spec_file],
                    capture_output=True, text=True, errors="replace")
    if sany.returncode != 0:
        for line in (sany.stdout + sany.stderr).splitlines():
            if not line.startswith(("Parsing file", "Semantic processing", "Picked up ")):
                print(line)
        print("RESULT: parse/semantic error (SANY)")
        return 150
    if ns.sany_only:
        print("RESULT: SANY ok")
        return 0

    cfg = resolve_config(ns.config, spec_dir, module)
    if not cfg.is_file():
        print(f"config not found: {cfg}", file=sys.stderr)
        return 2
    out = Path(ns.out).resolve() if ns.out else spec_dir / ".tlc-out" / cfg.stem
    out.mkdir(parents=True, exist_ok=True)
    cex, trace_md, log = out / "cex.json", out / "trace.md", out / "tlc.log"
    for f in (cex, trace_md):
        f.unlink(missing_ok=True)

    with open(log, "w", encoding="utf-8", errors="replace") as fh:
        rc = java_run(
            ["-XX:+UseParallelGC", "-cp", cp, "tlc2.TLC", "-workers", "auto",
             "-config", str(cfg), "-metadir", str(out / "states"),
             "-dumpTrace", "json", str(cex), *extra, spec_file],
            stdout=fh, stderr=subprocess.STDOUT,
        ).returncode
    shutil.rmtree(out / "states", ignore_errors=True)
    for f in spec_dir.glob(f"{module}_TTrace_*"):  # trace-explorer files TLC leaves behind
        try:
            f.unlink()
        except OSError:
            pass

    if rc in MESSAGES:
        msg = MESSAGES[rc]
    elif 150 <= rc <= 153:
        msg = "parse/config error"
    else:
        msg = "TLC error (see log)"

    text = log.read_text(encoding="utf-8", errors="replace")
    shown = [l for l in text.splitlines()
             if SUMMARY_LINE.search(l) and not l.startswith("Error: The behavior up to")]
    for line in shown[:20]:
        print(line)
    print(f"RESULT: exit {rc} - {msg}")
    print(f"LOG:    {log}")

    has_cex = cex.is_file() and cex.stat().st_size > 0
    if has_cex or re.search(r"^State 1:", text, re.M):
        # The log keeps TLA+ text as TLC printed it ({a, b}, model values bare); TLC's JSON dump
        # writes sets as lists and model values as strings. So read the log when it has the
        # trace, and fall back to the JSON dump.
        src = log if re.search(r"^State 1:", text, re.M) else cex
        # The child writes UTF-8 whatever the console's code page, so trace.md keeps "⚠".
        parsed = subprocess.run(
            [sys.executable, str(HERE / "parse_tlc_trace.py"), str(src), "--spec", str(spec)],
            capture_output=True, encoding="utf-8", errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        if parsed.returncode == 0:
            trace_md.write_text(parsed.stdout, encoding="utf-8")
            print(f"TRACE:  {trace_md}")
            print(parsed.stdout, end="")
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
