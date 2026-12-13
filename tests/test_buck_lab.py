"""Check both pairs exported by the standalone Teaching plugin."""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from vvpulse.core import Project

PLUGINS = Path(__file__).resolve().parents[1] / "plugins"
with patch.object(sys, "path", [str(PLUGINS / name) for name in ("teaching", "recordings", "simulation")]
                  + sys.path):
    import vvpulse_teaching as teaching
    from vvpulse_recordings import provider as recordings, read_recording
    from vvpulse_simulation.binding import Binding
    from vvpulse_simulation.circuit import load_circuit
    from vvpulse_simulation.circuit_io import analyze


class BuckLab(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "buck-lab"
        self.project = self.folder / "buck.vvp.json"
        self.reference = self.folder / "buck-reference.csv"

    def test_reference_matches_switching_and_all_mapped_probes(self):
        teaching.export_buck(self.folder)
        self.assertEqual({f.name for f in self.folder.iterdir()},
                         {"buck.circuit.json", "buck.csv", "buck.vvp.json", "buck-reference.csv"})
        project = Project.load(self.project)
        self.assertEqual([(s.id, s.unit) for s in project.signals], [("sw_v", "V"), ("i", "A"), ("v", "V")])
        self.assertEqual(len({s.node for s in project.signals}), 3)
        self.assertEqual([(link.source, link.target) for link in project.links], [("sw", "L"), ("L", "out")])
        recording = read_recording(project, self.reference)
        self.assertEqual(recording.times, tuple(range(0, 20_000_001, 1000)))
        circuit = load_circuit(self.folder / "buck.circuit.json")
        analysis = analyze(circuit, self.folder / "buck.csv", method="trapezoidal")
        self.assertEqual(analysis.record.measured["v"], [s.value for s in recording.samples["v"]])
        mapping = Binding.create(analysis, project, {p.id: p.id for p in circuit.probes})
        self.assertEqual(mapping.sample_count, 60_003)
        self.assertEqual(mapping.quality, "simulation_synthetic")
        for key, column in recording.samples.items():
            self.assertEqual(tuple(s.timestamp_ns for s in column), recording.times)
            self.assertEqual({s.quality for s in column}, {"simulation_synthetic"})
            self.assertLess(max(abs(s.value - v) for s, v in zip(column, analysis.trace.values[key])), 1e-5)
            self.assertEqual(mapping.runtime_at(25).latest(key).value, analysis.trace.values[key][25])
        self.assertGreater(recording.frame(24)["sw_v"].value, 23)
        self.assertLess(recording.frame(25)["sw_v"].value, 0)
        self.assertGreater(recording.frame(50)["sw_v"].value, 23)
        for k in (0, 24, 25, 49, 50, 20_000):
            frame = recording.frame(k)
            upper, lower = (0.05, 100_000) if k % 50 < 25 else (100_000, 0.05)
            sw = frame["sw_v"].value
            self.assertAlmostEqual((24 - sw) / upper - sw / lower, frame["i"].value, places=10)

    def test_refuse_existing_folder_and_preserve_unrelated_files_on_failure(self):
        self.folder.mkdir()
        self.reference.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            teaching.export_buck(self.folder)
        self.assertEqual(list(self.folder.iterdir()), [self.reference])
        self.assertEqual(self.reference.read_bytes(), b"keep")
        other = self.folder.with_name("other")
        with patch.object(teaching, "_buck_rows", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                teaching.export_buck(other)
        self.assertFalse(other.exists())

        def fail(reference):
            reference.writerow((0, "v", 0, "simulation_synthetic"))
            (other / "note.txt").write_bytes(b"keep")
            raise ValueError("interrupted")

        with patch.object(teaching, "_buck_rows", fail), self.assertRaises(ValueError):
            teaching.export_buck(other)
        self.assertEqual(list(other.iterdir()), [other / "note.txt"])
        self.assertEqual((other / "note.txt").read_bytes(), b"keep")

    def test_export_button_to_recordings_graph(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QLabel, QPushButton
        from vvpulse_recordings.preview import Preview

        app = QApplication.instance() or QApplication([])

        def export(dialog):
            dialog.show()
            dialog.resize(dialog.minimumWidth(), dialog.sizeHint().height())
            app.processEvents()
            button = next(b for b in dialog.findChildren(QPushButton) if b.text() == "导出同步降压实验…")
            button.click()
            app.processEvents()
            self.assertTrue(any("buck-reference.csv" in label.text() for label in dialog.findChildren(QLabel)))
            self.assertFalse(dialog.grab().isNull())
            dialog.reject()
            return dialog.result()

        def play(dialog):
            self.assertIsInstance(dialog, Preview)
            dialog.show()
            app.processEvents()
            dialog.seek(24)
            self.assertGreater(dialog.cursor.latest("sw_v").value, 23)
            dialog.next.click()
            self.assertLess(dialog.cursor.latest("sw_v").value, 0)
            self.assertEqual(dialog.origin.text(), "合成数据")
            self.assertEqual(set(dialog.diagram.cards), {"sw", "L", "out"})
            self.assertTrue(all(card.tag == "合成" for card in dialog.diagram.cards.values()))
            self.assertFalse(dialog.grab().isNull())
            dialog.open_button.click()
            return dialog.result()

        with patch.object(QDialog, "exec", export), patch.object(
                QFileDialog, "getExistingDirectory", return_value=str(self.folder.parent)):
            self.assertIsNone(teaching.provider.open(None))
        files = [(str(path), "") for path in (self.project, self.reference)]
        with patch.object(QDialog, "exec", play), patch.object(QFileDialog, "getOpenFileName", side_effect=files):
            runtime = recordings.open(None)
        self.assertEqual(runtime.mode, "replay")
        self.assertEqual(runtime.latest("i").timestamp_ns, 25_000)
        self.assertEqual(runtime.latest("i").quality, "simulation_synthetic")
        self.assertEqual(set(runtime.snapshot()), {"sw_v", "i", "v"})
