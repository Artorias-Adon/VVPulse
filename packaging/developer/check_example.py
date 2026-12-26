"""Smoke-test the trusted kit example in a real, offscreen Studio window."""

import os
import sys
import unittest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication

from vvpulse import sdk
from vvpulse.core import Runtime, Sample
from vvpulse.studio import MainWindow


class Example(unittest.TestCase):
    def test_example(self):
        app = QApplication.instance() or QApplication([])
        plugins = [p for p in sdk.discover() if p.id == "lab-meter"]
        self.assertEqual(len(plugins), 1)
        self.assertNotIn("vvp_ext_lab_meter", sys.modules)
        plugin, = plugins
        host = MainWindow(providers=plugins)
        self.addCleanup(host.close)
        self.assertTrue(host.set_runtime(plugin.open(host)))
        host.panels.open(plugin)
        app.processEvents()
        session = host.panels.sessions["lab-meter", "meter"]
        label = session.dock.widget()
        self.assertIn("12.5 V", label.text())
        host.apply_samples([Sample("voltage", 13.0, 2000)])
        self.assertIn("13.0 V", label.text())
        host.apply_samples([Sample("voltage", 0, 3000, "unknown")])
        self.assertIn("0.0 V", label.text())
        self.assertIn("unknown", label.text())
        host.apply_samples([Sample("voltage", False, 4000, "test")])
        self.assertIn("False V", label.text())
        self.assertTrue(host.set_runtime(Runtime(host.runtime.project, mode="replay")))
        self.assertIn("未采样", label.text())
        session.close()
        self.assertFalse(session.active)
        self.assertFalse(host.panels.sessions)
        host.panels.open(plugin)
        reopened = host.panels.sessions["lab-meter", "meter"]
        host.access.tighten("view")
        host.panels.prune()
        app.processEvents()
        self.assertFalse(reopened.active)
        self.assertFalse(host.panels.sessions)


if __name__ == "__main__":
    unittest.main(verbosity=2)
