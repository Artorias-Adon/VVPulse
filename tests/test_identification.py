import json
import math
import os
import random
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import CancelledError
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "simulation"
with patch.object(sys, "path", [str(PLUGIN), *sys.path]):
    from vvpulse_simulation.identification import fit
    from vvpulse_simulation.model import Reading

INITIAL = 0.65
TAU = 0.016


def pulse(noise=0.0):
    """Independent analytic response to a 60 ms pulse, sampled irregularly."""
    rng = random.Random(57)
    rows = []
    for i in range(101):
        ms = i + (0.25 if i % 2 else 0)
        charging = 3 + (INITIAL - 3) * math.exp(-min(ms, 60) / 1000 / TAU)
        voltage = charging * math.exp(-max(ms - 60, 0) / 1000 / TAU)
        rows.append(Reading(round(ms * 1e6), 3.0 if i < 60 else 0.0,
                            voltage + noise * rng.gauss(0, 1)))
    return rows


class IdentificationTests(unittest.TestCase):
    def test_analytic_pulse(self):
        result = fit(pulse(), INITIAL)
        self.assertAlmostEqual(result.tau_s, TAU, places=10)
        self.assertEqual(result.initial_v, INITIAL)
        self.assertEqual((result.train_count, result.validation_count), (70, 31))
        self.assertLess(result.train_rmse_v, 1e-9)
        self.assertLess(result.validation_rmse_v, 1e-9)

    def test_seeded_noise(self):
        result = fit(pulse(0.01), INITIAL)
        self.assertAlmostEqual(result.tau_s, TAU, delta=0.0002)
        self.assertLess(result.train_rmse_v, 0.02)
        self.assertLess(result.validation_rmse_v, 0.02)

    def test_holdout_is_not_used_for_training_or_state_reset(self):
        rows = pulse()
        first = fit(rows, INITIAL)
        # Offset the first validation output only. No subsequent prediction should change.
        rows[70] = replace(rows[70], measured_v=rows[70].measured_v + 2)
        changed = fit(rows, INITIAL)
        self.assertEqual(first.tau_s, changed.tau_s)
        self.assertEqual(first.train_rmse_v, changed.train_rmse_v)
        self.assertAlmostEqual(changed.validation_rmse_v, 2 / math.sqrt(31), places=8)
        # Even a radically different holdout duration must not change search bounds.
        rows[-1] = replace(rows[-1], input_v=-14, time_ns=10**15)
        self.assertEqual(first.tau_s, fit(rows, INITIAL).tau_s)

    def test_excited_step_from_non_equilibrium_is_valid(self):
        rows = [Reading(i * 1_000_000, 1, 1 - math.exp(-i / 16)) for i in range(40)]
        self.assertAlmostEqual(fit(rows, 0).tau_s, TAU, places=10)

    def test_unidentifiable_inputs(self):
        rows = pulse()
        for bad in (
            rows[:9],
            [replace(row, input_v=INITIAL) for row in rows[:70]] + rows[70:],
            [replace(row, measured_v=2) for row in rows],
            [replace(rows[0], measured_v=None)] + rows[1:],
            rows[:-1] + [replace(rows[-1], measured_v=math.nan)],
            [replace(rows[0], input_v=math.inf)] + rows[1:],
            [rows[1], *rows[1:]],
        ):
            with self.assertRaises(ValueError):
                fit(bad, INITIAL)
        with self.assertRaises(ValueError):
            fit(rows, math.inf)
        for tau in (1e-7, 20.0):
            with self.subTest(tau=tau):
                step = [Reading(i * 1_000_000, 1, 1 - math.exp(-0.001 * i / tau))
                        for i in range(100)]
                with self.assertRaisesRegex(ValueError, "边界"):
                    fit(step, 0)

    def test_cancellation(self):
        cancel = Event()
        cancel.set()
        with self.assertRaises(CancelledError):
            fit(pulse(), INITIAL, cancel=cancel)

    def test_cli_json_is_headless_and_read_only(self):
        def run(path):
            return subprocess.run(
                [sys.executable, "-B", "-S", "-m", "vvpulse_simulation", "fit",
                 str(path), "--initial-v", str(INITIAL), "--json"],
                cwd=ROOT, env={**os.environ, "PYTHONPATH": str(PLUGIN)},
                capture_output=True, timeout=15,
            )

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pulse.csv"
            body = "time_s,input_v,measured_v\n" + "".join(
                f"{row.time_ns / 1e9},{row.input_v},{row.measured_v}\n" for row in pulse()
            )
            path.write_text(body, encoding="utf-8")
            success = run(path)
            self.assertEqual(success.returncode, 0, success.stderr)
            payload = json.loads(success.stdout)
            self.assertTrue(payload["ok"])
            self.assertAlmostEqual(payload["tau_s"], TAU, places=10)
            self.assertEqual(path.read_text(encoding="utf-8"), body)
            path.write_text("time_s,input_v\n0,2\n1,=1+2\n", encoding="utf-8")
            failure = run(path)
            self.assertEqual(failure.returncode, 1)
            self.assertFalse(json.loads(failure.stdout)["ok"])
            self.assertEqual(list(Path(tmp).iterdir()), [path])

    def test_ui_requires_explicit_apply_and_invalidates_stale_estimate(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from vvpulse_simulation.preview import Preview

        app = QApplication.instance() or QApplication([])
        dialog = Preview(None, Path("pulse.csv"), pulse())
        self.addCleanup(dialog.deleteLater)
        dialog.initial.setText(str(INITIAL))
        dialog.calculate()
        dialog.fit_button.click()
        dialog.worker.result(timeout=10)
        dialog.check_fit()
        self.assertEqual(dialog.tau.text(), "0.01")
        self.assertEqual(dialog.trace.tau_s, 0.01)
        self.assertIn("验证 31", dialog.report.text())
        dialog.apply_button.click()
        self.assertAlmostEqual(dialog.trace.tau_s, TAU, places=10)
        dialog.initial.setText("1")
        self.assertFalse(dialog.apply_button.isEnabled())
        self.assertIsNone(dialog.estimate)
        dialog.fit_button.click()
        dialog.fit_button.click()
        self.assertIsNone(dialog.worker)
        self.assertFalse(dialog.timer.isActive())
        app.processEvents()
