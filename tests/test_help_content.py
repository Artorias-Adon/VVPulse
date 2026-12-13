"""Validate the shipped offline guides without importing optional providers."""

from pathlib import Path
import shutil
import subprocess
import unittest

from PySide6.QtGui import QImage

from vvpulse.components import COMPONENT_IDS
from vvpulse.help_catalog import read_guide, validate_media

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = {"studio": ROOT / "vvpulse" / "help"}
FOLDERS.update({key: ROOT / "plugins" / key / f"vvpulse_{key}" / "help" for key in COMPONENT_IDS})
FFMPEG = shutil.which("ffmpeg")


class HelpContentTests(unittest.TestCase):
    def test_catalog_steps_local_media_and_package_size(self):
        for key, folder in FOLDERS.items():
            with self.subTest(guide=key):
                guide = read_guide(folder, key)
                self.assertGreaterEqual(len(guide.topics), 3)
                self.assertEqual(guide.topics[0].id, "start")
                self.assertTrue(all(t.keywords for t in guide.topics))
                first = guide.topics[0].blocks
                self.assertGreaterEqual(sum(block.kind == "step" for block in first), 2)
                media = [block for block in first if block.path is not None]
                self.assertEqual([b.kind for b in media], ["image", "video"])
                for block in media:
                    self.assertEqual(block.path.parent, folder)
                    validate_media(block.path, block.kind)
                image = QImage(str(media[0].path))
                self.assertFalse(image.isNull())
                self.assertGreaterEqual(image.width(), 490)
                self.assertGreaterEqual(image.height(), 400)
                paths = set(folder.iterdir())
                self.assertEqual(paths, {folder / "index.json", folder / "overview.png", folder / "intro.mp4"})
                self.assertLessEqual(sum(p.stat().st_size for p in paths), 2560 * 1024)

    @unittest.skipUnless(FFMPEG, "Full video decode requires local FFmpeg")
    def test_decode_all_video_frames(self):
        for key, folder in FOLDERS.items():
            with self.subTest(guide=key):
                output = subprocess.run(
                    [FFMPEG, "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file,pipe",
                     "-i", str(folder / "intro.mp4"), "-map", "0:v:0", "-f", "null", "-"],
                    capture_output=True, timeout=30,
                )
                self.assertEqual(output.returncode, 0, output.stderr)
