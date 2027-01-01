"""A filtered wheel must not hide omissions from the independent install."""
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

BUILD = runpy.run_path(str(Path(__file__).resolve().parents[1] / "packaging/windows/build.py"))


class ComponentParityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.stage, self.installed = root / "stage", root / "install"
        for folder in (self.stage, self.installed):
            package = folder / "vvpulse_recordings"
            package.mkdir(parents=True)
            for module in BUILD["MODULES"]["recordings"]:
                (package / (module + ".py")).write_text("# synthetic", "ascii")
        self.verify()

    def verify(self):
        BUILD["verify_installed"]("recordings", self.stage, self.installed)

    def test_missing_runtime_module(self):
        (self.stage / "vvpulse_recordings/recording.py").unlink()
        with self.assertRaisesRegex(ValueError, "recording.py"):
            self.verify()

    def test_unlisted_subpackage(self):
        extra = self.installed / "vvpulse_recordings/internal"
        extra.mkdir()
        (extra / "extra.py").write_text("# unexpected", "ascii")
        with self.assertRaisesRegex(ValueError, "extra.py"):
            self.verify()

    def test_different_content_same_name(self):
        (self.installed / "vvpulse_recordings/preview.py").write_text("# other", "ascii")
        with self.assertRaisesRegex(ValueError, "preview.py"):
            self.verify()

    def test_probe_rename_only_retries_transient_windows_errors(self):
        busy = PermissionError()
        busy.winerror = 5
        source = Mock()
        target = self.stage / "absent"
        with patch("time.sleep") as sleep:
            source.rename.side_effect = [busy, None]
            BUILD["_move_probe"](source, target)
            sleep.assert_called_once()
            source.rename.side_effect = busy
            source.rename.reset_mock()
            with self.assertRaises(PermissionError):
                BUILD["_move_probe"](source, target)
            self.assertEqual(source.rename.call_count, 6)
            source.rename.reset_mock()
            with self.assertRaises(PermissionError):
                BUILD["_move_probe"](source, self.stage)
            source.rename.assert_called_once()
