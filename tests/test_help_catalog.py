"""Catalog reads only package metadata and bounded local resources, even under -S."""

import json
import os
from importlib import metadata
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from vvpulse import help_catalog as catalog
from vvpulse.sdk import Plugin, discover


def index(key="sample"):
    return {
        "schema": "vvpulse.help/1", "id": key, "title": "本地手册 Ω", "summary": "简介",
        "topics": [{"id": "intro", "title": "开始", "keywords": ["采样", "scope"],
                    "blocks": [{"kind": "step", "text": "第一步"}]}],
    }


class Guides(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.package = self.root / "sample_docs"
        self.folder = self.package / "help"
        self.folder.mkdir(parents=True)
        (self.package / "__init__.py").write_text("raise AssertionError('imported')", "utf-8")
        self.info = self.root / "sample-1.0.dist-info"
        self.info.mkdir()
        (self.info / "METADATA").write_text("Name: sample\nVersion: 1.0\n", "utf-8")
        (self.info / "entry_points.txt").write_text(
            "[vvpulse.providers]\nsample = sample_docs.nested:provider\n", "utf-8")
        self.dist = metadata.PathDistribution(self.info)
        self.file = self.folder / "index.json"
        self.write(index())

    def write(self, data):
        self.file.write_text(json.dumps(data, ensure_ascii=False), "utf-8")

    def guide(self):
        with patch("vvpulse.sdk.entry_points", return_value=self.dist.entry_points):
            studio, plugin = catalog.load_catalog(discover())
            self.assertEqual(studio.id, "studio")
            self.assertTrue(studio.available)
            self.assertEqual(plugin.id, "sample")
            return plugin

    def test_installed_metadata_no_plugin_imports_or_cwd_lookup(self):
        with patch.object(metadata.EntryPoint, "load", side_effect=AssertionError), \
                patch("vvpulse.sdk.find_spec", side_effect=AssertionError):
            guide = self.guide()
        self.assertTrue(guide.available)
        self.assertEqual(guide.title, "本地手册 Ω")
        self.assertEqual(guide.topics[0].keywords, ("采样", "scope"))
        self.assertIsNone(guide.topics[0].blocks[0].path)
        self.assertEqual([g.id for g in catalog.load_catalog()], ["studio"])
        self.file.unlink()
        self.assertFalse(self.guide().available)
        with patch.object(metadata.PathDistribution, "locate_file", return_value=Path(".")):
            self.assertFalse(self.guide().available)

    def test_sdk_conflict_and_source_checkout(self):
        entry, = self.dist.entry_points
        with patch("vvpulse.sdk.entry_points", return_value=[entry, entry]):
            with self.assertWarns(UserWarning):
                self.assertEqual(len(catalog.load_catalog(discover())), 1)
        host = self.root / "vvpulse"
        host.mkdir()
        (self.root / "pyproject.toml").touch()
        folder = self.root / "plugins" / "logic" / "vvpulse_logic" / "help"
        folder.mkdir(parents=True)
        (folder / "index.json").write_text(json.dumps(index("logic")), "utf-8")
        provider = Plugin("logic", "Logic", Mock(side_effect=AssertionError))
        bad = Plugin("other", "Other", Mock(side_effect=AssertionError))
        with patch.object(catalog, "_PACKAGE", host):
            studio, missing, logic = catalog.load_catalog([bad, provider])
            self.assertFalse(studio.available)
            self.assertFalse(missing.available)
            self.assertTrue(logic.available)
            self.assertEqual(logic.id, "logic")

    def test_schema_limits_plain_text_and_fallback(self):
        for bad in (
            {**index(), "id": "studio"}, {**index(), "schema": "vvpulse.help/2"},
            {**index(), "html": "x"}, {**index(), "topics": []},
            {**index(), "title": "a" * 129}, {**index(), "summary": "<i>text</i>"},
            {**index(), "title": "\x00"}, {**index(), "topics": index()["topics"] * 2},
        ):
            with self.subTest(item=bad):
                self.write(bad)
                self.assertFalse(self.guide().available)
        for bad in (b"\xff", b'{"schema":1,"schema":2}', b"[" * 5000,
                    b"x" * (catalog._MAX_INDEX + 1)):
            self.file.write_bytes(bad)
            self.assertFalse(self.guide().available)
        for block in (
            {"kind": "command", "text": "no"}, {"kind": "p", "text": "<img src='a'>"},
            {"kind": "p", "text": "https://example.invalid/"},
            {"kind": "p", "text": "x", "file": "a.png"},
            {"kind": "note", "text": "x" * 4097},
            {"kind": "video", "text": "x", "file": "https://example.invalid/a.mp4"},
            {"kind": "video", "text": "x", "file": "../a.mp4"},
            {"kind": "image", "text": "x", "file": "C:\\a.png"},
            {"kind": "image", "text": "x", "file": "//server/share/a.png"},
            {"kind": "image", "text": "x", "file": "con.png"},
            {"kind": "image", "text": "x", "file": "a.svg"},
        ):
            data = index()
            data["topics"][0]["blocks"] = [block]
            self.write(data)
            with patch.object(catalog, "_media", side_effect=AssertionError), self.assertRaises(ValueError):
                catalog.read_guide(self.folder, "sample")
            self.assertFalse(self.guide().available)

    def test_missing_damaged_or_unreadable_block_keeps_other_topics_and_media(self):
        data = index()
        data["topics"][0]["blocks"].extend([
            {"kind": "image", "file": "missing.png", "text": "原始图注"},
            {"kind": "video", "file": "demo.mp4", "text": "视频"},
            {"kind": "note", "text": "结尾"},
        ])
        data["topics"].append({"id": "next", "title": "继续", "keywords": [],
                               "blocks": [{"kind": "p", "text": "第二页"}]})
        self.write(data)
        image, movie = self.folder / "missing.png", self.folder / "demo.mp4"
        movie.write_bytes((catalog._PACKAGE / "help" / "intro.mp4").read_bytes())

        def check():
            guide = self.guide()
            self.assertTrue(guide.available)
            self.assertEqual([topic.id for topic in guide.topics], ["intro", "next"])
            self.assertEqual([(b.kind, b.text, b.path) for b in guide.topics[0].blocks], [
                ("step", "第一步", None), ("image", "原始图注", None),
                ("video", "视频", movie), ("note", "结尾", None),
            ])
            with self.assertRaises((ValueError, OSError)):
                catalog.read_guide(self.folder, "sample")

        check()
        for content in (b"", b"incomplete PNG"):
            image.write_bytes(content)
            check()
        image.write_bytes((catalog._PACKAGE / "help" / "overview.png").read_bytes())
        original = Path.open

        def selective_open(path, *args, **kwargs):
            if path == image:
                raise PermissionError()
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", selective_open):
            check()
        self.assertEqual(catalog.read_guide(self.folder, "sample"), self.guide())
        movie.unlink()
        self.assertEqual([b.path for b in self.guide().topics[0].blocks], [None, image, None, None])

    def test_invalid_media_cannot_evade_per_file_and_per_book_limits(self):
        data = index()
        for name in ("a.png", "b.png", "c.png"):
            data["topics"][0]["blocks"].append({"kind": "image", "text": "图", "file": name})
        self.write(data)
        for name in ("a.png", "b.png", "c.png"):
            with (self.folder / name).open("wb") as stream:
                stream.truncate(catalog._MAX_MEDIA)
        self.assertFalse(self.guide().available)
        (self.folder / "c.png").unlink()
        self.assertTrue(self.guide().available)
        with (self.folder / "b.png").open("wb") as stream:
            stream.truncate(catalog._MAX_MEDIA + 1)
        self.assertFalse(self.guide().available)

    def test_bad_media_link_still_rejects_the_guide(self):
        data = index()
        data["topics"][0]["blocks"].append({"kind": "image", "text": "图", "file": "local.png"})
        self.write(data)
        other = self.root / "outside"
        other.write_bytes(b"invalid")
        os.link(other, self.folder / "local.png")
        self.assertFalse(self.guide().available)

    def test_media_headers_rechecked_and_size_limited(self):
        book = index()
        blocks = book["topics"][0]["blocks"]
        for name, kind in (("overview.png", "image"), ("movie.mp4", "video"), ("clip.webm", "video")):
            blocks.append({"kind": kind, "text": "预览", "file": name})
        self.write(book)
        png = self.folder / "overview.png"
        png.write_bytes((catalog._PACKAGE / "help" / "overview.png").read_bytes())
        movie = self.folder / "movie.mp4"
        movie.write_bytes((catalog._PACKAGE / "help" / "intro.mp4").read_bytes())
        clip = self.folder / "clip.webm"
        clip.write_bytes(b"\x1aE\xdf\xa3\x87B\x82\x84webm")
        guide = self.guide()
        self.assertTrue(guide.available)
        self.assertEqual([b.path for b in guide.topics[0].blocks], [None, png, movie, clip])
        with patch.object(catalog, "_MAX_MEDIA", 8), self.assertRaises(ValueError):
            catalog.read_guide(self.folder, "sample")
        movie.write_bytes(b"#EXTM3U\nhttps://example.invalid")
        with self.assertRaises(ValueError):
            catalog.validate_media(movie, "video")
        self.assertEqual([b.path for b in self.guide().topics[0].blocks], [None, png, None, clip])
        with self.assertRaises(ValueError):
            catalog.read_guide(self.folder, "sample")
        png.write_bytes(png.read_bytes()[:16] + b"\xff" * 24)
        with self.assertRaises(ValueError):
            catalog.validate_media(png, "image")
        self.assertFalse(self.guide().available)

    def test_reject_hard_links(self):
        try:
            os.link(self.file, self.root / "another.json")
        except OSError:
            self.skipTest("Hard links unavailable")
        self.assertFalse(self.guide().available)

    def test_reject_symlinked_parent(self):
        target = self.root / "renamed"
        self.folder.rename(target)
        try:
            self.folder.symlink_to(target, target_is_directory=True)
        except OSError:
            if os.name == "nt":
                self.skipTest("Creating symlinks is disabled")
            raise
        self.assertFalse(self.guide().available)
