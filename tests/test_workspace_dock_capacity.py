"""Synthetic regression cases for dock allocation. No plugin installation needed."""

import os
from itertools import combinations
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QRect, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea, QSizePolicy, QTabBar

from vvpulse.core import Project, Runtime
from vvpulse.studio import MainWindow
from vvpulse.workspace import Pane
from vvpulse.workspace_layouts import _free_frame, _tile_floating


class DockCapacityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = QSettings(str(Path(tmp.name) / "empty.ini"), QSettings.IniFormat)
        w = self.w = MainWindow(Runtime(Project("synthetic", (), (), ())), [], settings=settings)
        self.addCleanup(self.app.sendPostedEvents, None, QEvent.DeferredDelete)
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.close)
        w.setAnimated(False)
        w.resize(920, 710)
        w.show()
        self.panels = []
        self.settle()

    def settle(self):
        for _ in range(10):
            self.app.processEvents()
        self.assertFalse(self.w.layouts._fit.isActive())

    def add(self, height=120):
        name = "synthetic-panel-" + str(len(self.panels))
        d = Pane(name, name, "plugins", self.w)
        button = QPushButton(name, d)
        button.setMinimumSize(180, height)
        button.setCheckable(True)
        d.setWidget(button)
        self.panels.append(d)
        self.w.layouts.attach(d, Qt.RightDockWidgetArea)
        d.raise_()
        self.settle()
        self.check_slots(d)
        return d

    def check_slots(self, expected=None):
        w = self.w
        self.settle()
        docks = [d for d in (*w.layouts.docks, *self.panels) if not d.isFloating()]
        visible = [d for d in docks if w.rect().intersects(d.geometry())]
        if expected:
            self.assertIn(expected, visible)
        for d in docks:
            if d not in visible:
                self.assertTrue(set(w.tabifiedDockWidgets(d)).intersection(visible))
        for a, b in combinations(visible, 2):
            self.assertFalse(a.geometry().intersects(b.geometry()))
        for d in visible:
            self.assertLess(d.geometry().bottom(), w.statusBar().y())
            if d in self.panels:
                b = d.widget()
                self.assertIs(w.childAt(b.mapTo(w, b.rect().center())), b)
                before = b.isChecked()
                QTest.mouseClick(b, Qt.LeftButton)
                self.assertNotEqual(b.isChecked(), before)

    def test_capacity_and_keyboard(self):
        first = self.add(55)
        self.add(75)
        self.add(55)
        self.assertFalse(self.w.tabifiedDockWidgets(first))
        self.add(180)
        self.add(180)
        bar, = [b for b in self.w.findChildren(QTabBar, options=Qt.FindDirectChildrenOnly)
                if b.isVisible() and self.w.rect().intersects(b.geometry())]
        self.assertEqual(bar.elideMode(), Qt.ElideNone)
        self.assertTrue(bar.focusPolicy() & Qt.TabFocus)
        last = bar.currentIndex()
        QTest.keyClick(bar, Qt.Key_Left)
        self.assertEqual(bar.currentIndex(), last - 1)
        for d in self.panels:
            d.raise_()
            self.check_slots(d)

    def test_resize_focus_reset_and_floating(self):
        self.w.resize(1230, 900)
        a = self.add()
        self.add()
        self.add()
        self.assertFalse(self.w.tabifiedDockWidgets(a))
        a.setFloating(True)
        self.w.resize(650, 420)
        self.check_slots()
        self.assertTrue(a.isFloating())
        a.setFloating(False)
        self.check_slots()
        self.w.layouts.set_focus(True)
        self.settle()
        self.w.layouts.set_focus(False)
        self.check_slots()
        self.w.layouts.reset()
        self.check_slots()
        self.assertTrue(all(not d.isFloating() for d in self.panels))

    def test_manual_split_and_dynamic_height(self):
        self.w.resize(1230, 770)
        a, b = self.add(70), self.add(70)
        self.w.splitDockWidget(a, b, Qt.Horizontal)
        self.check_slots()
        self.assertEqual(a.y(), b.y())
        self.assertFalse(self.w.tabifiedDockWidgets(a))
        self.w.layouts.reset()
        self.w.resize(650, 420)
        self.check_slots()
        a.raise_()
        self.settle()
        a.widget().setMinimumHeight(320)
        self.settle()
        self.assertFalse(a.isFloating())
        self.assertTrue(a.isVisible())
        self.assertFalse(b.isFloating())
        scroll = a.findChild(QScrollArea, "dockOverflow")
        self.assertIsNotNone(scroll)
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        self.assertGreaterEqual(a.widget().height(), 320)
        self.check_slots(a)
        self.w.resize(920, 710)
        self.settle()
        self.assertEqual(scroll.verticalScrollBar().maximum(), 0)
        self.check_slots(a)

    def test_overflow_preserves_content_and_selection(self):
        self.w.resize(650, 420)
        a = self.add(70)
        body = a.widget()
        body.setChecked(True)
        body.setMinimumHeight(345)
        self.settle()
        self.w.layouts.save("compact")
        for size in [(920, 710), (860, 710), (650, 420)]:
            self.w.resize(*size)
            self.settle()
            self.assertIs(a.widget(), body)
            self.assertTrue(body.isChecked())
            self.assertFalse(self.w.layouts.floating())
            self.assertEqual(len(a.findChildren(QScrollArea, "dockOverflow")), 1)
        self.assertTrue(self.w.layouts.restore("compact"))
        self.settle()
        self.assertIs(a.widget(), body)
        self.assertTrue(body.isChecked())
        self.assertFalse(a.isFloating())

    def test_free_frame_respects_negative_screen_and_two_neighbors(self):
        screen = QRect(-960, 0, 960, 516)
        taken = [QRect(-960, 0, 320, 327), QRect(-640, 0, 320, 327)]
        available = _free_frame(taken[0], screen, taken, screen)
        self.assertTrue(screen.contains(available))
        self.assertFalse(any(r.intersects(available) for r in taken))

    def test_explicit_floats_can_share_a_small_screen(self):
        for _ in range(5):
            d = self.add(85)
            d.widget().setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            d.setFloating(True)
        self.settle()
        for d in self.panels:
            d.resize(620, 400)
        _tile_floating(self.panels, QRect(0, 0, 1920, 1032))
        for d in self.panels:
            self.assertEqual((d.width(), d.height()), (620, 400))
        area = QRect(0, 0, 960, 516)
        _tile_floating(self.panels, area)
        for d in self.panels:
            self.assertTrue(d.isFloating())
            self.assertTrue(area.contains(d.frameGeometry()))
        for a, b in combinations(self.panels, 2):
            self.assertFalse(a.frameGeometry().intersects(b.frameGeometry()))
