"""Synthetic legacy definitions only. No icomm imports, real recordings or drivers."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest.mock import patch

from vvpulse.core import Project, ProjectError
from vvpulse.legacy import convert, read_legacy
from vvpulse.project_files import Document, Requirement, save_as


def sample():
    return {
        "version": 1, "name": "SYNTHETIC_PRIVATE",
        "channels": [{"name": "hidden", "options": {"password": "never-include"}}],
        "devices": [
            {"name": "Source", "channel": "hidden", "unit_id": 73, "points": [
                {"name": "out", "label": "Output", "unit": "mV", "address": 696969,
                 "commands": "never-include", "writable": True, "path": "never-include"},
                {"name": "buffer", "kind": "array", "count": 4096},
            ]},
            {"name": "Load", "points": [{"name": "in", "unit": "A"}]},
            {"name": "Sensor", "points": [{"name": "x", "unit": "m/s²"}]},
        ],
        "diagram": {
            "svg_background": "https://example.invalid/never-include",
            "nodes": [
                {"id": "left", "action": "device", "target": "Source", "x": 0.1, "y": 0.4,
                 "switch_point": "never-include", "values": [{"point": "Source.out"}]},
                {"id": "right", "value_point": "Load.in", "x": 0.7, "y": 0.4},
                {"id": "unknown", "action": "url", "target": "https://example.invalid"},
            ],
            "links": [{"source": "left", "target": "right", "label": "never-include"},
                      {"source": "left", "target": "unknown"}],
        },
        "storage": {"path": "never-include"}, "notes": "never-include",
        "periodic_writes": [{"name": "never-include"}],
    }


class LegacyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "project.json"
        self.path.write_text(json.dumps(sample()), encoding="utf-8-sig")
        self.archive = self.root / "preview.iprj"

    def pack(self, *extra, raw=None, kind=zipfile.ZIP_DEFLATED):
        with warnings.catch_warnings(), zipfile.ZipFile(self.archive, "w", kind) as archive:
            warnings.simplefilter("ignore", UserWarning)
            archive.writestr("project.json", self.path.read_bytes() if raw is None else raw)
            for name in extra:
                archive.writestr(name, b"NEVER-INCLUDE")

    def test_allowlist_units_positions_and_names(self):
        source = read_legacy(self.path)
        migration = convert(source)
        result = migration.project
        self.assertEqual(len(result.nodes), 3)
        self.assertEqual([s.unit for s in result.signals], ["mV", "A", "m/s²"])
        self.assertEqual(len(result.links), 1)
        self.assertEqual((result.links[0].source, result.links[0].target), ("d1", "d2"))
        self.assertEqual((result.nodes[0].x, result.nodes[1].y), (120.0, 304.0))
        self.assertGreater(result.nodes[2].y, result.nodes[1].y)
        stats = migration.statistics
        self.assertEqual((stats["placed"], stats["skipped_links"], stats["skipped_points"]), (2, 1, 1))
        anonymized = json.dumps(result.to_dict())
        for private in ("PRIVATE", "Source", "Load", "Sensor", "Output", "696969", "never-include"):
            self.assertNotIn(private, anonymized)
        named = convert(source, keep_names=True, keep_units=False)
        self.assertEqual(named.project.signals[0].name, "Output")
        self.assertEqual(named.project.nodes[0].name, "Source")
        self.assertTrue(all(not s.unit for s in named.project.signals))
        self.assertNotIn("never-include", json.dumps(named.project.to_dict()))
        self.assertNotIn("PRIVATE", json.dumps(named.summary()))

    def test_link_omissions_are_disjoint_and_preserve_direction(self):
        data = sample()
        data["diagram"]["links"].extend([
            {"source": "left", "target": "left"},
            {"source": "left", "target": "right"},
            {"source": "right", "target": "left"},
        ])
        self.path.write_text(json.dumps(data), encoding="utf-8")
        stats = convert(read_legacy(self.path)).summary()
        self.assertEqual((stats["unresolved_links"], stats["same_device_links"],
                          stats["duplicate_links"]), (1, 1, 1))
        self.assertEqual((stats["links"], stats["skipped_links"]), (2, 3))

    def test_duplicates_and_mixed_hosts_are_never_guessed(self):
        for mode in ("same_name", "point", "id", "mix", "unknown", "multitarget"):
            data = sample()
            if mode == "same_name":
                data["devices"].append(data["devices"][0])
            elif mode == "point":
                data["devices"][1]["points"].append({"name": "in"})
            elif mode == "id":
                data["diagram"]["nodes"].append({"id": "left", "target": "Sensor"})
            elif mode == "mix":
                data["diagram"]["nodes"][0]["value_point"] = "Load.in"
            elif mode == "multitarget":
                data["diagram"]["nodes"][0]["target"] = "Sensor|Source"
            else:
                data["diagram"]["nodes"][0]["target"] = "Missing"
            with self.subTest(mode=mode):
                self.path.write_text(json.dumps(data), encoding="utf-8")
                project = convert(read_legacy(self.path), keep_names=True).project
                self.assertFalse(project.links)
                self.assertEqual(len({n.id for n in project.nodes}), len(data["devices"]))
                self.assertEqual(len({s.id for s in project.signals}), len(project.signals))

    def test_even_opt_in_names_filter_obvious_locations_and_credentials(self):
        data = sample()
        data["name"] = "https://example.invalid"
        data["devices"][0]["name"] = "192.0.2.1"
        data["devices"][1]["points"][0].update({"label": "password=hidden", "unit": "hidden"})
        data["devices"][2]["name"] = r"C:\synthetic\name"
        self.path.write_text(json.dumps(data), encoding="utf-8")
        named = convert(read_legacy(self.path), keep_names=True)
        output = json.dumps(named.project.to_dict())
        for token in ("example.invalid", "192.0.2.1", "hidden", "synthetic"):
            self.assertNotIn(token, output)
        self.assertEqual(named.statistics["omitted_units"], 1)

    def test_flat_archive_opens_only_definition(self):
        self.pack("manifest.json", "history.db", "parameters.csv", "diagram.svg")
        opened = []
        handle = zipfile.ZipFile.open

        def trace(archive, info, *args, **kwargs):
            opened.append(info.filename)
            return handle(archive, info, *args, **kwargs)

        before = set(self.root.iterdir())
        with patch.object(zipfile.ZipFile, "open", trace):
            result = convert(read_legacy(self.archive))
        self.assertEqual(opened, ["project.json"])
        self.assertEqual(set(self.root.iterdir()), before)
        self.assertEqual(result.project, convert(read_legacy(self.path)).project)
        self.assertEqual(result.statistics["skipped_members"], 4)

    def test_reject_malformed_unsafe_oversized_and_ambiguous_archives(self):
        symbolic = zipfile.ZipInfo("alias")
        symbolic.external_attr = (stat.S_IFLNK | 0o777) << 16
        for extra in ("project.json", "PROJECT.JSON", "../outside", "a/b", "/root", "C:tag",
                      "a\\b", "name.", "name ", ".","other/", symbolic):
            self.pack(extra)
            with self.subTest(extra=extra), self.assertRaises(ProjectError):
                read_legacy(self.archive)
        with zipfile.ZipFile(self.archive, "w") as archive:
            archive.writestr("notes.json", self.path.read_bytes())
        with self.assertRaises(ProjectError):
            read_legacy(self.archive)
        self.pack(*(str(i) for i in range(32)))
        with self.assertRaises(ProjectError):
            read_legacy(self.archive)
        self.pack(kind=zipfile.ZIP_BZIP2)
        with self.assertRaises(ProjectError):
            read_legacy(self.archive)
        self.pack()
        encoded = self.archive.read_bytes()
        for corrupt in (b"x", encoded[:-1], encoded.replace(b"project.json", b"hidden0.json", 1),
                        encoded[:43] + bytes([encoded[43] ^ 255]) + encoded[44:]):
            self.archive.write_bytes(corrupt)
            with self.assertRaises(ProjectError):
                read_legacy(self.archive)
        self.pack()
        for constant in ("MAX_ARCHIVE", "MAX_EXPANDED", "MAX_BYTES"):
            with patch("vvpulse.legacy_io." + constant, 4), self.assertRaises(ProjectError):
                read_legacy(self.archive)

    def test_reject_unknown_schema_bad_shapes_and_names(self):
        for raw in (b'{"devices":[],"devices":[]}', b'{"devices":[],"schema":"x"}',
                    b'{"version":true,"devices":[]}', b"{}", b'{"devices":"not-array"}',
                    b'{"devices":[{}]}', b'{"devices":[{"name":"a","points":[1]}]}',
                    b'{"devices":[],"diagram":{"links":{}}}', b'{"devices":[],"other":NaN}'):
            self.path.write_bytes(raw)
            with self.subTest(raw=raw), self.assertRaises(ProjectError):
                convert(read_legacy(self.path))
        other = self.root / "unrelated.json"
        other.write_text('{"devices":[]}', encoding="utf-8")
        with self.assertRaises(ProjectError):
            read_legacy(other)

    def test_raw_backup_is_exclusive_and_detects_change_after_preview(self):
        source = read_legacy(self.path)
        copy = self.root / "copy.json"
        source.backup(copy)
        self.assertEqual(copy.read_bytes(), self.path.read_bytes())
        with self.assertRaises(FileExistsError):
            source.backup(self.path)
        with self.assertRaises(ProjectError):
            source.backup(self.archive)
        self.path.write_bytes(b"{}")
        with self.assertRaises(ProjectError):
            source.backup(self.root / "other.json")

    def cli(self, *args):
        process = subprocess.run([sys.executable, "-B", "-S", "-X", "utf8", "-m", "vvpulse",
                                  *args, "--json"], cwd=Path(__file__).resolve().parents[1],
                                 capture_output=True, encoding="utf-8", timeout=15)
        self.assertFalse(process.stderr, process.stderr)
        self.assertNotIn(str(self.root), process.stdout)
        return process.returncode, json.loads(process.stdout)

    def test_cli_preview_explicit_conversion_and_backup_no_sensitive_stdout(self):
        self.pack("history.db")
        original = self.archive.read_bytes()
        code, report = self.cli("migrate", self.archive, "--keep-names")
        self.assertEqual((code, report["saved"]), (0, False))
        self.assertNotIn("PRIVATE", json.dumps(report))
        self.assertEqual(len(list(self.root.iterdir())), 2)
        dest, backup = self.root / "result.vvp.json", self.root / "copy.iprj"
        args = ("migrate", self.archive, "--output", dest, "--backup", backup, "--drop-units")
        code, report = self.cli(*args)
        self.assertEqual((code, report["saved"], report["backup_saved"]), (0, True, True))
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertFalse(any(s.unit for s in Project.load(dest).signals))
        self.assertEqual(self.cli(*args)[0], 1)
        self.assertEqual(self.cli("migrate", self.archive, "--backup", backup)[0], 1)
        self.assertEqual(self.cli("migrate", self.archive, "--output", self.archive)[0], 1)
        self.assertEqual(self.archive.read_bytes(), original)

    def test_headless_envelope_manifest_deps_inspect(self):
        doc = Document.package(Project("private", (), (), ()), [Requirement("unknown", "1")],
                               {"unknown": {"note": "NEVER_INCLUDE"}})
        path = self.root / "new.vvpack.json"
        save_as(doc, path)
        out = self.root / "list.vvmanifest.json"
        self.assertEqual(self.cli("manifest", path, "--output", out), (0, doc.manifest()))
        self.assertEqual(json.loads(out.read_text("utf-8")), doc.manifest())
        self.assertEqual(self.cli("manifest", path, "--output", out)[0], 1)
        self.assertEqual(self.cli("inspect", path), (0, doc.project.to_dict()))
        self.assertEqual(self.cli("validate", path)[1]["schema"], "vvpulse.package/1")
        code, result = self.cli("deps", path)
        self.assertEqual(code, 3)
        self.assertEqual(result["checks"][0]["status"], "missing")
        self.assertNotIn("NEVER_INCLUDE", json.dumps(result))
