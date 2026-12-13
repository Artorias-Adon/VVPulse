import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vvpulse.core import Node, Project, Sample, Signal

ROOT = Path(__file__).resolve().parents[1] / "plugins" / "recordings"
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from vvpulse_recordings import provider, read_recording

HEADER = "time_ns,signal,value,quality\n"
DATA = HEADER + "11,A,0,good\n12,B,true,good\n12,A,2,stale\n20,B,false,bad\n"


class RecordingTests(unittest.TestCase):
    def setUp(self):
        self.project = Project(
            "回放", (Node("meter", "表计", 100, 100),), (),
            (Signal("A", "meter", "电压", "V"), Signal("B", "meter", "就绪")),
        )
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "samples.csv"
        self.path.write_text(DATA, encoding="utf-8-sig")

    def test_forward_and_reverse(self):
        recording = read_recording(self.project, self.path)
        self.assertEqual(recording.times, (11, 12, 20))
        last = recording.runtime_at(2)
        self.assertEqual(last.mode, "replay")
        self.assertEqual(last.latest("A"), Sample("A", 2.0, 12, "stale"))
        self.assertIs(last.latest("B").value, False)
        self.assertIs(recording.frame(1)["B"].value, True)
        first = recording.runtime_at(0)
        self.assertIsNone(first.latest("B"))
        self.assertIs(type(first.latest("A").value), float)
        self.assertIs(last.latest("B").value, False)

    def test_invalid_rows_never_produce_partial_frames(self):
        for row in (
            "21,a,1,good", "21,A,1,", "21,A,NaN,good", "21,B,inf,good", "21,A,x,good",
            "20,B,1,good", "12,A,1,good", "-1,A,1,good", "5.1,A,1,good", "21,A,1",
        ):
            with self.subTest(row=row):
                self.path.write_text(DATA + row, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "第 6 行"):
                    read_recording(self.project, self.path)
        for header in ("", HEADER, "time_ns,signal,value,value"):
            self.path.write_text(header, encoding="utf-8")
            with self.assertRaises(ValueError):
                read_recording(self.project, self.path)

    def test_slider_to_workspace_and_cancel(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QFileDialog
        from vvpulse_recordings.preview import Preview

        app = QApplication.instance() or QApplication([])
        document = self.path.with_name("source.vvp.json")
        self.project.save(document)

        def choose_first(dialog):
            self.assertEqual(dialog.slider.value(), 2)
            self.assertEqual(dialog.model.data(dialog.model.index(0, 5)), "12")
            dialog.slider.setValue(0)
            self.assertEqual(dialog.model.data(dialog.model.index(1, 4)), "尚无数据")
            return 1

        with patch.object(QFileDialog, "getOpenFileName", side_effect=[
            (str(document), ""), (str(self.path), ""), (str(document), ""), ("", ""),
        ]), patch.object(Preview, "exec", choose_first):
            runtime = provider.open(None)
            self.assertEqual(runtime.snapshot(), {"A": Sample("A", 0, 11)})
            self.assertIsNone(provider.open(None))
        app.processEvents()
        self.assertEqual(self.path.read_text(encoding="utf-8-sig"), DATA)
        self.assertEqual(sorted(self.path.parent.iterdir()), sorted((document, self.path)))
