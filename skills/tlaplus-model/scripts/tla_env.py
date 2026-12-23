"""Where the TLA+ tools are, and console output that never crashes. Shared by every script here."""
from __future__ import annotations

import argparse
import contextlib
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path

TLC_JAR = "tla2tools.jar"
COMMUNITY_JAR = "CommunityModules-deps.jar"
COMMUNITY_VAR = "COMMUNITY_MODULES_JAR"
OLDEST_JAVA = 11
RUN_FOLDERS = (".tlc-out", ".tlc-runs")  # what tlc.py and tlc_check.py write beside a spec
HOST_FLAG = "--allow-host-access"  # the switch every script that starts TLC on a user's spec has


class SetupError(Exception):
    """The inputs or the tools can't be used. Scripts print the message and exit 2."""


def tools_dir() -> Path:
    """Where setup_tla.py puts the jars and the portable JRE."""
    for var in ("AUSPEX_TOOLS", "PROOF_SKILLS_TOOLS"):
        if os.environ.get(var):
            return Path(os.environ[var]).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "auspex"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "auspex"


def program_path(name: str) -> str | None:
    """Where a program on PATH is. On Windows the current folder is searched first, and a cloned repo
    can hold a java.exe: that one comes back as `.\\java.EXE`, and isn't taken."""
    found = shutil.which(name)
    return found if found and Path(found).is_absolute() else None


def java_version(java: str) -> int:
    """The major version, or 0 when it doesn't run."""
    try:
        r = subprocess.run([java, "-version"], capture_output=True, text=True, errors="replace", check=False)
    except OSError:
        return 0
    m = re.search(r'version "(?:1\.)?(\d+)', r.stderr + r.stdout)
    return int(m.group(1)) if m and r.returncode == 0 else 0


def find_java(tools: Path) -> str | None:
    """Java on PATH if TLC can use it, else the portable JRE from setup_tla.py --with-jre."""
    java = program_path("java")
    if java and java_version(java) >= OLDEST_JAVA:
        return java
    exe = "java.exe" if os.name == "nt" else "java"
    jre = tools / "jre"
    if jre.is_dir():
        for p in sorted(jre.rglob(exe)):
            if p.parent.name == "bin" and p.is_file():
                return str(p)
    return None


def no_java() -> str:
    """Why find_java found nothing, and what to do."""
    java = program_path("java")
    old = java_version(java) if java else 0
    found = (f"Java {old} is on PATH, and TLC needs {OLDEST_JAVA} or newer" if old
             else f"no Java {OLDEST_JAVA}+ found")
    return f"{found}. Install one, or run setup_tla.py --with-jre for a portable copy"


def jar_path(tools: Path) -> Path:
    """tla2tools.jar: $TLA2TOOLS_JAR or $TLA2TOOLS when set, else the one in the tools dir. Every script asks
    here, so that one run can't use two builds."""
    return Path(os.environ.get("TLA2TOOLS_JAR") or os.environ.get("TLA2TOOLS") or tools / TLC_JAR)


def community_path(*folders: Path) -> Path | None:
    """CommunityModules-deps.jar: $COMMUNITY_MODULES_JAR when set, else the one in the first of `folders`
    that has it."""
    given = os.environ.get(COMMUNITY_VAR)
    places = [Path(given)] if given else [folder / COMMUNITY_JAR for folder in folders]
    return next((p for p in places if p.is_file()), None)


def classpath(jar: Path, *folders: Path) -> str:
    """The jar plus the CommunityModules one, if there is one."""
    community = community_path(*folders)
    if not community and os.environ.get(COMMUNITY_VAR):
        raise SetupError(f"{COMMUNITY_VAR} points at {os.environ[COMMUNITY_VAR]}, and there is no such file")
    return os.pathsep.join(str(p) for p in (jar, community) if p)  # ";" on Windows, ":" elsewhere


def inside(folder: Path, path: Path) -> Path:
    """`path`, safe to write to, to empty or to delete. SetupError when it goes through a link on its
    way from `folder`: git checks links out, so a cloned repo can point one at any file of the user's.

    A path that isn't under `folder` at all was given by the person who runs the script, and is theirs
    to choose.
    """
    path = Path(os.path.normpath(Path.cwd() / path))
    links = [path] if path.is_symlink() else []
    for p in path.parents:
        if p.exists() and p.samefile(folder):
            if links:
                raise SetupError(f"{links[-1]} is a link, so using it would reach files somewhere else. "
                                 "Delete the link and run this again")
            break
        if p.is_symlink():
            links.append(p)
    return path


def make_run_folder(folder: Path) -> None:
    """Make a folder for the logs of a run. One in `.tlc-out` or `.tlc-runs` is kept out of git: a user's repo
    doesn't list those two."""
    folder.mkdir(parents=True, exist_ok=True)
    for p in (folder, *folder.parents):
        if p.name in RUN_FOLDERS:
            inside(p, p / ".gitignore").write_text("*\n", encoding="utf-8")


def run_script(main: Callable[[], int]) -> int:
    """Run a script's main. Python ends a crash with 1, which here means "checked, and it failed": use 2."""
    try:
        return main()
    except SetupError as e:
        print(f"error: {str(e).removeprefix('error: ')}", file=sys.stderr)
    except Exception:
        traceback.print_exc()
    return 2


def tolerant_output() -> None:
    """Print characters the console can't show as "?" instead of crashing.

    A Windows console or pipe often uses a code page such as cp1252, which has no "⚠".
    """
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")


def add_host_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(HOST_FLAG, action="store_true", help="let the spec load modules that run commands or "
                        "touch files (IOUtils, Json, CSV...)")


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def read_spec(path: Path) -> str:
    """The text of a .tla file. TLC and these scripts have to read the same characters, so no guessing."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise SetupError(f"{path.name} isn't UTF-8 (byte {e.start}); save it as UTF-8") from e


@contextlib.contextmanager
def scratch_dir(prefix: str) -> Iterator[Path]:
    """A temporary folder. What can't be deleted is left behind: on Windows a TLC run that was
    stopped may still hold a file open."""
    path = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
