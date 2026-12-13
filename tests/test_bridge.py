"""Synthetic fixtures only. Tests never open a real Agent or use user data."""

from concurrent.futures import CancelledError
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
PLUGINS = Path(__file__).resolve().parents[1] / "plugins"
with patch.object(sys, "path", [str(PLUGINS / p) for p in ("bridge", "recordings")] + sys.path):
    from vvpulse_bridge import capture, client, preview
    from vvpulse_recordings.recording import read_recording
from vvpulse.core import Project


class Fake:
    def __init__(self, name="test-fixture"):
        self.instance = name
        self.calls = []
        self.desc = dict(instance=name, mode="read", read_only=True, api_version=1,
                         methods=[dict(name=k, mutates=False) for k in client.METHODS])
        self.project = dict(name="private-project", devices=["first", "second"], channels=["hidden"],
                            points=2, read_only=True)
        self.status = dict(project=self.project["name"], running=True, online=1, read_only=True)
        self.points = [
            dict(device="first", name="amplitude", pid="first.amplitude", kind="scalar",
                 address=987654, description="hidden", unit="V"),
            dict(device="second", name="enabled", pid="second.enabled", kind="scalar", unit="hidden"),
        ]
        self.samples = {
            "first.amplitude": dict(pid="first.amplitude", value=3.5, quality="stale", timestamp=1000.5),
            "second.enabled": dict(pid="second.enabled", value=True, quality="good", timestamp=1000.25),
        }

    def read(self, method, pid=None):
        self.calls.append((method, pid))
        if method == "point.read":
            return self.samples[pid]
        return {"api.describe": self.desc, "engine.status": self.status,
                "project.info": self.project, "point.list": self.points,
                "point.snapshot": self.samples}[method]

    def frame(self, expected=None):
        with patch.object(capture, "LocalReader", return_value=self):
            return capture.fetch(self.instance, Event(), expected)


class BridgeTests(unittest.TestCase):
    def test_local_only_validation_and_deadlines(self):
        for invalid in ("", "a" * 49, "a/b", "a.b", "a b", "http://example", None):
            with self.assertRaises(ValueError):
                client.validate_instance(invalid)
        cancel = Event()
        reader = client.LocalReader("test-fixture", cancel)
        with patch.object(client, "QLocalSocket") as socket:
            for forbidden in ("engine.start", "engine.stop", "point.write", "point.waveform", "history.query"):
                with self.assertRaises(ValueError):
                    reader.read(forbidden)
            reader.deadline = 0
            with self.assertRaises(TimeoutError):
                reader.read("api.describe")
            cancel.set()
            with self.assertRaises(CancelledError):
                reader.read("api.describe")
            socket.assert_not_called()

    def test_invalid_envelopes(self):
        obj = dict(version=1, ok=True, result={}, id="abc")
        for change in ({"version": True}, {"version": 2}, {"ok": 1}, {"id": "x"},
                       {"result": float("nan")}, {"error": {}}, {"ok": False}):
            with self.assertRaises(ValueError):
                client._reply(json.dumps(obj | change).encode() + b"\n", "abc")
        for raw in (b"abc", b"{}\n{}\n", b'{"id":"abc","id":"abc"}\n',
                    b"x" * (client.RESPONSE_LIMIT + 1) + b"\n"):
            with self.assertRaises(ValueError):
                client._reply(raw, "abc")

    def test_permission_gate(self):
        for change in ({"mode": "control"}, {"read_only": 1}, {"instance": "other"},
                       {"methods": []}, {"api_version": 2}):
            fake = Fake()
            fake.desc.update(change)
            with self.assertRaises(ValueError):
                fake.frame()
            self.assertEqual(fake.calls, [("api.describe", None)])
        fake = Fake()
        fake.desc["methods"].append({"name": "unexpected", "mutates": True})
        with self.assertRaises(ValueError):
            fake.frame()

    def test_mixed_project_scalar_only(self):
        fake = Fake()
        fake.points[0]["kind"] = "array"
        frame = fake.frame()
        self.assertEqual([pid for method, pid in fake.calls if method == "point.read"], ["second.enabled"])
        self.assertNotIn(("point.snapshot", None), fake.calls)
        self.assertIs(frame.samples[0].value, True)

    def test_reject_changes_during_and_between_reads(self):
        for kind in ("metadata", "permissions"):
            fake = Fake()
            original = fake.read

            def change(method, pid=None):
                if method == "point.snapshot":
                    if kind == "metadata":
                        fake.points[0]["address"] += 1
                    else:
                        fake.desc["mode"] = "control"
                return original(method, pid)

            with patch.object(fake, "read", change), self.assertRaises(ValueError):
                fake.frame()
        fake = Fake()
        first = fake.frame()
        fake.points[1]["unit"] = "V"
        with self.assertRaises(ValueError):
            fake.frame(first.revision)

    def test_missing_malformed_and_bounds(self):
        fake = Fake()
        fake.samples["first.amplitude"]["value"] = None
        self.assertIsNone(fake.frame().runtime().latest("S1"))
        for change in ({"timestamp": -1}, {"timestamp": True}, {"value": [2, 3]},
                       {"value": "1.0"}, {"value": float("inf")}, {"quality": "other"}):
            fake = Fake()
            fake.samples["first.amplitude"].update(change)
            with self.assertRaises(ValueError):
                fake.frame()
        fake = Fake()
        fake.project["points"] = 2049
        with self.assertRaises(ValueError):
            fake.frame()
        self.assertNotIn(("point.list", None), fake.calls)

    def test_recordings_round_trip_and_privacy(self):
        fake = Fake()
        session = capture.Session()
        first = fake.frame()
        self.assertEqual(first.runtime().mode, "offline")
        self.assertEqual(len(first.project.nodes), 2)
        self.assertEqual(first.runtime().latest("S1").quality, "stale")
        session.append(first)
        session.append(fake.frame())
        self.assertEqual(len(session.history), 2)
        fake.samples["first.amplitude"].update(value=4, timestamp=1001)
        session.append(fake.frame())
        fake.samples["second.enabled"]["value"] = False
        with self.assertRaises(ValueError):
            session.append(fake.frame())
        self.assertEqual(len(session.history), 3)
        with TemporaryDirectory() as directory:
            folder = Path(directory) / "capture"
            session.export(folder)
            with self.assertRaises(FileExistsError):
                session.export(folder)
            raw = "".join(p.read_text("utf-8") for p in folder.iterdir())
            for secret in ("address", "987654", "private-project", "first", "amplitude", "hidden",
                           fake.instance, "1000250000000"):
                self.assertNotIn(secret, raw)
            project = Project.load(folder / "snapshot.vvp.json")
            recording = read_recording(project, folder / "recording.csv")
            self.assertEqual(recording.times, (0, 250_000_000, 750_000_000))
            self.assertIs(recording.frame(0)["S2"].value, True)
            self.assertEqual(recording.frame(2)["S1"].value, 4)


class PreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def wait_for_read(self, dialog):
        until = time.monotonic() + 2
        while dialog.future and time.monotonic() < until:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertIsNone(dialog.future)

    def dispose(self, dialog):
        from PySide6.QtCore import QEvent
        from shiboken6 import isValid
        dialog.reject()
        dialog.deleteLater()
        self.app.sendPostedEvents(dialog, QEvent.DeferredDelete)
        self.assertFalse(isValid(dialog))

    def test_no_automatic_read_consent_and_disconnect(self):
        with patch.object(preview, "fetch", side_effect=[Fake().frame(), ConnectionError("private")]) as fetch:
            dialog = preview.Preview(None)
            self.addCleanup(self.dispose, dialog)
            dialog.instance.setText("test-fixture")
            dialog.once.click()
            fetch.assert_not_called()
            dialog.consent.setChecked(True)
            dialog.burst.click()
            self.wait_for_read(dialog)
            self.assertTrue(dialog.next.isActive())
            dialog.stop.click()
            self.assertFalse(dialog.next.isActive())
            self.assertEqual(dialog.model.rowCount(), 2)
            self.assertTrue(dialog.open_frame.isEnabled())
            dialog.burst.click()
            self.wait_for_read(dialog)
            self.assertFalse(dialog.next.isActive())
            self.assertNotIn("private", dialog.status.text())
            self.assertEqual(dialog.model.rowCount(), 2)
            self.assertEqual(fetch.call_count, 2)

    def test_cancel_inflight_discards_response(self):
        def blocked(instance, event, expected):
            event.wait(2)
            return Fake().frame()

        with patch.object(preview, "fetch", side_effect=blocked):
            dialog = preview.Preview(None)
            self.addCleanup(self.dispose, dialog)
            dialog.instance.setText("test-fixture")
            dialog.consent.setChecked(True)
            dialog.burst.click()
            dialog.stop.click()
            self.wait_for_read(dialog)
            self.assertIsNone(dialog.session.frame)
            self.assertFalse(dialog.next.isActive())
