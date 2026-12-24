import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("monitor_report", ROOT / "scripts/monitor-report.py")
MONITOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MONITOR)


def fixture(runtime="running", health="healthy"):
    return {
        "format": 1, "stack": {"status": "degraded", "unexpected_container_count": 0, "services": {
            name: {"runtime": runtime, "health": health, "raw": "private customer"}
            for name in MONITOR.SERVICES
        }}, "backup": {"status": "timestamp-only", "age_warning": False, "raw": "private customer"},
        "certificate": {"status": "expiration-only", "expiration_warning": False},
        "integration": {"status": "secret credential"},
    }


class MonitorTest(unittest.TestCase):
    def test_alert_dedupe_and_recovery(self):
        broken = fixture(health="unhealthy")
        alerts = MONITOR.report(broken)["events"]
        self.assertEqual(len(alerts), 4)
        self.assertTrue(all(e["event"] == "alert" for e in alerts))
        self.assertEqual(MONITOR.report(broken, broken)["events"], [])
        recovered = MONITOR.report(fixture(), broken)["events"]
        self.assertEqual({e["event"] for e in recovered}, {"recovery"})
        self.assertEqual(len(recovered), 4)

    def test_failed_observation_does_not_emit_false_recovery(self):
        broken = fixture(health="unhealthy")
        unobserved = fixture()
        unobserved["stack"]["status"] = "unverified"
        result = MONITOR.report(unobserved, broken)
        self.assertEqual({e["event"] for e in result["events"]}, {"unverified"})
        self.assertEqual(result["checks"]["brewcrm.health"], "unverified")

    def test_non_running_states_and_warnings(self):
        data = fixture("missing")
        data["backup"]["age_warning"] = True
        data["certificate"]["expiration_warning"] = True
        data["stack"]["unexpected_container_count"] = 1
        result = MONITOR.report(data)
        self.assertEqual(result["checks"]["brewforecast-worker.health"], "not-running")
        self.assertEqual(result["checks"]["stack.extra-containers"], "warning")
        self.assertEqual(result["checks"]["backup.age"], "warning")
        self.assertEqual(result["checks"]["proxy.certificate-expiration"], "warning")

    def test_malformed_and_private_values_are_never_copied(self):
        data = fixture()
        data["stack"]["services"]["brewcrm"] = {"runtime": "private password", "health": {"token": "01234567890"}}
        data["stack"]["services"]["hidden service"] = {"runtime": "running", "health": "unhealthy"}
        data["backup"]["age_warning"] = "a secret token"
        data["certificate"]["expiration_warning"] = 7
        data["stack"]["unexpected_container_count"] = True
        result = MONITOR.report(data)
        rendered = json.dumps(result)
        for marker in ("private", "secret", "01234567890", "hidden service", "certificate_authority"):
            self.assertNotIn(marker, rendered)
        self.assertEqual(result["checks"]["brewcrm.health"], "unverified")
        self.assertEqual(result["checks"]["backup.age"], "unverified")
        self.assertEqual(result["checks"]["proxy.certificate-expiration"], "unverified")
        self.assertEqual(result["checks"]["stack.extra-containers"], "unverified")
        self.assertEqual(result["integration"], "unverified")

    def test_worker_events_and_missing_evidence_are_not_recovery(self):
        old = fixture()
        old["worker"] = {"heartbeat": "clear", "pos_sync": "warning", "worker_backup": "warning"}
        now = fixture()
        now["worker"] = {"heartbeat": "warning", "pos_sync": "clear",
                         "worker_backup": {"private": "customer"}}
        result = MONITOR.report(now, old)
        self.assertEqual(result["events"], [
            {"check": "brewforecast-worker.heartbeat", "state": "warning", "event": "warning"},
            {"check": "brewforecast-worker.pos-sync", "state": "clear", "event": "recovery"},
            {"check": "brewforecast-worker.backup-job", "state": "unverified", "event": "unverified"},
        ])
        self.assertNotIn("customer", json.dumps(result))
        self.assertEqual(MONITOR.report(now, now)["events"], [])

    def test_cli_rejects_oversized_and_malformed_input_without_echo(self):
        with tempfile.TemporaryDirectory() as f:
            path = Path(f) / "input.json"
            for invalid in ('{"format":"private error text"}', "x" * (MONITOR.MAX_INPUT + 1)):
                path.write_text(invalid)
                result = subprocess.run([sys.executable, str(SPEC.origin), "--status-file", str(path)], capture_output=True)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
                self.assertNotIn(b"private", result.stderr)
            path.write_text(json.dumps(fixture()))
            result = subprocess.run([sys.executable, str(SPEC.origin), "--status-file", str(path)], capture_output=True, check=True)
            self.assertEqual(json.loads(result.stdout)["events"], [])
