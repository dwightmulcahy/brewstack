import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "status.py"
SERVICES = ("brewcrm", "brewforecast", "brewforecast-worker", "brew-proxy")
IMAGE = "sha256:" + "b" * 64
PRIVATE = "PRIVATE-MARKER-that-must-not-be-reported"


class StatusCommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.stdout = self.tmp / "docker.stdout"
        self.audit = self.tmp / "audit.jsonl"
        self.env = {**os.environ, "PATH": str(self.tmp) + os.pathsep + os.environ["PATH"],
                    "STATUS_AUDIT": str(self.audit), "STATUS_MOCK_OUTPUT": str(self.stdout)}
        self.build_commands()

    def build_commands(self):
        fixture = '''import json, os, pathlib, sys
args = sys.argv[1:]
with open(os.environ["STATUS_AUDIT"], "a") as f:
    f.write(json.dumps(args) + "\\n")
print("SENSITIVE_STDERR_PRIVATE-MARKER-that-must-not-be-reported", file=sys.stderr)
if args[-4:] == ["ps", "--all", "--format", "json"]:
    sys.stdout.write(pathlib.Path(os.environ["STATUS_MOCK_OUTPUT"]).read_text())
    sys.exit(int(os.environ.get("STATUS_MOCK_RESULT", "0")))
if args[:4] == ["inspect", "--type", "container", "--format"]:
    images = json.loads(os.environ.get("STATUS_IMAGES", "{}"))
    print(images.get(args[-1], "PRIVATE-MARKER-that-must-not-be-reported"))
    sys.exit(0)
sys.exit(99)
'''
        self.command_file("docker", fixture)
        self.command_file("openssl", '''import sys
print("PRIVATE-MARKER-that-must-not-be-reported", file=sys.stderr)
if len(sys.argv) != 6 or sys.argv[1:3] != ["x509", "-in"] or sys.argv[4:] != ["-noout", "-enddate"]:
    sys.exit(99)
print("notAfter=Dec 31 00:00:00 2099 GMT")
''')

    def command_file(self, name, script):
        script_path = self.tmp / (name + ".py")
        script_path.write_text(script)
        binary = self.tmp / name
        binary.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + " " +
                          shlex.quote(str(script_path)) + ' "$@"\n')
        binary.chmod(0o755)

    def rows(self):
        return [{"ID": str(i) * 64, "Project": "brewstack", "Service": name, "State": "running",
                 "Health": "healthy", "Image": PRIVATE, "Command": PRIVATE, "Labels": PRIVATE}
                for i, name in enumerate(SERVICES, 1)]

    def set_images(self):
        self.env["STATUS_IMAGES"] = json.dumps({str(i) * 64: f"brewstack {name} {IMAGE}"
                                               for i, name in enumerate(SERVICES, 1)})

    def run_status(self, raw, *args):
        self.stdout.write_text(json.dumps(raw) if not isinstance(raw, str) else raw)
        result = subprocess.run([sys.executable, str(SCRIPT), *args], env=self.env,
                                text=True, capture_output=True, timeout=15)
        self.assertNotIn(PRIVATE, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        return result.returncode, json.loads(result.stdout)

    def test_healthy_scope_and_narrow_read_only_command_sequence(self):
        self.set_images()
        code, out = self.run_status(self.rows(), "--compose-file", str(self.tmp / PRIVATE),
                                    "--env-file", str(self.tmp / "stack.env"))
        self.assertEqual(code, 0)
        self.assertEqual(out["stack"]["status"], "healthy")
        self.assertEqual(out["stack"]["services"]["brewcrm"]["image"]["local_image_id"], IMAGE)
        self.assertEqual(out["backup"]["status"], "unverified")
        self.assertEqual(out["integration"]["status"], "unverified")
        commands = [json.loads(s) for s in self.audit.read_text().splitlines()]
        self.assertEqual(len(commands), 5)
        self.assertEqual(commands[0], ["compose", "--project-name", "brewstack", "--file",
                                       str(self.tmp / PRIVATE), "--env-file", str(self.tmp / "stack.env"),
                                       "ps", "--all", "--format", "json"])
        for command in commands[1:]:
            self.assertEqual(command[:4], ["inspect", "--type", "container", "--format"])
            self.assertEqual(command[-2], "--")
            self.assertIn(".Image", command[4])
            self.assertNotIn(".Config.Env", command[4])

    def test_missing_and_unhealthy_and_ambiguous_and_extra_are_distinguished(self):
        rows = self.rows()
        rows[0]["Health"] = "unhealthy"
        rows[1]["State"] = "exited"
        rows[1]["Health"] = "healthy"
        rows[3]["Service"] = PRIVATE
        rows.append(rows[2])
        rc, result = self.run_status("\n".join(map(json.dumps, rows)))
        self.assertEqual(rc, 1)
        stack = result["stack"]
        self.assertEqual(stack["unexpected_container_count"], 1)
        states = stack["services"]
        self.assertEqual(states["brewcrm"]["health"], "unhealthy")
        self.assertEqual((states["brewforecast"]["runtime"], states["brewforecast"]["health"]),
                         ("exited", "unverified"))
        self.assertEqual(states["brewforecast-worker"]["runtime"], "ambiguous")
        self.assertEqual(states["brew-proxy"]["runtime"], "missing")

    def test_unknown_health_and_malformed_image_values_are_redacted(self):
        self.set_images()
        rows = self.rows()
        rows[0]["Health"] = PRIVATE
        rows[1]["ID"] = "--" + PRIVATE
        rows[2]["ID"] = rows[3]["ID"]
        rc, result = self.run_status(rows)
        self.assertEqual(rc, 1)
        service = result["stack"]["services"]
        self.assertEqual(service["brewcrm"]["health"], "unverified")
        self.assertEqual(service["brewforecast"]["image"]["status"], "unverified")
        self.assertEqual(service["brewforecast-worker"]["image"]["status"], "unverified")
        history = self.audit.read_text()
        self.assertNotIn(PRIVATE, history)

    def test_absent_invalid_and_wrong_project_distinct_from_health(self):
        rc, result = self.run_status("")
        self.assertEqual(rc, 1)
        self.assertTrue(all(s["runtime"] == "missing" for s in result["stack"]["services"].values()))
        for payload in (PRIVATE, [123], [{}], [{**self.rows()[0], "Project": PRIVATE}]):
            with self.subTest(payload_type=type(payload)):
                rc, result = self.run_status(payload)
                self.assertEqual(rc, 2)
                self.assertEqual(result["stack"]["status"], "unverified")
                self.assertTrue(all(s["runtime"] == "unverified" for s in result["stack"]["services"].values()))
        self.env["STATUS_MOCK_RESULT"] = "1"
        rc, result = self.run_status(self.rows())
        self.assertEqual(rc, 2)
        self.assertEqual(result["stack"]["reason"], "command-failed")

    def test_backup_timestamp_is_not_integrity_and_certificate_expiry_is_not_trust(self):
        manifest, pem = self.tmp / "manifest.json", self.tmp / "cert.pem"
        manifest.write_text(PRIVATE)
        manifest.chmod(0o600)
        epoch = time.time() - 48 * 3600
        os.utime(manifest, (epoch, epoch))
        pem.write_text(PRIVATE)
        rc, result = self.run_status(self.rows(), "--backup-manifest", str(manifest), "--certificate", str(pem))
        self.assertEqual(rc, 0)
        self.assertEqual(result["backup"]["status"], "timestamp-only")
        self.assertEqual(result["backup"]["age_hours"], 48)
        self.assertTrue(result["backup"]["age_warning"])
        self.assertEqual(result["backup"]["integrity"], "unverified")
        self.assertEqual(result["certificate"]["expires_utc"], "2099-12-31T00:00:00+00:00")
        self.assertEqual(result["certificate"]["trust_and_hostname"], "unverified")

    def worker_fixture(self, **changes):
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        def ago(seconds):
            return (now - timedelta(seconds=seconds)).isoformat()
        return {"state": "running", "started_at": ago(14400), "heartbeat_at": ago(10),
                "active_job": None, "jobs": {
                    "POS sync": {"last_success_at": ago(100), "consecutive_failures": 0,
                                 "last_error_type": PRIVATE},
                    "Database backup": {"last_success_at": ago(100), "consecutive_failures": 0},
                    PRIVATE: {"raw": PRIVATE}
                }, **changes}

    def test_worker_snapshot_fresh_stale_success_and_errors(self):
        path = self.tmp / "worker.json"
        data = self.worker_fixture()
        path.write_text(json.dumps(data))
        path.chmod(0o600)
        rc, result = self.run_status(self.rows(), "--worker-status", str(path))
        self.assertEqual(rc, 0)
        self.assertEqual(result["worker"], {"heartbeat": "clear", "pos_sync": "clear",
                                           "worker_backup": "clear"})
        data["jobs"]["POS sync"]["last_success_at"] = data["started_at"]
        data["jobs"]["Database backup"]["consecutive_failures"] = 1
        path.write_text(json.dumps(data))
        rc, result = self.run_status(self.rows(), "--worker-status", str(path))
        self.assertEqual(rc, 0)
        self.assertEqual(result["worker"], {"heartbeat": "clear", "pos_sync": "warning",
                                           "worker_backup": "warning"})
        data["heartbeat_at"] = data["started_at"]
        path.write_text(json.dumps(data))
        _, result = self.run_status(self.rows(), "--worker-status", str(path))
        self.assertEqual(result["worker"], {"heartbeat": "warning", "pos_sync": "unverified",
                                           "worker_backup": "unverified"})

    def test_worker_active_job_deadline_and_no_history(self):
        from datetime import datetime, timezone, timedelta
        data = self.worker_fixture(active_job="POS sync")
        data["jobs"]["POS sync"]["last_started_at"] = (
            datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()
        data["heartbeat_at"] = data["jobs"]["POS sync"]["last_started_at"]
        data["jobs"]["POS sync"]["last_success_at"] = None
        data["jobs"].pop("Database backup")
        path = self.tmp / "worker.json"
        path.write_text(json.dumps(data))
        path.chmod(0o600)
        _, result = self.run_status(self.rows(), "--worker-status", str(path))
        self.assertEqual(result["worker"], {"heartbeat": "clear", "pos_sync": "warning",
                                           "worker_backup": "unverified"})
        _, result = self.run_status(self.rows(), "--worker-status", str(path), "--worker-job-seconds", "200")
        self.assertEqual(result["worker"]["heartbeat"], "warning")
        self.assertEqual(result["worker"]["pos_sync"], "unverified")

    def test_worker_rejects_unsafe_missing_and_untrusted_evidence(self):
        data = self.worker_fixture()
        regular = self.tmp / "worker.json"
        regular.write_text(json.dumps(data))
        regular.chmod(0o600)
        link = self.tmp / "link"
        link.symlink_to(regular)
        hard = self.tmp / "hard"
        hard.hardlink_to(regular)
        fifo = self.tmp / "fifo"
        os.mkfifo(fifo)
        for path in (regular, link, fifo, self.tmp / "missing"):
            _, result = self.run_status(self.rows(), "--worker-status", str(path))
            self.assertEqual(set(result["worker"].values()), {"unverified"})
        hard.unlink()
        for invalid in (PRIVATE, "x" * 65537, json.dumps({**data, "heartbeat_at": "2099-12-31T00:00:00+00:00"})):
            regular.write_text(invalid)
            _, result = self.run_status(self.rows(), "--worker-status", str(regular))
            self.assertEqual(set(result["worker"].values()), {"unverified"})
        regular.write_text(json.dumps(data))
        regular.chmod(0o644)
        _, result = self.run_status(self.rows(), "--worker-status", str(regular))
        self.assertEqual(set(result["worker"].values()), {"unverified"})
        regular.chmod(0o600)
        rows = self.rows()
        rows[2]["State"] = "exited"
        _, result = self.run_status(rows, "--worker-status", str(regular))
        self.assertEqual(set(result["worker"].values()), {"unverified"})

    def test_invalid_arguments_do_not_echo_user_values(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--unknown", PRIVATE], env=self.env,
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 2)
        self.assertIn("--help", result.stderr)
        self.assertNotIn(PRIVATE, result.stdout + result.stderr)

    def test_missing_and_symlink_metadata_are_unverified(self):
        artifact, link = self.tmp / "data", self.tmp / "link"
        artifact.write_text(PRIVATE)
        artifact.chmod(0o600)
        link.symlink_to(artifact)
        rc, result = self.run_status(self.rows(), "--backup-manifest", str(link),
                                     "--certificate", str(self.tmp / "missing"))
        self.assertEqual(rc, 0)
        self.assertEqual(result["backup"]["status"], "unverified")
        self.assertEqual(result["certificate"]["status"], "unverified")


if __name__ == "__main__":
    unittest.main()
