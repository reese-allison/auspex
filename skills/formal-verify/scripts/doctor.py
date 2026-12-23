#!/usr/bin/env python3
"""Report which formal-methods toolchains are available. Writes nothing.

  doctor.py [tools-dir] [--json]

tools-dir defaults to $AUSPEX_TOOLS, else %LOCALAPPDATA%\\auspex on Windows or
~/.cache/auspex elsewhere (the same place setup_tla.py installs to). Exits 1 when Java or
one of the two jars is missing, since no stage after the first can run without them. A jar that
isn't the pinned build is named as such, but it doesn't fail: only setup_tla.py --check does that.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from itertools import groupby
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tlaplus-model" / "scripts"))
from setup_tla import INSTALL_JAVA, load_pins, pin_state
from tla_env import (
    COMMUNITY_JAR,
    COMMUNITY_VAR,
    TLC_JAR,
    community_path,
    find_java,
    jar_path,
    no_java,
    program_path,
    run_script,
    tolerant_output,
    tools_dir,
)

COLOR = sys.stdout.isatty() and (os.name != "nt" or "WT_SESSION" in os.environ)
RESULT_FORMAT = 1  # of --json
SETUP = "run tlaplus-model/scripts/setup_tla.py, or if you have it, set AUSPEX_TOOLS to its folder or"


@dataclass(frozen=True)
class Tool:
    group: str
    name: str
    required: bool  # does a stage need it?
    found: bool
    detail: str  # what was found, or what to do about it


def tool(group: str, name: str, found: str | None, missing: str = "", *, required: bool = False) -> Tool:
    return Tool(group, name, required, bool(found), found or missing)


def first_line(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", check=False)
    except OSError:
        return ""
    # java -version prints to stderr, sometimes after a "Picked up JAVA_TOOL_OPTIONS" line.
    out = [line for line in (r.stdout + r.stderr).splitlines()
           if line.strip() and not line.startswith("Picked up ")]
    return out[0] if out else ""


def which_java(tools: Path) -> str | None:
    java = find_java(tools)
    if not java:
        return None
    return first_line([java, "-version"]) if java == program_path("java") else f"portable: {java}"


def program(name: str) -> str | None:
    """The version line of a program on PATH, or its path when it prints none."""
    path = program_path(name)
    return (first_line([path, "--version"]) or path) if path else None


def jar(path: Path | None, name: str) -> str | None:
    """Where the jar is, and whether it is the build Auspex is checked with."""
    if path is None:
        return None
    pin = load_pins()[name]
    state = pin_state(path, pin)
    if state == "missing":
        return None
    return f"{path} ({pin.version})" if state == "pinned" else f"{path} (not the pinned build {pin.version})"


def survey(tools: Path) -> list[Tool]:
    """Every tool, in the order it is printed."""
    return [
        tool("TLA+", "java", which_java(tools), f"{no_java()}. {INSTALL_JAVA}", required=True),
        # The same jar tlc.py uses: $TLA2TOOLS when set, else the one in the tools dir.
        tool("TLA+", "tla2tools.jar", jar(jar_path(tools), TLC_JAR), f"{SETUP} TLA2TOOLS_JAR to the file",
             required=True),
        tool("TLA+", "CommunityModules", jar(community_path(jar_path(tools).parent, tools), COMMUNITY_JAR),
             f"trace replay needs it; {SETUP} {COMMUNITY_VAR} to the file", required=True),
        tool("TLA+", "apalache-mc", program_path("apalache-mc"), "optional (symbolic/bounded checks)"),
        tool("TLA+", "quint", program("quint"), "optional: npm i -g @informalsystems/quint"),
        tool("Other", "python", f"{sys.version.split(maxsplit=1)[0]} ({sys.executable})", required=True),
        tool("Other", "git", program("git")),
    ]


def missing_tools(rows: list[Tool]) -> list[str]:
    return [t.name for t in rows if t.required and not t.found]


def what_to_do(rows: list[Tool]) -> str:
    """Each tool that is missing, and how to get it."""
    return "; ".join(f"{t.name}: {t.detail}" for t in rows if t.required and not t.found)


def print_survey(tools: Path, rows: list[Tool]) -> None:
    print(f"Tools dir: {tools}")
    for group, members in groupby(rows, key=lambda t: t.group):
        print(group)
        for t in members:
            tag, code = ("ok  ", "32") if t.found else ("miss", "33")
            print(f"  {f'{chr(27)}[{code}m{tag}{chr(27)}[0m' if COLOR else tag}  {t.name:<22} {t.detail}")
    missing = missing_tools(rows)
    if missing:
        print(f"Missing and required: {', '.join(missing)}")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tools", nargs="?", type=Path)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    tolerant_output()
    tools = a.tools.expanduser() if a.tools else tools_dir()
    rows = survey(tools)
    missing = missing_tools(rows)
    if a.json:
        print(json.dumps({"format": RESULT_FORMAT, "ok": not missing, "tools_dir": str(tools),
                          "missing": missing, "tools": [asdict(t) for t in rows]}, indent=2))
    else:
        print_survey(tools, rows)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(run_script(lambda: main(sys.argv[1:])))
