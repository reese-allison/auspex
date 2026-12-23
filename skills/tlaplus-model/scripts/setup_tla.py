#!/usr/bin/env python3
"""Install the pinned TLA+ tools into a user-level cache (no admin rights, nothing system-wide).

  setup_tla.py [--with-jre] [--dir DIR] [--from FOLDER]
  setup_tla.py --check [--dir DIR]
  setup_tla.py --repin

  --with-jre     if no Java 11+ is on PATH, download a portable Temurin 21 JRE into DIR
  --dir DIR      install location (default: $AUSPEX_TOOLS, else %LOCALAPPDATA%\\auspex on
                 Windows or ~/.cache/auspex elsewhere)
  --from FOLDER  copy the jars from FOLDER instead of downloading them (offline machines)
  --check        install nothing; say whether the jars in DIR are the pinned ones
  --repin        move the pins to the newest builds the TLA+ project keeps: download both jars, and
                 write their address, version and SHA-256 to tla_tools.json next to this script

tla_tools.json pins one build of each jar by SHA-256. A file with any other hash is refused and
nothing is installed. The portable JRE isn't pinned: it is whatever Temurin 21 release Adoptium serves
over HTTPS that day. The jars' address names a commit of the TLA+ project's own editor extension, which
keeps both jars in its repository, so the file behind it can't change. The TLC release page can't
be pinned: its v1.8.0 tla2tools.jar is replaced on every change to the main branch.

Afterwards tlc.py finds everything automatically. Works on Windows, macOS and Linux.
Exit code: 0 done (or, with --check, all pinned), 1 something is missing or refused.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tla_env import (
    COMMUNITY_JAR,
    TLC_JAR,
    SetupError,
    find_java,
    no_java,
    run_script,
    scratch_dir,
    tolerant_output,
    tools_dir,
)

PINS = Path(__file__).resolve().parent / "tla_tools.json"
# The repository of the TLA+ project that has both jars in its history. A path that names the commit
# always gives the same bytes; the releases of the tools themselves don't.
KEPT = "tlaplus/vscode-tlaplus"
JAR_URL = f"https://raw.githubusercontent.com/{KEPT}/{{commit}}/tools/{{jar}}"
NEWEST_COMMIT = f"https://api.github.com/repos/{KEPT}/commits?path=tools&per_page=1"
ADOPTIUM = "https://api.adoptium.net/v3/binary/latest/21/ga/{os}/{arch}/jre/hotspot/normal/eclipse"
INSTALL_JAVA = ("To install one: winget install EclipseAdoptium.Temurin.21.JRE on Windows, brew install"
                " --cask temurin on macOS, apt install openjdk-21-jre-headless on Debian and Ubuntu.")
TIMEOUT = 60  # seconds without a byte before a download gives up


# --------------------------------------------------------------------------- the pins
@dataclass(frozen=True)
class Pin:
    """The one build of a jar that Auspex is checked with."""

    version: str
    revision: str  # the upstream commit it was built from
    sha256: str
    urls: Sequence[str]  # tried in order: a file with another hash is refused, whatever its source


def load_pins(path: Path = PINS) -> dict[str, Pin]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {jar: Pin(p["version"], p["revision"], p["sha256"], tuple(p["urls"])) for jar, p in raw.items()}


def save_pins(pins: dict[str, Pin], path: Path = PINS) -> None:
    text = json.dumps({jar: asdict(pin) for jar, pin in pins.items()}, indent=2) + "\n"
    path.write_bytes(text.encode("utf-8"))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def pin_state(jar: Path, pin: Pin) -> str:
    """"pinned", "missing" or "other build"."""
    if not jar.is_file():
        return "missing"
    return "pinned" if sha256(jar) == pin.sha256 else "other build"


def unpinned(jars: Iterable[Path]) -> list[str]:
    """The names of the jars that are none of the pinned builds."""
    pinned = {pin.sha256 for pin in load_pins().values()}
    return [jar.name for jar in jars if sha256(jar) not in pinned]


# --------------------------------------------------------------------------- getting files
def download(url: str, dest: Path) -> str:
    """Download over HTTPS. Returns the address it was served from, after redirects."""
    if not url.startswith("https://"):
        raise SetupError(f"refusing to download over anything but https: {url}")
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as r, dest.open("wb") as fh:
            served = str(r.geturl())
            if not served.startswith("https://"):
                raise SetupError(f"refusing {url}: it was passed on to {served}, which isn't https")
            shutil.copyfileobj(r, fh)
            return served
    except OSError as e:  # URLError, HTTPError, timeouts and dropped connections
        raise SetupError(f"can't download {url}: {e}") from e


def fetch_jar(name: str, pin: Pin, source: Path | None, scratch: Path) -> Path:
    """Get a jar with the pinned hash into `scratch`, or say why there is none."""
    tried = []
    for place in [source / name] if source else pin.urls:
        dest = scratch / name
        try:
            if isinstance(place, Path):
                shutil.copyfile(place, dest)
            else:
                print(f"Downloading {name} {pin.version} from {place}")
                download(place, dest)
        except (OSError, SetupError) as e:
            tried.append(str(e))
            continue
        got = sha256(dest)
        if got == pin.sha256:
            return dest
        tried.append(f"{place} is another build: sha256 {got}{built_from(dest)}")
    raise SetupError("\n  ".join([
        f"{name} not installed: no file matches the pinned build {pin.version} (sha256 {pin.sha256}).",
        *tried,
        ("Get that build from a machine that has it and pass its folder with --from, or move the pins "
         "to the newest build with --repin and run scripts/verify_assets.py.")]))


def manifest_field(jar: Path, field: str) -> str:
    """One field of a jar's manifest, or "" when it isn't a jar or doesn't have the field."""
    try:
        with zipfile.ZipFile(jar) as z:
            manifest = z.read("META-INF/MANIFEST.MF").decode("utf-8", errors="replace")
    except (OSError, KeyError, zipfile.BadZipFile):
        return ""
    m = re.search(rf"^{re.escape(field)}: (\S+)", manifest, re.M)
    return m.group(1) if m else ""


def built_from(jar: Path) -> str:
    revision = manifest_field(jar, "X-Git-Revision")
    return f", built from commit {revision}" if revision else ""


# --------------------------------------------------------------------------- moving the pins
def newest_commit(scratch: Path) -> str:
    """The last commit that changed the jars."""
    answer = scratch / "commits.json"
    download(NEWEST_COMMIT, answer)
    try:
        commit = str(json.loads(answer.read_text(encoding="utf-8"))[0]["sha"])
    except (ValueError, LookupError, TypeError):
        commit = ""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise SetupError(f"{NEWEST_COMMIT} didn't answer with a commit; the pins are unchanged")
    return commit


def tlc_build(jar: Path) -> tuple[str, str]:
    """The version and commit a TLC jar was built from. Upstream names each build after the moment it
    was made, which the jar's manifest records."""
    built = re.match(r"(\d+)-(\d+)-(\d+)T(\d+):(\d+):(\d+)", manifest_field(jar, "Build-TimeStamp"))
    revision = manifest_field(jar, "X-Git-Revision")
    if not built or not revision:
        raise SetupError(f"the {TLC_JAR} at {KEPT} isn't a TLC build this script can read; the pins are "
                         "unchanged")
    year, month, day, *clock = built.groups()
    return f"{year}.{month}.{day}.{''.join(clock)}", revision


def newest_pins(scratch: Path) -> dict[str, Pin]:
    commit, pins = newest_commit(scratch), {}
    for name in (TLC_JAR, COMMUNITY_JAR):
        url, jar = JAR_URL.format(commit=commit, jar=name), scratch / name
        download(url, jar)
        version, revision = tlc_build(jar) if name == TLC_JAR else (f"vscode-tlaplus {commit[:7]}", commit)
        pins[name] = Pin(version, revision, sha256(jar), (url,))
    return pins


def repin(path: Path = PINS) -> int:
    old = load_pins(path)
    with scratch_dir("auspex-repin-") as scratch:
        new = newest_pins(scratch)
    for name, pin in new.items():
        moved = "unchanged" if pin.sha256 == old[name].sha256 else f"was {old[name].version}"
        print(f"{name}: {pin.version} ({moved})\n  sha256 {pin.sha256}")
    save_pins(new, path)
    print(f"Wrote {path}. Now run setup_tla.py, then scripts/verify_assets.py and the tests: "
          "a new TLC build can change exit codes or messages.")
    return 0


# --------------------------------------------------------------------------- the portable JRE
def jre_target() -> tuple[str, str]:
    system = platform.system()
    os_name = {"Windows": "windows", "Darwin": "mac", "Linux": "linux"}.get(system)
    if not os_name:
        raise SetupError(f"unsupported OS for --with-jre: {system}")
    machine = platform.machine().lower()
    arch = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x64", "amd64": "x64"}.get(machine)
    if not arch:
        raise SetupError(f"unsupported architecture for --with-jre: {machine}")
    return os_name, arch


def refuse_outside(dest: Path, name: str, target: Path) -> None:
    if not target.resolve().is_relative_to(dest):
        raise SetupError(f"refusing archive entry outside {dest}: {name}")


def unzip(archive: Path, dest: Path) -> None:
    with zipfile.ZipFile(archive) as z:
        for name in z.namelist():
            refuse_outside(dest, name, dest / name)
            z.extract(name, dest)


def untar(archive: Path, dest: Path) -> None:
    with tarfile.open(archive) as t:
        for m in t.getmembers():
            refuse_outside(dest, m.name, dest / m.name)
            if m.issym():
                refuse_outside(dest, m.name, (dest / m.name).parent / m.linkname)
            elif m.islnk():
                refuse_outside(dest, m.name, dest / m.linkname)
            if m.isdev():
                continue
            # The "data" filter is newer than some supported Pythons; the checks above stand alone.
            if sys.version_info >= (3, 12):
                t.extract(m, dest, filter="data")
            else:
                t.extract(m, dest)


def extract(archive: Path, dest: Path) -> None:
    """Unpack the JRE archive, refusing entries that would land outside dest."""
    dest = dest.resolve()
    if zipfile.is_zipfile(archive):
        unzip(archive, dest)
        return
    untar(archive, dest)
    # Restore the execute bit on the java launchers (tar keeps it, but be safe).
    for p in dest.rglob("bin/*"):
        if p.is_file():
            p.chmod(p.stat().st_mode | 0o111)


def install_jre(folder: Path) -> None:
    os_name, arch = jre_target()
    jre = folder / "jre"
    print(f"Downloading Temurin 21 JRE ({os_name}/{arch}) into {jre} ...")
    with scratch_dir("auspex-jre-") as scratch:
        archive = scratch / "jre"
        download(ADOPTIUM.format(os=os_name, arch=arch), archive)
        jre.mkdir(parents=True, exist_ok=True)
        extract(archive, jre)


# --------------------------------------------------------------------------- commands
def check(folder: Path) -> int:
    """Say whether each installed jar is the pinned one."""
    states = {name: pin_state(folder / name, pin) for name, pin in load_pins().items()}
    print(f"Tools dir: {folder}")
    for name, state in states.items():
        print(f"  {state:<12} {name}")
    if set(states.values()) == {"pinned"}:
        return 0
    print("Run setup_tla.py to install the pinned builds.")
    return 1


def install(folder: Path, source: Path | None, *, with_jre: bool) -> int:
    if source and not source.is_dir():
        raise SetupError(f"--from: no such folder: {source}")
    folder.mkdir(parents=True, exist_ok=True)
    if not find_java(folder):
        if not with_jre:
            raise SetupError(f"{no_java()}. {INSTALL_JAVA}")
        install_jre(folder)
    wanted = {name: pin for name, pin in load_pins().items() if pin_state(folder / name, pin) != "pinned"}
    with scratch_dir("auspex-setup-") as scratch:
        # Both jars have to be right before either one is put in place.
        ready = [fetch_jar(name, pin, source, scratch) for name, pin in wanted.items()]
        for jar in ready:
            shutil.copyfile(jar, folder / f"{jar.name}.tmp")
            (folder / f"{jar.name}.tmp").replace(folder / jar.name)
    print(f"Installed in {folder}:")
    for name, pin in load_pins().items():
        print(f"  {name} {pin.version}" + ("" if name in wanted else " (already there)"))
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="setup_tla.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--with-jre", action="store_true")
    ap.add_argument("--dir", type=Path)
    ap.add_argument("--from", dest="source", type=Path, metavar="FOLDER")
    what = ap.add_mutually_exclusive_group()
    what.add_argument("--check", action="store_true")
    what.add_argument("--repin", action="store_true")
    ns = ap.parse_args(argv)
    tolerant_output()
    folder = (ns.dir or tools_dir()).expanduser()
    try:
        if ns.repin:
            return repin()
        return check(folder) if ns.check else install(folder, ns.source, with_jre=ns.with_jre)
    except SetupError as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(run_script(lambda: main(sys.argv[1:])))
