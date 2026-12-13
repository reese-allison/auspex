#!/usr/bin/env python3
"""Install TLA+ tools into a user-level cache (no admin rights, nothing system-wide).

  setup_tla.py [--nightly] [--with-jre] [--dir DIR]

  --nightly   use the nightly tla2tools.jar instead of the pinned release
  --with-jre  if no Java 11+ is on PATH, download a portable Temurin 21 JRE into DIR
  --dir DIR   install location (default: $AUSPEX_TOOLS, else %LOCALAPPDATA%\\auspex on
              Windows or ~/.cache/auspex elsewhere)

Afterwards tlc.py finds everything automatically. Works on Windows, macOS and Linux.
"""
from __future__ import annotations

import argparse
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tlc import tools_dir  # noqa: E402

TLA_VERSION = "v1.8.0"
RELEASE_JAR = f"https://github.com/tlaplus/tlaplus/releases/download/{TLA_VERSION}/tla2tools.jar"
NIGHTLY_JAR = "https://nightly.tlapl.us/dist/tla2tools.jar"
COMMUNITY_JAR = ("https://github.com/tlaplus/CommunityModules/releases/latest/download/"
                 "CommunityModules-deps.jar")
ADOPTIUM = "https://api.adoptium.net/v3/binary/latest/21/ga/{os}/{arch}/jre/hotspot/normal/eclipse"


def have_java() -> bool:
    java = shutil.which("java")
    if not java:
        return False
    try:
        return subprocess.run([java, "-version"], capture_output=True).returncode == 0
    except OSError:
        return False


def download(url: str, dest: Path) -> None:
    tmp = dest.with_name(dest.name + ".tmp")
    with urllib.request.urlopen(url) as r, open(tmp, "wb") as fh:
        shutil.copyfileobj(r, fh)
    tmp.replace(dest)


def jre_target() -> tuple[str, str]:
    system = platform.system()
    os_name = {"Windows": "windows", "Darwin": "mac", "Linux": "linux"}.get(system)
    if not os_name:
        raise SystemExit(f"unsupported OS for --with-jre: {system}")
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        arch = "aarch64"
    elif machine in ("x86_64", "amd64"):
        arch = "x64"
    else:
        raise SystemExit(f"unsupported architecture for --with-jre: {machine}")
    return os_name, arch


def extract(archive: Path, dest: Path) -> None:
    """Unpack the JRE archive, refusing entries that would land outside dest."""
    dest = dest.resolve()
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            for name in z.namelist():
                if not (dest / name).resolve().is_relative_to(dest):
                    raise SystemExit(f"refusing archive entry outside {dest}: {name}")
            z.extractall(dest)
        return
    with tarfile.open(archive) as t:
        if hasattr(tarfile, "data_filter"):
            try:
                t.extractall(dest, filter="data")
            except tarfile.FilterError as e:  # an entry or link that would land outside dest
                raise SystemExit(f"refusing archive entry outside {dest}: {e}")
        else:  # Python before 3.12: check paths ourselves
            members = []
            for m in t.getmembers():
                if not (dest / m.name).resolve().is_relative_to(dest):
                    raise SystemExit(f"refusing archive entry outside {dest}: {m.name}")
                if m.issym() and not (dest / m.name).parent.joinpath(m.linkname).resolve().is_relative_to(dest):
                    raise SystemExit(f"refusing link outside {dest}: {m.name}")
                if m.isdev():
                    continue
                members.append(m)
            t.extractall(dest, members=members)
    # Restore the execute bit on the java launchers (tar keeps it, but be safe).
    for p in dest.rglob("bin/*"):
        if p.is_file():
            p.chmod(p.stat().st_mode | 0o111)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="setup_tla.py", description=__doc__.splitlines()[0])
    ap.add_argument("--nightly", action="store_true")
    ap.add_argument("--with-jre", action="store_true")
    ap.add_argument("--dir", type=Path)
    ns = ap.parse_args(argv)

    d = (ns.dir or tools_dir()).expanduser()
    d.mkdir(parents=True, exist_ok=True)

    jre = d / "jre"
    if not have_java() and not (jre.is_dir() and any(jre.iterdir())):
        if not ns.with_jre:
            print("No Java 11+ found. Install one (Windows: winget install EclipseAdoptium.Temurin.21.JRE;"
                  " macOS: brew install --cask temurin; Debian/Ubuntu: apt install"
                  " openjdk-21-jre-headless) or re-run with --with-jre for a portable copy.",
                  file=sys.stderr)
            return 1
        os_name, arch = jre_target()
        print(f"Downloading Temurin 21 JRE ({os_name}/{arch}) into {jre} ...")
        jre.mkdir(exist_ok=True)
        archive = d / ("jre.zip" if os_name == "windows" else "jre.tgz")
        download(ADOPTIUM.format(os=os_name, arch=arch), archive)
        extract(archive, jre)
        archive.unlink()

    url = NIGHTLY_JAR if ns.nightly else RELEASE_JAR
    print(f"Downloading tla2tools.jar from {url}")
    download(url, d / "tla2tools.jar")
    print("Downloading CommunityModules-deps.jar")
    download(COMMUNITY_JAR, d / "CommunityModules-deps.jar")

    print(f"Installed in {d}:")
    for p in sorted(d.iterdir()):
        print(f"  {p.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
