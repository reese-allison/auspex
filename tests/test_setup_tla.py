"""setup_tla.py: the pins, what it refuses, and moving to a new build. Nothing here goes online."""
from __future__ import annotations

import io
import json
import os
import tarfile
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import ClassVar, TypeVar
from unittest import mock

from support import TempDirCase, write

import setup_tla
import tla_env
from setup_tla import PINS, Pin
from tla_env import COMMUNITY_JAR, TLC_JAR, SetupError


class JreTarget(unittest.TestCase):
    def target(self, system: str, machine: str) -> tuple[str, str]:
        with mock.patch("platform.system", return_value=system), \
                mock.patch("platform.machine", return_value=machine):
            return setup_tla.jre_target()

    def test_known_platforms(self) -> None:
        self.assertEqual(self.target("Windows", "AMD64"), ("windows", "x64"))
        self.assertEqual(self.target("Darwin", "arm64"), ("mac", "aarch64"))
        self.assertEqual(self.target("Linux", "x86_64"), ("linux", "x64"))
        self.assertEqual(self.target("Linux", "aarch64"), ("linux", "aarch64"))

    def test_unsupported(self) -> None:
        with self.assertRaises(SetupError) as e:
            self.target("SunOS", "x86_64")
        self.assertIn("unsupported OS", str(e.exception))
        with self.assertRaises(SetupError) as e:
            self.target("Linux", "riscv64")
        self.assertIn("unsupported architecture", str(e.exception))


def make_zip(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return path


def make_tar(path: Path, entries: dict[str, bytes], links: dict[str, str] | None = None,
             hard: dict[str, str] | None = None) -> Path:
    with tarfile.open(path, "w:gz") as t:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            t.addfile(info, io.BytesIO(data))
        for kind, names in ((tarfile.SYMTYPE, links), (tarfile.LNKTYPE, hard)):
            for name, target in (names or {}).items():
                info = tarfile.TarInfo(name)
                info.type = kind
                info.linkname = target
                t.addfile(info)
    return path


class Extract(TempDirCase):
    def test_zip(self) -> None:
        archive = make_zip(self.tmp / "jre.zip", {"jdk/bin/java.exe": b"x", "jdk/release": b"r"})
        setup_tla.extract(archive, self.tmp / "jre dir")
        self.assertTrue((self.tmp / "jre dir" / "jdk" / "bin" / "java.exe").is_file())

    def test_zip_entry_outside_is_refused(self) -> None:
        archive = make_zip(self.tmp / "evil.zip", {"../escaped.txt": b"x"})
        with self.assertRaises(SetupError) as e:
            setup_tla.extract(archive, self.tmp / "jre")
        self.assertIn("refusing archive entry outside", str(e.exception))
        self.assertFalse((self.tmp / "escaped.txt").exists())

    def test_tar_sets_execute_bit(self) -> None:
        archive = make_tar(self.tmp / "jre.tgz", {"jdk/bin/java": b"#!/bin/sh\n"})
        setup_tla.extract(archive, self.tmp / "jre")
        java = self.tmp / "jre" / "jdk" / "bin" / "java"
        self.assertTrue(java.is_file())
        if os.name != "nt":
            self.assertTrue(java.stat().st_mode & 0o111)

    def test_tar_entry_outside_is_refused(self) -> None:
        archives = {
            "path": make_tar(self.tmp / "path.tgz", {"../escaped.txt": b"x"}),
            "symlink": make_tar(self.tmp / "sym.tgz", {}, links={"jdk/link": "../../outside"}),
            "hard link": make_tar(self.tmp / "hard.tgz", {}, hard={"jdk/link": "../outside"}),
        }
        for label, archive in archives.items():
            with self.subTest(label):
                with self.assertRaises(SetupError) as e:
                    setup_tla.extract(archive, self.tmp / f"jre-{label}")
                self.assertIn("refusing archive entry outside", str(e.exception))
                self.assertFalse((self.tmp / "escaped.txt").exists())

    def test_tar_links_inside_are_kept_and_devices_skipped(self) -> None:
        archive = self.tmp / "jre.tgz"
        with tarfile.open(archive, "w:gz") as t:
            info = tarfile.TarInfo("jdk/release")
            info.size = 1
            t.addfile(info, io.BytesIO(b"r"))
            link = tarfile.TarInfo("jdk/link")
            link.type, link.linkname = tarfile.SYMTYPE, "release"
            t.addfile(link)
            device = tarfile.TarInfo("jdk/null")
            device.type = tarfile.CHRTYPE
            t.addfile(device)
        setup_tla.extract(archive, self.tmp / "jre")
        self.assertEqual((self.tmp / "jre" / "jdk" / "link").read_bytes(), b"r")
        self.assertFalse((self.tmp / "jre" / "jdk" / "null").exists())


T = TypeVar("T")
TLC_MANIFEST = ("Manifest-Version: 1.0\nBuild-TimeStamp: 2026-12-20T01:02:03.004Z\n"
                "X-Git-Revision: abc123\n")


def jar_bytes(manifest: str) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("META-INF/MANIFEST.MF", manifest)
    return data.getvalue()


class Upstream:
    """Stands in for the internet: serves bytes by address, after an optional redirect."""

    def __init__(self, files: dict[str, bytes], redirects: dict[str, str] | None = None) -> None:
        self.files, self.redirects = files, redirects or {}
        self.asked: list[str] = []

    def open(self, url: str, timeout: float) -> Reply:
        self.asked.append(url)
        assert timeout > 0
        if url not in self.files:
            raise urllib.error.URLError("no such host")
        return Reply(self.files[url], self.redirects.get(url, url))


class Reply(io.BytesIO):
    def __init__(self, data: bytes, url: str) -> None:
        super().__init__(data)
        self.url = url

    def geturl(self) -> str:
        return self.url


class PinnedCase(TempDirCase):
    """Two small stand-in jars, pinned in a pin file of the test's own, and a fake upstream."""

    TLC_URL = "https://example.invalid/v1.8.0/tla2tools.jar"
    COMMUNITY_URL = "https://example.invalid/1/CommunityModules-deps.jar"

    def setUp(self) -> None:
        super().setUp()
        self.tools = self.tmp / "tools dir"
        self.kept = self.tmp / "kept"
        self.pins = {TLC_JAR: self.pin(TLC_JAR, b"tlc build 1", self.TLC_URL),
                     COMMUNITY_JAR: self.pin(COMMUNITY_JAR, b"community build 1", self.COMMUNITY_URL)}
        self.pin_file = self.tmp / "pins.json"
        setup_tla.save_pins(self.pins, self.pin_file)
        self.upstream = Upstream({self.TLC_URL: b"tlc build 1", self.COMMUNITY_URL: b"community build 1"})
        self.patch(mock.patch.object(setup_tla.load_pins, "__defaults__", (self.pin_file,)))
        self.patch(mock.patch.object(setup_tla.repin, "__defaults__", (self.pin_file,)))
        self.patch(mock.patch.object(urllib.request, "urlopen", self.upstream.open))
        self.find_java = self.patch(mock.patch.object(setup_tla, "find_java", return_value="java"))
        self.stdout = self.patch(mock.patch("sys.stdout", new_callable=io.StringIO))
        self.stderr = self.patch(mock.patch("sys.stderr", new_callable=io.StringIO))

    def patch(self, patcher: mock._patch[T]) -> T:
        self.addCleanup(patcher.stop)
        return patcher.start()

    def pin(self, name: str, data: bytes, url: str) -> Pin:
        self.kept.mkdir(exist_ok=True)
        (self.kept / name).write_bytes(data)
        return Pin("1", "c1", setup_tla.sha256(self.kept / name), (url,))

    def setup_tla(self, *args: str | Path) -> int:
        return setup_tla.main(["--dir", str(self.tools), *map(str, args)])

    def installed(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in self.tools.iterdir()} if self.tools.exists() else {}


class Install(PinnedCase):
    BOTH: ClassVar[dict[str, bytes]] = {TLC_JAR: b"tlc build 1", COMMUNITY_JAR: b"community build 1"}

    def test_downloads_both_pinned_jars(self) -> None:
        self.assertEqual(self.setup_tla(), 0)
        self.assertEqual(self.installed(), self.BOTH)

    def test_a_rebuilt_jar_is_refused_and_nothing_is_installed(self) -> None:
        self.upstream.files[self.TLC_URL] = jar_bytes(TLC_MANIFEST)
        self.assertEqual(self.setup_tla(), 1)
        self.assertEqual(self.installed(), {})
        message = self.stderr.getvalue()
        self.assertIn("no file matches the pinned build 1", message)
        self.assertIn("built from commit abc123", message)
        self.assertIn("--from", message)
        self.assertIn("--repin", message)

    def test_a_refused_jar_leaves_the_installed_ones_alone(self) -> None:
        write(self.tools / TLC_JAR, "an older build")
        self.upstream.files[self.COMMUNITY_URL] = b"tampered"
        self.assertEqual(self.setup_tla(), 1)
        self.assertEqual(self.installed(), {TLC_JAR: b"an older build"})

    def test_what_is_already_pinned_is_not_downloaded_again(self) -> None:
        self.assertEqual(self.setup_tla(), 0)
        self.upstream.asked.clear()
        self.assertEqual(self.setup_tla(), 0)
        self.assertEqual(self.upstream.asked, [])
        self.assertIn("already there", self.stdout.getvalue())

    def test_an_installed_jar_that_is_not_the_pinned_one_is_replaced(self) -> None:
        write(self.tools / TLC_JAR, "an older build")
        self.assertEqual(self.setup_tla(), 0)
        self.assertEqual(self.installed(), self.BOTH)

    def test_the_next_address_is_tried(self) -> None:
        mirror = "https://mirror.invalid/tla2tools.jar"
        self.pins[TLC_JAR] = Pin("1", "c1", self.pins[TLC_JAR].sha256, (self.TLC_URL, mirror))
        setup_tla.save_pins(self.pins, self.pin_file)
        self.upstream.files.update({self.TLC_URL: b"rebuilt", mirror: b"tlc build 1"})
        self.assertEqual(self.setup_tla(), 0)
        self.assertEqual(self.installed(), self.BOTH)

    def test_offline_from_a_folder(self) -> None:
        self.upstream.files.clear()
        self.assertEqual(self.setup_tla("--from", self.kept), 0)
        self.assertEqual(self.installed(), self.BOTH)
        self.assertEqual(self.upstream.asked, [])

    def test_a_folder_is_held_to_the_pins_too(self) -> None:
        write(self.kept / TLC_JAR, "some other build")
        self.assertEqual(self.setup_tla("--from", self.kept), 1)
        self.assertEqual(self.installed(), {})

    def test_a_folder_without_the_jars(self) -> None:
        (self.tmp / "empty").mkdir()
        self.assertEqual(self.setup_tla("--from", self.tmp / "empty"), 1)
        self.assertIn(TLC_JAR, self.stderr.getvalue())
        self.assertEqual(self.setup_tla("--from", self.tmp / "gone"), 1)
        self.assertIn("no such folder", self.stderr.getvalue())

    def test_no_network(self) -> None:
        self.upstream.files.clear()
        self.assertEqual(self.setup_tla(), 1)
        self.assertIn(f"can't download {self.TLC_URL}", self.stderr.getvalue())

    def test_only_https(self) -> None:
        with self.assertRaises(SetupError):
            setup_tla.download("http://example.invalid/x", self.tmp / "x")
        with self.assertRaises(SetupError):
            setup_tla.download("file:///etc/hostname", self.tmp / "x")
        self.assertEqual(self.upstream.asked, [])
        self.upstream.redirects[self.TLC_URL] = "http://example.invalid/x"
        with self.assertRaisesRegex(SetupError, "passed on to http://"):
            setup_tla.download(self.TLC_URL, self.tmp / "x")
        self.assertEqual((self.tmp / "x").read_bytes(), b"")


class Java(PinnedCase):
    def test_stops_before_downloading_without_java(self) -> None:
        self.find_java.return_value = None
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(self.setup_tla(), 1)
        self.assertIn("no Java 11+ found", self.stderr.getvalue())
        self.assertIn("brew install", self.stderr.getvalue())
        self.assertEqual(self.upstream.asked, [])

    def test_with_jre_unpacks_a_portable_one(self) -> None:
        self.find_java.return_value = None
        archive = make_tar(self.tmp / "jre.tgz", {"jdk/bin/java": b"#!/bin/sh\n"}).read_bytes()
        with mock.patch.object(setup_tla, "jre_target", return_value=("linux", "x64")):
            url = setup_tla.ADOPTIUM.format(os="linux", arch="x64")
            self.upstream.files[url] = archive
            self.assertEqual(self.setup_tla("--with-jre"), 0)
        self.assertTrue((self.tools / "jre" / "jdk" / "bin" / "java").is_file())
        self.assertTrue((self.tools / TLC_JAR).is_file())

    def test_a_portable_jre_in_the_tools_dir_counts(self) -> None:
        exe = "java.exe" if os.name == "nt" else "java"
        java = write(self.tools / "jre" / "jdk" / "bin" / exe, "")
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(tla_env.find_java(self.tools), str(java))


class CheckOnly(PinnedCase):
    def test_says_what_is_there_and_changes_nothing(self) -> None:
        self.assertEqual(self.setup_tla("--check"), 1)
        self.assertRegex(self.stdout.getvalue(), rf"missing\s+{TLC_JAR}")
        self.assertFalse(self.tools.exists())
        self.assertEqual(self.setup_tla(), 0)
        self.assertEqual(self.setup_tla("--check"), 0)
        write(self.tools / TLC_JAR, "another")
        self.assertEqual(self.setup_tla("--check"), 1)
        self.assertRegex(self.stdout.getvalue(), rf"other build\s+{TLC_JAR}")
        self.assertEqual(self.installed()[TLC_JAR], b"another")


class Repin(PinnedCase):
    COMMIT = "0123456789abcdef0123456789abcdef01234567"

    def url(self, name: str) -> str:
        return setup_tla.JAR_URL.format(commit=self.COMMIT, jar=name)

    def serve_new_builds(self) -> None:
        self.upstream.files.update({
            setup_tla.NEWEST_COMMIT: json.dumps([{"sha": self.COMMIT, "commit": {}}]).encode(),
            self.url(TLC_JAR): jar_bytes(TLC_MANIFEST), self.url(COMMUNITY_JAR): b"community build 2"})

    def test_records_the_new_builds_and_then_installs_them(self) -> None:
        self.serve_new_builds()
        self.assertEqual(self.setup_tla("--repin"), 0)
        pins = json.loads(self.pin_file.read_text(encoding="utf-8"))
        self.assertEqual(pins[TLC_JAR]["version"], "2026.12.20.010203")
        self.assertEqual(pins[TLC_JAR]["revision"], "abc123")
        self.assertEqual(pins[TLC_JAR]["urls"], [self.url(TLC_JAR)])
        self.assertEqual(pins[COMMUNITY_JAR]["version"], "vscode-tlaplus 0123456")
        self.assertEqual(pins[COMMUNITY_JAR]["urls"], [self.url(COMMUNITY_JAR)])
        self.assertIn("verify_assets.py", self.stdout.getvalue())
        self.assertEqual(self.setup_tla(), 0)
        self.assertEqual(self.installed()[COMMUNITY_JAR], b"community build 2")

    def test_something_else_leaves_the_pins_alone(self) -> None:
        before = self.pin_file.read_bytes()
        self.serve_new_builds()
        self.upstream.files[self.url(TLC_JAR)] = b"<html>an error page</html>"
        self.assertEqual(self.setup_tla("--repin"), 1)
        self.assertIn("isn't a TLC build", self.stderr.getvalue())
        for answer in (b"<html>", b"[]", b'{"message": "rate limit"}', b'[{"sha": "main"}]'):
            self.upstream.files[setup_tla.NEWEST_COMMIT] = answer
            self.assertEqual(self.setup_tla("--repin"), 1)
            self.assertIn("didn't answer with a commit", self.stderr.getvalue())
        self.assertEqual(self.pin_file.read_bytes(), before)


class ShippedPins(unittest.TestCase):
    def test_each_jar_has_a_full_pin(self) -> None:
        pins = setup_tla.load_pins(PINS)
        self.assertEqual(set(pins), {TLC_JAR, COMMUNITY_JAR})
        for name, pin in pins.items():
            self.assertRegex(pin.sha256, r"^[0-9a-f]{64}$", name)
            self.assertTrue(pin.version and pin.revision and pin.urls, name)
            for url in pin.urls:
                self.assertTrue(url.startswith("https://") and url.endswith(f"/{name}"), url)
                # A branch, a tag or a release could be moved; a commit can't.
                self.assertRegex(url, r"/[0-9a-f]{40}/tools/", url)


if __name__ == "__main__":
    unittest.main()
