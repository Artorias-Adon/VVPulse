"""Local file and conflict tests. All documents are synthesized in temporary storage."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

from vvpulse import project_files as files
from vvpulse.core import Node, Project, ProjectError, Signal
from vvpulse.project_files import (
    Conflict, Document, Requirement, check_requirements, load_document, local_file,
    open_document, save_as, save_document,
)
from vvpulse.project_history import KEEP_VERSIONS, ProjectHistory, Revision


def graph(title="离线合成"):
    return Project(title, (Node("a", "合成电源", 25, 43),), (), (Signal("x", "a", "电压", "V"),))


class FileTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.history = ProjectHistory(self.root / "settings.ini")
        self.original = Document(graph())
        self.changed = Document(graph("修订版"))
        self.path = self.root / "a.vvp.json"
        self.stamp = save_as(self.original, self.path)

    def test_core_compatibility_and_unknown_plugin_data(self):
        self.assertEqual(Project.load(self.path), graph())
        self.assertEqual(open_document(self.path), (self.original, self.stamp))
        extra = {"future": {"custom": [2.5, "合成", True, {"action": "inert"}]}}
        requirements = (Requirement("future", "2.0.0.dev9"), Requirement("logic"))
        doc = Document.package(graph(), requirements, extra)
        path = self.root / "a.vvpack.json"
        save_as(doc, path)
        self.assertEqual(load_document(path), doc)
        self.assertEqual(doc.requirements, requirements)
        self.assertEqual(doc.extensions, extra)
        extra["future"]["custom"].clear()
        doc.extensions.clear()
        self.assertTrue(load_document(path).extensions["future"]["custom"])
        plain = Document.from_dict({"schema": files.PACKAGE, "project": graph().to_dict()})
        self.assertTrue(plain.portable)
        self.assertEqual(plain.project, graph())

    def test_catalog_checks_require_no_import(self):
        doc = Document.package(graph(), [Requirement(id_, "2") for id_ in ("a", "b", "c", "d")])
        checks = check_requirements(doc, {"b": None, "c": "1", "d": "2"})
        self.assertEqual([item.status for item in checks], ["missing", "unknown", "mismatch", "ok"])
        self.assertEqual(check_requirements(Document.package(graph(), [Requirement("a")]),
                                            {"a": None})[0].status, "ok")
        with self.assertRaises(ProjectError):
            Document.package(graph(), [Requirement("A_1"), Requirement("a-1")])
        with self.assertRaises(ProjectError):
            Document.package(graph(), extensions={"unknown": {}})

    def test_explicit_export_minimizes_data(self):
        doc = Document.package(graph("SYNTHETIC_OWNER"), [Requirement("future")],
                               {"future": {"note": "private", "local": r"C:\synthetic\path"}})
        self.assertEqual(doc.share_copy().extensions, {})
        with self.assertRaises(ProjectError):
            doc.share_copy(include_extensions=True)
        for title in ("file:///example", "config=/tmp/path", r"\\example\share", "https://example.invalid"):
            with self.assertRaises(ProjectError):
                Document(graph(title)).share_copy()
        path = self.root / "a.vvmanifest.json"
        files.export_manifest(doc, path)
        text = path.read_text("utf-8")
        for value in ("SYNTHETIC_OWNER", "private", "synthetic", str(self.root), "合成电源", "电压"):
            self.assertNotIn(value, text)
        self.assertEqual(json.loads(text), doc.manifest())
        with self.assertRaises(FileExistsError):
            files.export_manifest(doc, path)
        safe = Document.package(graph(), [Requirement("future")], {"future": {"decimal": 3}})
        self.assertEqual(safe.share_copy(include_extensions=True), safe)

    def test_rejects_active_fields_bad_values_and_deep_input(self):
        base = {"schema": files.PACKAGE, "project": graph().to_dict(), "requirements": [{"id": "abc"}]}
        invalid = [{"schema": "vvpulse.package/2"}, {"project": None}, {"command": "open"},
                   {"requirements": None}, {"requirements": [{"id": "../path"}]},
                   {"requirements": [{"id": "x", "version": None}]},
                   {"requirements": [{"id": "x", "version": "1;exec"}]},
                   {"requirements": [{"id": f"a{i}"} for i in range(65)]},
                   {"extensions": None}, {"extensions": {"other": {}}},
                   {"extensions": {"abc": [1]}}, {"extensions": {"abc": {"bad": float("inf")}}},
                   {"extensions": {"abc": {"bad": "\ud801"}}}]
        for changes in invalid:
            with self.subTest(changes=changes), self.assertRaises(ProjectError):
                Document.from_dict(base | changes)
        for data in (b"\xff", b"[", b'{"a":1,"a":1}', b"[" * 1500 + b"]" * 1500,
                     json.dumps(base | {"extensions": {"abc": {"test": "unique"}}}).replace(
                         '"unique"', "[" * 34 + "1" + "]" * 34).encode()):
            self.path.write_bytes(data)
            with self.assertRaises(ProjectError):
                load_document(self.path)
        with patch.object(files, "MAX_BYTES", 12), self.assertRaises(ProjectError):
            load_document(self.path)

    def test_local_names_and_exclusive_writes(self):
        for text in ("//example/share/a", "\\\\example\\a", r"\\?\C:\x", "c:file", "file:stream",
                     "https://example.invalid/a", "nul.txt", ""):
            with self.subTest(text=text), self.assertRaises(ProjectError):
                local_file(text)
        with self.assertRaises(FileExistsError):
            save_as(self.changed, self.path)
        with self.assertRaises(ProjectError):
            save_as(self.original, self.root / "unknown.txt")
        self.assertEqual(load_document(self.path), self.original)
        self.assertFalse(list(self.root.glob("*.vvwriting")))

    def test_versions_and_bad_history_are_never_trusted(self):
        stamp = self.stamp
        for i in range(KEEP_VERSIONS + 2):
            stamp = save_document(Document(graph(str(i))), stamp, self.history)
        versions = self.history.versions(self.path)
        self.assertEqual(len(versions), KEEP_VERSIONS)
        self.assertEqual(self.history.version(self.path, versions[0]).project.name, str(KEEP_VERSIONS))
        self.assertFalse(self.history.versions(self.root / "other.vvp.json"))
        with self.assertRaises(ProjectError):
            self.history.version(self.path, Revision("../a", 0, 1))
        next(self.history.root.rglob(versions[0].key)).write_bytes(b"{}")
        with self.assertRaises(ProjectError):
            self.history.version(self.path, versions[0])
        self.assertEqual(load_document(self.path).project.name, str(KEEP_VERSIONS + 1))

    def test_backup_failure_commit_failure_and_external_conflict(self):
        with patch.object(self.history, "backup", side_effect=OSError("disk full")), self.assertRaises(OSError):
            save_document(self.changed, self.stamp, self.history)
        self.assertEqual(open_document(self.path), (self.original, self.stamp))
        with patch.object(Path, "replace", side_effect=OSError("read only")), self.assertRaises(OSError):
            save_document(self.changed, self.stamp, self.history)
        self.assertEqual(open_document(self.path), (self.original, self.stamp))
        self.assertFalse(list(self.root.glob("*.vvwriting")))
        original = self.history.backup

        def modify(path, data):
            original(path, data)
            path.write_bytes(b"external")

        with patch.object(self.history, "backup", side_effect=modify), self.assertRaises(Conflict):
            save_document(self.changed, self.stamp, self.history)
        self.assertEqual(self.path.read_bytes(), b"external")
        self.path.unlink()
        with self.assertRaises(Conflict):
            save_document(self.original, self.stamp, self.history)
        self.assertFalse(self.path.exists())

    def test_opposing_saves_cannot_both_commit_across_threads_or_processes(self):
        ready, proceed = Event(), Event()
        original = Path.replace

        def pause(temp, dest):
            ready.set()
            if not proceed.wait(10):
                raise TimeoutError("commit did not resume")
            return original(temp, dest)

        with patch.object(Path, "replace", pause), ThreadPoolExecutor(max_workers=1) as pool:
            writer = pool.submit(save_document, self.changed, self.stamp, self.history)
            try:
                self.assertTrue(ready.wait(5))
                with self.assertRaises(Conflict):
                    save_document(Document(graph("竞争")), self.stamp, self.history)
                cmd = ("import sys\nfrom vvpulse.project_files import _writer, Conflict, Path\n"
                       "try:\n with _writer(Path(sys.argv[1])): sys.exit(5)\nexcept Conflict: pass")
                process = subprocess.run([sys.executable, "-B", "-S", "-c", cmd, str(self.path)],
                                         capture_output=True, timeout=6,
                                         cwd=Path(__file__).resolve().parents[1])
                self.assertEqual(process.returncode, 0, process.stderr)
            finally:
                proceed.set()
            saved = writer.result(timeout=5)
        self.assertEqual(load_document(self.path), self.changed)
        with self.assertRaises(Conflict):
            save_document(Document(graph("过期")), self.stamp, self.history)
        save_document(self.original, saved, self.history)
        self.assertEqual(load_document(self.path), self.original)
        self.assertFalse(list(self.root.glob("*.vvwriting")))

    @unittest.skipIf(os.name == "nt", "Windows symlinks require special privileges")
    def test_symlink_rejected(self):
        path = self.root / "link.vvp.json"
        path.symlink_to(self.path)
        with self.assertRaises(ProjectError):
            load_document(path)
