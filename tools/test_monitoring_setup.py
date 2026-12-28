"""Offline checks for the actual --alerts --dry-run rules."""

import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import monitoring_setup as setup


class HighMemoryUsageTest(unittest.TestCase):
    def preview(self):
        out = io.StringIO()
        with patch.object(sys, "argv", ["monitoring_setup.py", "--alerts", "--dry-run"]), \
                patch.object(setup, "http_request") as http, \
                patch("builtins.open") as files, redirect_stdout(out):
            self.assertEqual(setup.main(), 0)
        http.assert_not_called()
        files.assert_not_called()
        header, rules = out.getvalue().split("\n", 1)
        self.assertIn(f"Would upload {len(setup.RECOMMENDED_ALERT_RULES)} rules", header)
        return rules

    def test_process_rss_is_compared_to_machine_capacity(self):
        rule, = (r for r in setup.RECOMMENDED_ALERT_RULES if r["name"] == "HighMemoryUsage")
        numerator, denominator = rule["expr"].split("/", 1)
        self.assertEqual(numerator.strip(), "process_resident_memory_bytes")
        self.assertNotIn("process_resident_memory_bytes", denominator)
        self.assertIn("machine_memory_bytes", denominator)
        self.assertTrue(denominator.endswith("> 0.9"))
        self.assertEqual(rule["duration"], "10m")
        self.assertEqual(rule["severity"], "warning")

    def test_preview_contains_the_configured_alert_once(self):
        rules = self.preview()
        self.assertEqual(rules.count("alert: HighMemoryUsage\n"), 1)
        self.assertEqual(rules.count("- alert: "), len(setup.RECOMMENDED_ALERT_RULES))
        self.assertNotIn("process_resident_memory_bytes / process_resident_memory_bytes", rules)

    @unittest.skipUnless(shutil.which("promtool"), "install promtool for Prometheus replay")
    def test_preview_in_prometheus(self):
        # Run the exported YAML, not a second copy of the expression in a fixture.
        fixture = Path(__file__).with_name("high_memory_usage.test.yml")
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "alerts.yml").write_text(self.preview(), encoding="utf-8")
            shutil.copyfile(fixture, Path(tmp, fixture.name))
            for command in (["check", "rules", "alerts.yml"], ["test", "rules", fixture.name]):
                result = subprocess.run(
                    ["promtool", *command], cwd=tmp, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
