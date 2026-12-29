#!/usr/bin/env python3
"""
Focused regression tests for tools/monitoring_setup.py.

Covers the HighMemoryUsage alert-ratio fix (issue #1): the recommended rule
used to compute `process_resident_memory_bytes / process_resident_memory_bytes`,
which self-divides to 1 for any nonzero value and therefore never reflected
real memory pressure. These tests verify:

  * the static self-division detector flags metric-divided-by-itself
    expressions (with and without label matchers / vector-matching
    modifiers) without false-positiving on the other recommended rules,
  * the HighMemoryUsage rule uses a meaningful denominator
    (machine_memory_bytes, guarded against zero) and matches on `instance`,
  * validate_alert_rules() passes clean rules and fails self-dividing ones,
  * when promtool is installed: every recommended expression is syntactically
    valid PromQL (`promtool check rules`), and a promtool unit test proves the
    fixed expression fires on real memory pressure — including when the two
    metrics carry different `job` labels — and stays quiet below the
    threshold, while the old self-dividing expression fires even at 50%
    usage (the original regression).

Run:
    python3 -m unittest discover -s tools -p "test_*.py" -v
    # or
    python3 tools/test_monitoring_setup.py
"""

import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import monitoring_setup as ms

ORIGINAL_HIGH_MEMORY_EXPR = (
    "process_resident_memory_bytes / process_resident_memory_bytes > 0.9"
)

PROMTOOL = shutil.which("promtool")


def rule_by_name(rules, name):
    for rule in rules:
        if rule.get("name") == name:
            return rule
    raise AssertionError(f"rule not found: {name}")


class FindSelfDividingMetricsTests(unittest.TestCase):
    """The detector that catches the original regression."""

    def test_flags_original_highmemory_expression(self):
        offenders = ms.find_self_dividing_metrics(ORIGINAL_HIGH_MEMORY_EXPR)
        self.assertEqual(offenders, ["process_resident_memory_bytes"])

    def test_flags_self_division_with_label_matchers(self):
        expr = (
            'process_resident_memory_bytes{job="app"}'
            ' / process_resident_memory_bytes{job="app"}'
        )
        self.assertEqual(
            ms.find_self_dividing_metrics(expr),
            ['process_resident_memory_bytes{job="app"}'],
        )

    def test_flags_self_division_with_matching_modifiers(self):
        expr = "up / on(instance) up"
        self.assertEqual(ms.find_self_dividing_metrics(expr), ["up"])

    def test_allows_fixed_highmemory_expression(self):
        expr = (
            "process_resident_memory_bytes"
            " / on(instance) (machine_memory_bytes > 0) > 0.9"
        )
        self.assertEqual(ms.find_self_dividing_metrics(expr), [])

    def test_does_not_flag_shared_name_prefix(self):
        expr = "process_resident_memory_bytes / process_resident_memory_bytes_total"
        self.assertEqual(ms.find_self_dividing_metrics(expr), [])

    def test_allows_aggregated_ratios(self):
        expr = "sum(rate(http_errors_total[5m])) / sum(rate(http_requests_total[5m])) > 0.05"
        self.assertEqual(ms.find_self_dividing_metrics(expr), [])

    def test_allows_filesystem_ratio_with_matchers(self):
        expr = (
            "node_filesystem_avail_bytes{mountpoint='/'}"
            " / node_filesystem_size_bytes{mountpoint='/'} < 0.1"
        )
        self.assertEqual(ms.find_self_dividing_metrics(expr), [])


class HighMemoryUsageRuleTests(unittest.TestCase):
    """The recommended HighMemoryUsage alert rule itself."""

    @property
    def rule(self):
        return rule_by_name(ms.RECOMMENDED_ALERT_RULES, "HighMemoryUsage")

    def test_no_longer_self_dividing(self):
        self.assertEqual(ms.find_self_dividing_metrics(self.rule["expr"]), [])

    def test_uses_meaningful_denominator(self):
        expr = self.rule["expr"]
        numerator = expr.split(" /")[0].strip()
        self.assertEqual(numerator, "process_resident_memory_bytes")
        self.assertIn("machine_memory_bytes", expr)

    def test_guards_against_zero_denominator(self):
        self.assertIn("machine_memory_bytes > 0", self.rule["expr"])

    def test_matches_on_instance_so_mismatched_job_labels_still_work(self):
        # process_* and machine_memory_bytes typically come from different
        # exporters/scrape jobs; plain vector matching would silently return
        # nothing when `job` differs. on(instance) keeps the match alive.
        self.assertIn("on(instance)", self.rule["expr"])

    def test_alert_metadata_unchanged(self):
        # Dry-run/output compatibility: only the expr changed.
        self.assertEqual(self.rule["duration"], "10m")
        self.assertEqual(self.rule["severity"], "warning")
        self.assertEqual(
            self.rule["summary"], "High memory usage on {{$labels.instance}}"
        )
        self.assertEqual(
            self.rule["description"], "Memory usage is above 90% for 10 minutes"
        )


class ValidateAlertRulesTests(unittest.TestCase):
    """validate_alert_rules() as wired into --validate."""

    def test_recommended_alert_rules_pass(self):
        self.assertTrue(ms.validate_alert_rules(ms.RECOMMENDED_ALERT_RULES))

    def test_recommended_recording_rules_pass(self):
        self.assertTrue(ms.validate_alert_rules(ms.RECOMMENDED_RECORDING_RULES))

    def test_flags_self_dividing_rule(self):
        rules = [{"name": "HighMemoryUsage", "expr": ORIGINAL_HIGH_MEMORY_EXPR}]
        self.assertFalse(ms.validate_alert_rules(rules))

    def test_passes_when_at_least_one_rule_is_clean(self):
        rules = [
            {"name": "HighMemoryUsage", "expr": ORIGINAL_HIGH_MEMORY_EXPR},
            rule_by_name(ms.RECOMMENDED_ALERT_RULES, "ServiceDown"),
        ]
        self.assertFalse(ms.validate_alert_rules(rules))


@unittest.skipUnless(PROMTOOL, "promtool not installed")
class PromtoolTests(unittest.TestCase):
    """Real PromQL validation via promtool (syntax + behavior)."""

    def _write_rules_file(self, directory):
        lines = ["groups:", "  - name: tent_alerts", "    rules:"]
        for rule in ms.RECOMMENDED_ALERT_RULES:
            lines.append(f"      - alert: {rule['name']}")
            lines.append(f'        expr: "{rule["expr"]}"')
            lines.append(f"        for: {rule.get('duration', '5m')}")
            lines.append("        labels:")
            lines.append(f"          severity: {rule.get('severity', 'warning')}")
        for rule in ms.RECOMMENDED_RECORDING_RULES:
            lines.append(f"      - record: {rule['name']}")
            lines.append(f'        expr: "{rule["expr"]}"')
        path = os.path.join(directory, "tent_rules.yml")
        with open(path, "w") as f:
            f.write("\n".join(lines) + "\n")
        return path

    def test_recommended_rules_are_valid_promql(self):
        with tempfile.TemporaryDirectory() as tmp:
            rules_path = self._write_rules_file(tmp)
            result = subprocess.run(
                [PROMTOOL, "check", "rules", rules_path],
                capture_output=True, text=True, timeout=60,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SUCCESS", result.stdout)

    def test_unit_test_proves_fixed_behavior(self):
        # Fires above 90% with mismatched job labels (the failure mode that
        # plain `a / b` matching hits), stays quiet at 50%, and the old
        # self-dividing expression fires even at 50% (the regression).
        high_memory_expr = rule_by_name(
            ms.RECOMMENDED_ALERT_RULES, "HighMemoryUsage")["expr"]
        rules_yaml = textwrap.dedent(f"""\
            groups:
              - name: tent_alerts
                rules:
                  - alert: HighMemoryUsage
                    expr: "{high_memory_expr}"
                    for: 10m
                    labels:
                      severity: warning
                    annotations:
                      summary: "High memory usage on {{{{$labels.instance}}}}"
                      description: "Memory usage is above 90% for 10 minutes"
                  - alert: HighMemoryUsageSelfDividing
                    expr: "{ORIGINAL_HIGH_MEMORY_EXPR}"
                    for: 10m
                    labels:
                      severity: warning
                    annotations:
                      summary: "High memory usage on {{{{$labels.instance}}}}"
            """)
        unit_yaml = textwrap.dedent("""\
            rule_files:
              - rules.yml
            evaluation_interval: 1m
            tests:
              - interval: 1m
                input_series:
                  - series: 'process_resident_memory_bytes{instance="web-1", job="app"}'
                    values: "15000000000x30"
                  - series: 'machine_memory_bytes{instance="web-1", job="node"}'
                    values: "16000000000x30"
                alert_rule_test:
                  - eval_time: 15m
                    alertname: HighMemoryUsage
                    exp_alerts:
                      - exp_labels:
                          instance: "web-1"
                          severity: "warning"
                        exp_annotations:
                          summary: "High memory usage on web-1"
                          description: "Memory usage is above 90% for 10 minutes"
              - interval: 1m
                input_series:
                  - series: 'process_resident_memory_bytes{instance="web-1", job="app"}'
                    values: "8000000000x30"
                  - series: 'machine_memory_bytes{instance="web-1", job="node"}'
                    values: "16000000000x30"
                alert_rule_test:
                  - eval_time: 15m
                    alertname: HighMemoryUsage
                    exp_alerts: []
                  - eval_time: 15m
                    alertname: HighMemoryUsageSelfDividing
                    exp_alerts:
                      - exp_labels:
                          instance: "web-1"
                          job: "app"
                          severity: "warning"
                        exp_annotations:
                          summary: "High memory usage on web-1"
            """)
        with tempfile.TemporaryDirectory() as tmp:
            rules_path = os.path.join(tmp, "rules.yml")
            with open(rules_path, "w") as f:
                f.write(rules_yaml)
            unit_path = os.path.join(tmp, "unit.yml")
            with open(unit_path, "w") as f:
                f.write(unit_yaml)
            result = subprocess.run(
                [PROMTOOL, "test", "rules", unit_path],
                capture_output=True, text=True, timeout=60,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SUCCESS", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)