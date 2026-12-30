import io
import unittest
from contextlib import redirect_stdout
from tools.monitoring_setup import RECOMMENDED_ALERT_RULES, upload_prometheus_rules


class MemoryAlertTest(unittest.TestCase):
    def test_memory_ratio(self):
        rule, = [r for r in RECOMMENDED_ALERT_RULES if r["name"] == "HighMemoryUsage"]
        self.assertEqual(rule["expr"].split(), (
            "process_resident_memory_bytes / on(instance) group_left() "
            "(max by (instance) (machine_memory_bytes) > 0) > 0.9"
        ).split())
        self.assertEqual(rule["duration"], "10m")

    def test_dry_run(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertTrue(upload_prometheus_rules(
                RECOMMENDED_ALERT_RULES, "http://localhost:9090", dry_run=True))
        rendered = output.getvalue()
        self.assertIn("Would upload", rendered)
        self.assertIn("alert: HighMemoryUsage", rendered)
        self.assertNotIn("process_resident_memory_bytes / process_resident_memory_bytes", rendered)
