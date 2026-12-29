import contextlib
import importlib.util
import io
from pathlib import Path
import re
import unittest

spec = importlib.util.spec_from_file_location("monitoring_setup", Path(__file__).with_name("monitoring_setup.py"))
monitoring = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitoring)

class MemoryAlertTests(unittest.TestCase):
    def test_no_simple_self_division(self):
        pattern = re.compile(r"\b([a-zA-Z_:][a-zA-Z0-9_:]*)\s*/\s*\1\b")
        self.assertIsNotNone(pattern.search("process_resident_memory_bytes / process_resident_memory_bytes > 0.9"))
        for rule in monitoring.RECOMMENDED_ALERT_RULES:
            self.assertIsNone(pattern.search(rule["expr"]), rule["name"])

    def test_memory_rule_and_dry_run(self):
        rule = next(r for r in monitoring.RECOMMENDED_ALERT_RULES if r["name"] == "HighMemoryUsage")
        self.assertEqual(rule["expr"], "process_resident_memory_bytes / (machine_memory_bytes > 0) > 0.9")
        self.assertEqual(rule["duration"], "10m")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertTrue(monitoring.upload_prometheus_rules([rule], "http://localhost:9090", dry_run=True))
        self.assertIn(rule["expr"], output.getvalue())

if __name__ == "__main__":
    unittest.main()
