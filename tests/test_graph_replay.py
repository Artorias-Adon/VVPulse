"""Synthetic playback over sparse and mapped recordings, without device I/O."""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog

from vvpulse.core import Link, Node, Project, Runtime, Sample, Signal
from vvpulse.studio import MainWindow

ROOT = Path(__file__).resolve().parents[1] / "plugins"
with patch.object(sys, "path", [str(ROOT / n) for n in ("recordings", "simulation", "teaching")] + sys.path):
    from vvpulse_recordings import provider, read_recording
    from vvpulse_recordings.preview import Preview
    from vvpulse_recordings.recording import Cursor, Recording, Timeline
    from vvpulse_simulation.binding import Binding
    from vvpulse_simulation.circuit import load_circuit
    from vvpulse_simulation.circuit_io import analyze
    from vvpulse_teaching import export_buck


def project():
    return Project(
        "稀疏回放", (Node("a", "输入", 0, 0), Node("b", "输出", 270, 0),
                 Node("c", "未配置", 270, 150)),
        (Link("a", "b", "测量"),),
        (Signal("A", "a", "电压", "V"), Signal("B", "b", "电流", "A"),
         Signal("C", "b", "状态"), Signal("D", "a", "未记录")),
    )


def sparse():
    start = 99_999_999_999_000_000_000
    times = tuple(start + delta for delta in (0, 10, 600, 601, 1000))
    return Recording(project(), times, {
        "A": [Sample("A", 1, times[0]), Sample("A", 0, times[3])],
        "B": [Sample("B", 5, times[2], "stale"), Sample("B", 10, times[4], "simulation")],
        "C": [Sample("C", True, times[1]), Sample("C", False, times[3], "simulation_synthetic")],
    })


class TimeTests(unittest.TestCase):
    def test_irregular_axis_uses_integer_deltas_and_holds(self):
        t = Timeline(sparse().times)
        self.assertEqual(t.span, 1000)
        t.resume()
        for ns, index in ((0, 0), (10, 1), (599, 1), (600, 2), (601, 3), (999, 3), (1000, 4)):
            self.assertEqual(t.advance(ns, (1, 1)), index)
        t.resume()
        self.assertEqual(t.advance(300_000, (1, 1000)), 1)
        t.resume()
        self.assertEqual(t.advance(150, (2, 1)), 2)
        self.assertEqual(t.position, 600)

    def test_all_forward_and_reverse_pairs_match_reference(self):
        recording = sparse()
        cursor = Cursor(recording)
        state = cursor.values
        for i in range(len(recording.times)):
            for j in range(len(recording.times)):
                cursor.seek(i)
                before = dict(cursor.values)
                changed = cursor.seek(j)
                self.assertIs(cursor.values, state)
                expected = recording.frame(j)
                self.assertEqual(state, expected)
                self.assertEqual(changed, {k for k in before.keys() | expected.keys()
                                           if before.get(k) != expected.get(k)})
                self.assertTrue(all(s.timestamp_ns <= recording.times[j] for s in state.values()))
        with self.assertRaises(IndexError):
            cursor.seek(-1)


class GraphReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def open(self, recording=None):
        w = Preview(None, recording or sparse())
        w.resize(810, 450)
        w.show()
        self.app.processEvents()
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.reject)
        return w

    def test_slider_node_and_table_share_one_cursor(self):
        w = self.open()
        self.assertLessEqual(w.minimumSizeHint().width(), 810)
        self.assertLessEqual(w.minimumSizeHint().height(), 450)
        self.assertIn("合成", w.origin.text())
        self.assertEqual(w.slider.value(), 4)
        card = w.diagram.cards["b"]
        QTest.mouseClick(w.diagram.viewport(), Qt.LeftButton, Qt.NoModifier,
                         w.diagram.mapFromScene(card.pos()))
        self.assertEqual(w.node_id, "b")
        self.assertEqual(w.tracks.rows[0].id, "B")
        self.assertEqual(card.tag, "仿真")
        w.slider.setValue(3)
        self.assertTrue(card.warning)
        self.assertIn("stale", card.toolTip())
        self.assertEqual(w.tracks.index(0, 0).data(Qt.UserRole)[1].timestamp_ns, w.timeline.times[2])
        self.assertFalse(w.grab().isNull())
        w.tabs[1].click()
        w.first.click()
        self.assertEqual(w.views.currentWidget(), w.table)
        self.assertEqual(w.model.index(1, 4).data(), "尚无数据")
        self.assertIsNone(w.cursor.latest("B"))
        self.assertIsNone(w.cursor.latest("C"))
        self.assertIn("未采样", card.reading)
        self.assertFalse(card.warning)
        self.assertEqual(card.tag, "")
        w.tabs[0].click()
        self.assertEqual(w.node_id, "b")
        w.next.click()
        self.assertEqual(w.slider.value(), 1)
        self.assertIs(w.cursor.latest("C").value, True)
        w.previous.click()
        self.assertEqual(w.slider.value(), 0)
        w.last.click()
        self.assertEqual(w.slider.value(), 4)
        w.devices.setCurrentIndex(w.devices.findData("c"))
        self.assertEqual(w.tracks.rowCount(), 0)
        self.assertFalse(w.grab().isNull())

    def test_scrub_gap_pause_resume_and_speed_change(self):
        w = self.open()
        w.play()
        self.assertEqual(w.cursor.index, 0)
        self.assertTrue(w.timer.isActive())
        QTest.mouseClick(w.slider, Qt.LeftButton, Qt.NoModifier,
                         QPoint(w.slider.width() // 2, w.slider.height() // 2))
        self.assertFalse(w.timer.isActive())
        self.assertEqual(w.cursor.index, 1)
        self.assertAlmostEqual(w.timeline.position, 500, delta=2)
        self.assertIsNone(w.cursor.latest("B"))
        w.clock = Mock()
        w.clock.nsecsElapsed.return_value = 0
        w.speed.setCurrentIndex(5)  # 1x
        w.scrub(500)
        w.play()
        w.clock.nsecsElapsed.return_value = 100
        w.tick()
        self.assertEqual(w.cursor.index, 2)
        w.speed.setCurrentIndex(6)  # 2x
        w.clock.nsecsElapsed.return_value = 1
        w.tick()
        self.assertEqual(w.timeline.position, 602)
        w.pause()
        w.clock.nsecsElapsed.return_value = 6000
        w.tick()
        self.assertEqual(w.timeline.position, 602)
        w.play()
        w.tick()
        self.assertEqual(w.cursor.index, 4)
        self.assertFalse(w.timer.isActive())

    def test_single_frame_does_not_start_timer(self):
        recording = Recording(project(), (0,), {"A": [Sample("A", 5, 0)]})
        w = self.open(recording)
        w.play()
        self.assertFalse(w.timer.isActive())
        self.assertFalse(w.play_button.isEnabled())
        self.assertTrue(w.open_button.isEnabled())
        self.assertEqual(w.diagram.cards["a"].reading, "5 V")

    def test_close_and_reopen_stops_pending_ticks(self):
        for _ in range(8):
            w = Preview(None, sparse())
            w.show()
            w.play()
            self.app.processEvents()
            self.assertTrue(w.timer.isActive())
            w.close()
            self.assertFalse(w.timer.isActive())
            self.assertEqual(w.result(), QDialog.Rejected)
            w.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_accept_freezes_frame_at_press_even_after_switching_views(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "engineering.vvp.json"
            project().save(path)
            record = Path(tmp) / "record.csv"
            record.write_text("time_ns,signal,value,quality\n0,A,0,good\n10,A,1,good\n"
                              "30,B,10,simulation\n31,A,2,good\n", encoding="utf-8")
            active = Runtime(project())
            active.apply([Sample("A", 999, 100)])
            before = active.snapshot()
            host = MainWindow(active, [provider])
            self.addCleanup(host.deleteLater)
            original = read_recording(project(), record)

            def open_frame(w):
                w.show()
                w.seek(1)
                w.play()
                w.tabs[1].click()
                w.pause()
                w.tabs[0].click()
                w.play()
                w.clock = Mock()
                w.clock.nsecsElapsed.return_value = 12_000_000_000
                QTest.mousePress(w.open_button, Qt.LeftButton)
                self.assertFalse(w.timer.isActive())
                w.tick()
                QTest.mouseRelease(w.open_button, Qt.LeftButton)
                self.assertEqual(w.cursor.index, 1)
                return w.result()

            def cancel(w):
                w.show()
                w.play()
                w.reject()
                return w.result()

            with patch.object(QFileDialog, "getOpenFileName", side_effect=[
                    (str(path), ""), (str(record), ""), (str(path), ""), (str(record), "")]):
                with patch.object(Preview, "exec", cancel), patch.object(host, "_warning") as warning:
                    host._open_provider(provider)
                    warning.assert_not_called()
                    self.assertIs(host.runtime, active)
                with patch.object(Preview, "exec", open_frame), patch.object(host, "_warning") as warning:
                    host._open_provider(provider)
                    warning.assert_not_called()
                    result = host.runtime
                self.assertEqual(result.mode, "replay")
                self.assertEqual(result.snapshot(), original.frame(1))
            self.assertEqual(before, active.snapshot())

    def test_synchronous_buck_full_export_replays_without_frame_copies(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / "buck-lab"
            export_buck(folder)
            teaching = Project.load(folder / "buck.vvp.json")
            reference = read_recording(teaching, folder / "buck-reference.csv")
            self.assertEqual(sum(map(len, reference.samples.values())), 60003)
            self.assertEqual(len(reference.times), 20001)
            source = self.open(reference)
            source.seek(8062)
            self.assertEqual(source.cursor.values, reference.frame(8062))
            self.assertEqual({s.quality for s in source.cursor.values.values()}, {"simulation_synthetic"})
            self.assertEqual({c.tag for c in source.diagram.cards.values()}, {"合成"})
            source.reject()
            circuit = load_circuit(folder / "buck.circuit.json")
            data = analyze(circuit, folder / "buck.csv", substeps=2)
            mapped = Binding.create(data, teaching, {key: key for key in ("i", "sw_v", "v")})
            self.assertEqual(set(mapped.runtime_at(8062).snapshot()), {"i", "sw_v", "v"})
            target = project()
            output = folder / "replay.csv"
            Binding.create(data, target, {"v": "A", "i": "B"}).export(output)
            recording = read_recording(target, output)
            self.assertEqual(sum(map(len, recording.samples.values())), 40002)
            self.assertEqual(len(recording.times), 20001)
            with patch.object(Recording, "frame", side_effect=AssertionError("full snapshot")):
                w = self.open(recording)
                self.assertEqual(w.origin.text(), "合成数据")
                w.clock = Mock()
                w.play()
                self.assertEqual(w.timer.interval(), 34)
                for stamp in (0, 12_345, 8_062_000, 19_999_999, 20_000_000):
                    w.clock.nsecsElapsed.return_value = stamp * 600
                    w.tick()
                    index = stamp // 1000
                    self.assertEqual(w.cursor.index, index)
                    self.assertIs(w.cursor.latest("A"), recording.samples["A"][index])
                    self.assertIs(w.cursor.latest("B"), recording.samples["B"][index])
                    self.assertEqual(w.diagram.cards["a"].tag, "合成")
                self.assertFalse(w.timer.isActive())
                w.seek(8062)
                self.assertEqual(w.cursor.latest("A").value, data.trace.values["v"][8062])
                self.assertEqual(w.cursor.latest("B").value, data.trace.values["i"][8062])
