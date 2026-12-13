#!/usr/bin/env python3
"""Report which formal-methods toolchains are available. Writes nothing.

  doctor.py [tools-dir]

tools-dir defaults to $AUSPEX_TOOLS, else %LOCALAPPDATA%\\auspex on Windows or
~/.cache/auspex elsewhere (the same place setup_tla.py installs to).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

TLC_SCRIPTS = Path(__file__).resolve().parents[2] / "tlaplus-model" / "scripts"
sys.path.insert(0, str(TLC_SCRIPTS))
from tlc import find_java, tools_dir  # noqa: E402

COLOR = sys.stdout.isatty() and (os.name != "nt" or "WT_SESSION" in os.environ)


def tag(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if COLOR else text


def ok(name: str, detail: str) -> None:
    print(f"  {tag('ok  ', '32')}  {name:<22} {detail}")


def miss(name: str, detail: str) -> None:
    print(f"  {tag('miss', '33')}  {name:<22} {detail}")


def first_line(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    except OSError:
        return ""
    # java -version prints to stderr, sometimes after a "Picked up JAVA_TOOL_OPTIONS" line.
    out = [l for l in (r.stdout + r.stderr).splitlines()
           if l.strip() and not l.startswith("Picked up ")]
    return out[0] if out else ""


def main(argv: list[str]) -> int:
    tools = Path(argv[0]).expanduser() if argv else tools_dir()
    print(f"Tools dir: {tools}")

    print("TLA+")
    java = find_java(tools)
    if java and java == shutil.which("java"):
        ok("java", first_line([java, "-version"]))
    elif java:
        ok("java", f"portable: {java}")
    else:
        miss("java", "JDK 11+ (winget install EclipseAdoptium.Temurin.21.JRE / brew install --cask"
                     " temurin / apt install openjdk-21-jre-headless) or setup_tla.py --with-jre")
    # The same jar tlc.py uses: $TLA2TOOLS when set, else the one in the tools dir.
    jar = Path(os.environ["TLA2TOOLS"]) if os.environ.get("TLA2TOOLS") else tools / "tla2tools.jar"
    if jar.is_file():
        ok("tla2tools.jar", str(jar))
    else:
        miss("tla2tools.jar", "run tlaplus-model/scripts/setup_tla.py")
    deps = tools / "CommunityModules-deps.jar"
    if deps.is_file():
        ok("CommunityModules", str(deps))
    else:
        miss("CommunityModules", "optional; run tlaplus-model/scripts/setup_tla.py")
    apalache = shutil.which("apalache-mc")
    if apalache:
        ok("apalache-mc", apalache)
    else:
        miss("apalache-mc", "optional (symbolic/bounded checks)")
    quint = shutil.which("quint")
    if quint:
        ok("quint", first_line([quint, "--version"]))
    else:
        miss("quint", "optional: npm i -g @informalsystems/quint")

    print("Other")
    ok("python", f"{sys.version.split()[0]} ({sys.executable})")
    git = shutil.which("git")
    if git:
        ok("git", first_line([git, "--version"]))
    else:
        miss("git", "")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
