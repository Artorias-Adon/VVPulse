"""Exercise build-bound offline component installation without launching any plugin."""

import hashlib
import os
import runpy
import stat
import sys
import tempfile
import unittest
import warnings
from importlib import metadata
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from vvpulse import __version__
from vvpulse.components import ComponentInstaller

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
PACKAGE = "vvpulse_logic"
DIST = f"{PACKAGE}-{__version__}.dist-info"
CODE = f"{PACKAGE}/__init__.py"
FILES = {
    CODE: b"raise AssertionError('must not load')",
    f"{DIST}/METADATA": b"Name: vvpulse-logic\n",
    f"{DIST}/entry_points.txt": b"[vvpulse.providers]\nlogic = vvpulse_logic:provider\n",
    f"{DIST}/licenses/LICENSE": b"test",
}
MANIFEST = {key: hashlib.sha256(value).hexdigest() for key, value in FILES.items()}


class ComponentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.host = self.base / "studio"
        self.host.mkdir()
        self.target = self.host / "user-plugins"
        self.installer = ComponentInstaller(self.host, MANIFEST)
        self.path = self.base / "component.vvpplugin"
        self.write(FILES.items())

    def write(self, entries):
        with ZipFile(self.path, "w", compression=ZIP_DEFLATED) as z:
            for key, value in entries:
                z.writestr(key, value)

    def test_cancel_then_publish_verified_bytes_without_import(self):
        self.assertIsNone(self.installer.add(self.path, lambda name: False))
        self.assertFalse(self.target.exists())

        def confirm(name):
            self.assertEqual(name, "logic")
            self.path.write_bytes(b"changed after verification")
            return True

        self.assertEqual(self.installer.add(self.path, confirm), "logic")
        self.assertEqual({key: (self.target / key).read_bytes() for key in FILES}, FILES)
        dist, = metadata.distributions(path=[str(self.target)])
        entry, = dist.entry_points
        self.assertEqual(entry.name, "logic")
        self.assertEqual(list(self.host.iterdir()), [self.target])

    def test_startup_accepts_only_complete_untampered_subsets(self):
        self.assertEqual(self.installer.verified_ids(), ())
        self.target.mkdir()
        (self.target / "note.txt").write_text("keep", encoding="ascii")
        self.assertEqual(self.installer.verified_ids(), ())
        self.installer.add(self.path, lambda name: True)
        self.assertEqual(self.installer.verified_ids(), ("logic",))
        for key in ("extra.pth", "other.py", PACKAGE + "/extra.py",
                    DIST + "/unknown.txt", PACKAGE + "-old.dist-info"):
            file = self.target / key
            file.touch()
            with self.assertRaises(ValueError):
                self.installer.verified_ids()
            file.unlink()
        with patch("vvpulse.components._MAX_CONTENT", 1), self.assertRaises(ValueError):
            self.installer.verified_ids()
        source = self.target / CODE
        source.write_text("changed", encoding="ascii")
        with self.assertRaises(ValueError):
            self.installer.verified_ids()
        source.unlink()
        with self.assertRaises(ValueError):
            self.installer.verified_ids()
        self.assertEqual((self.target / "note.txt").read_text(), "keep")

    def test_frozen_view_mode_omits_tampered_plugin_root(self):
        self.installer.add(self.path, lambda name: True)
        bad = self.target / "untrusted.pth"
        bad.write_text("import no_such_code", encoding="ascii")
        launch = runpy.run_path(str(ROOT / "packaging/windows/launcher.py"))["launch"]
        with patch.dict(launch.__globals__, BUILD_MANIFEST=MANIFEST), \
                patch.object(sys, "executable", str(self.host / "VVPulse.exe")), \
                patch.object(sys, "_MEIPASS", str(self.host / "_internal"), create=True), \
                patch.object(sys, "argv", ["VVPulse", "--access", "view", "example.vvp.json"]), \
                patch.object(sys, "path", sys.path.copy()), patch.object(sys, "dont_write_bytecode", True), \
                patch("vvpulse.studio.run") as run:
            launch()
            self.assertNotIn(str(self.target), sys.path)
            self.assertIsNone(run.call_args.kwargs["installer"])
            self.assertIn("user-plugins", run.call_args.kwargs["startup_warning"])
            self.assertEqual(run.call_args.kwargs["access"], "view")
            self.assertEqual(run.call_args.args[0], "example.vvp.json")
        self.assertTrue(bad.exists())

    def test_reject_unmatched_and_duplicate_members_before_prompt(self):
        link = ZipInfo(CODE)
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        others = list(FILES.items())[1:]
        for entries in (
            [], others, [(link, FILES[CODE]), *others], [(CODE, b"wrong"), *others],
            [*FILES.items(), (CODE, FILES[CODE])],
            [*FILES.items(), ("../extra", b"")],
            [*FILES.items(), ("vvpulse_teaching/__init__.py", b"")],
            [*FILES.items(), ("vvpulse_logic/other.py", b"")],
        ):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                self.write(entries)
            with self.subTest(keys=[k for k, _ in entries]), self.assertRaises(ValueError):
                self.installer.add(self.path, self.fail)
        self.assertEqual(list(self.host.iterdir()), [])
        self.assertFalse((self.base / "extra").exists())

    def test_limits_and_corrupt_files(self):
        with patch("vvpulse.components._MAX_CONTENT", 1), self.assertRaises(ValueError):
            self.installer.add(self.path, self.fail)
        with patch("vvpulse.components._MAX_ARCHIVE", 1), self.assertRaises(ValueError):
            self.installer.add(self.path, self.fail)
        self.path.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            self.installer.add(self.path, self.fail)

    def test_refuse_existing_and_concurrent_install(self):
        def other_install(name):
            (self.target / DIST).mkdir(parents=True)
            (self.target / DIST / "existing").write_bytes(b"keep")
            return True

        with self.assertRaises(ValueError):
            self.installer.add(self.path, other_install)
        with self.assertRaises(ValueError):
            self.installer.add(self.path, self.fail)
        self.assertEqual((self.target / DIST / "existing").read_bytes(), b"keep")
        self.assertFalse((self.target / PACKAGE).exists())

    def test_reject_redirected_installation(self):
        external = self.base / "other"
        external.mkdir()
        if os.name == "nt":
            # Creating a Windows symlink may require extra privileges. Model a junction.
            self.target.mkdir()
            original = Path.lstat

            def junction(path):
                if path == self.target:
                    return Mock(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return original(path)

            with patch.object(Path, "lstat", junction), self.assertRaises(ValueError):
                self.installer.add(self.path, self.fail)
            self.assertEqual(list(self.target.iterdir()), [])
        else:
            self.target.symlink_to(external, target_is_directory=True)
            with self.assertRaises(ValueError):
                self.installer.add(self.path, self.fail)
        self.assertEqual(list(external.iterdir()), [])

    def test_rollback_does_not_delete_unrelated_files(self):
        rename = Path.rename

        def fail_metadata(source, dest):
            if dest.name == DIST:
                (self.target / PACKAGE / "other").write_bytes(b"keep")
                raise OSError("unavailable")
            return rename(source, dest)

        with patch.object(Path, "rename", fail_metadata), self.assertRaises(OSError):
            self.installer.add(self.path, lambda name: True)
        self.assertEqual((self.target / PACKAGE / "other").read_bytes(), b"keep")
        self.assertFalse((self.target / CODE).exists())
        self.assertFalse((self.target / DIST).exists())
        self.assertEqual(list(self.host.iterdir()), [self.target])

    def test_frozen_launcher_passes_embedded_manifest(self):
        launcher = runpy.run_path(str(ROOT / "packaging/windows/launcher.py"))
        launch = launcher["launch"]
        with patch.dict(launch.__globals__, BUILD_MANIFEST=MANIFEST), \
                patch.object(sys, "executable", str(self.host / "VVPulse.exe")), \
                patch.object(sys, "_MEIPASS", str(self.host), create=True), \
                patch.object(sys, "argv", ["VVPulse"]), patch.object(sys, "path", sys.path.copy()), \
                patch.object(sys, "dont_write_bytecode", True), patch("vvpulse.studio.run") as run:
            launch()
        installer = run.call_args.kwargs["installer"]
        self.assertEqual(installer.target, self.target)
        self.assertEqual(installer.add(self.path, lambda name: True), "logic")

    def test_dialog_confirmation_and_restart(self):
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPushButton
        from shiboken6 import isValid
        from vvpulse.studio import MainWindow, _Plugins

        app = QApplication.instance() or QApplication([])
        window = MainWindow(providers=[], installer=self.installer)
        with patch.object(sys, "frozen", True, create=True):
            dialog = _Plugins(window)

        def dispose():
            # close() only hides widgets. This test runs without app.exec(), so
            # destroy the parent and its modal child before Qt tears down.
            dialog.close()
            window.close()
            window.deleteLater()
            app.sendPostedEvents(window, QEvent.DeferredDelete)
            self.assertFalse(isValid(dialog))
            self.assertFalse(isValid(window))

        self.addCleanup(dispose)
        button, = [b for b in dialog.findChildren(QPushButton) if b.text() == "添加离线插件…"]
        prompt = Mock(side_effect=[QMessageBox.No, QMessageBox.Yes])
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(self.path), "")), \
                patch.object(QMessageBox, "question", prompt), \
                patch.object(QMessageBox, "information") as message:
            button.click()
            self.assertFalse(self.target.exists())
            button.click()
            self.assertTrue((self.target / CODE).is_file())
            self.assertIn("重启", message.call_args.args[2])
            self.assertEqual(window.providers, ())
        app.processEvents()
