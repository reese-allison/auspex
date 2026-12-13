"""setup_tla.py: the pure helpers only. Nothing here downloads anything."""
from __future__ import annotations

import io
import os
import tarfile
import types
import unittest
import zipfile
from unittest import mock

import support
from support import TempDirCase, write

import setup_tla


class JreTarget(unittest.TestCase):
    def target(self, system: str, machine: str):
        with mock.patch.object(setup_tla.platform, "system", return_value=system), \
                mock.patch.object(setup_tla.platform, "machine", return_value=machine):
            return setup_tla.jre_target()

    def test_known_platforms(self):
        self.assertEqual(self.target("Windows", "AMD64"), ("windows", "x64"))
        self.assertEqual(self.target("Darwin", "arm64"), ("mac", "aarch64"))
        self.assertEqual(self.target("Linux", "x86_64"), ("linux", "x64"))
        self.assertEqual(self.target("Linux", "aarch64"), ("linux", "aarch64"))

    def test_unsupported(self):
        with self.assertRaises(SystemExit) as e:
            self.target("SunOS", "x86_64")
        self.assertIn("unsupported OS", str(e.exception))
        with self.assertRaises(SystemExit) as e:
            self.target("Linux", "riscv64")
        self.assertIn("unsupported architecture", str(e.exception))


def make_zip(path, entries: dict[str, bytes]):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return path


def make_tar(path, entries: dict[str, bytes], links: dict[str, str] | None = None):
    with tarfile.open(path, "w:gz") as t:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            t.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            t.addfile(info)
    return path


class Extract(TempDirCase):
    def test_zip(self):
        archive = make_zip(self.tmp / "jre.zip", {"jdk/bin/java.exe": b"x", "jdk/release": b"r"})
        setup_tla.extract(archive, self.tmp / "jre dir")
        self.assertTrue((self.tmp / "jre dir" / "jdk" / "bin" / "java.exe").is_file())

    def test_zip_entry_outside_is_refused(self):
        archive = make_zip(self.tmp / "evil.zip", {"../escaped.txt": b"x"})
        with self.assertRaises(SystemExit) as e:
            setup_tla.extract(archive, self.tmp / "jre")
        self.assertIn("refusing archive entry outside", str(e.exception))
        self.assertFalse((self.tmp / "escaped.txt").exists())

    def test_tar_sets_execute_bit(self):
        archive = make_tar(self.tmp / "jre.tgz", {"jdk/bin/java": b"#!/bin/sh\n"})
        setup_tla.extract(archive, self.tmp / "jre")
        java = self.tmp / "jre" / "jdk" / "bin" / "java"
        self.assertTrue(java.is_file())
        if os.name != "nt":
            self.assertTrue(java.stat().st_mode & 0o111)

    def test_tar_entry_outside_is_refused(self):
        for label, kw in (("path", {"entries": {"../escaped.txt": b"x"}}),
                          ("link", {"entries": {}, "links": {"jdk/link": "../../outside"}})):
            with self.subTest(label):
                archive = make_tar(self.tmp / f"evil-{label}.tgz", **kw)
                with self.assertRaises(SystemExit) as e:
                    setup_tla.extract(archive, self.tmp / f"jre-{label}")
                self.assertIn("outside", str(e.exception))
                self.assertFalse((self.tmp / "escaped.txt").exists())

    def test_tar_without_data_filter(self):
        # Python versions before the tarfile data filter: the script checks paths itself.
        old_tarfile = types.SimpleNamespace(open=tarfile.open)
        archive = make_tar(self.tmp / "evil.tgz", {"../escaped.txt": b"x"})
        with mock.patch.object(setup_tla, "tarfile", old_tarfile):
            with self.assertRaises(SystemExit) as e:
                setup_tla.extract(archive, self.tmp / "jre")
        self.assertIn("refusing archive entry outside", str(e.exception))
        good = make_tar(self.tmp / "good.tgz", {"jdk/bin/java": b"x"})
        with mock.patch.object(setup_tla, "tarfile", old_tarfile):
            setup_tla.extract(good, self.tmp / "jre ok")
        self.assertTrue((self.tmp / "jre ok" / "jdk" / "bin" / "java").is_file())


class HaveJava(TempDirCase):
    def test_no_java_on_path(self):
        with mock.patch.object(setup_tla.shutil, "which", return_value=None):
            self.assertFalse(setup_tla.have_java())

    def test_java_that_does_not_run(self):
        with mock.patch.object(setup_tla.shutil, "which", return_value=str(self.tmp / "java")):
            self.assertFalse(setup_tla.have_java())


class MainWithoutJava(TempDirCase):
    def test_stops_before_downloading(self):
        def no_download(*a, **k):
            raise AssertionError("must not download")
        with mock.patch.object(setup_tla, "have_java", return_value=False), \
                mock.patch.object(setup_tla, "download", no_download), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = setup_tla.main(["--dir", str(self.tmp / "tools dir")])
        self.assertEqual(code, 1)
        self.assertIn("No Java 11+ found", err.getvalue())

    def test_existing_portable_jre_counts(self):
        write(self.tmp / "tools" / "jre" / "jdk" / "bin" / "java", "")
        fetched = []
        with mock.patch.object(setup_tla, "have_java", return_value=False), \
                mock.patch.object(setup_tla, "download", lambda url, dest: fetched.append(dest.name)), \
                mock.patch("sys.stdout", new_callable=io.StringIO):
            code = setup_tla.main(["--dir", str(self.tmp / "tools")])
        self.assertEqual(code, 0)
        self.assertEqual(fetched, ["tla2tools.jar", "CommunityModules-deps.jar"])


if __name__ == "__main__":
    unittest.main()
