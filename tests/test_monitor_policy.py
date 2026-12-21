import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("validate_stack", ROOT / "scripts/validate.py")
VALIDATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VALIDATE)
COMPOSE = [os.environ["COMPOSE_BIN"]] if os.environ.get("COMPOSE_BIN") else ["docker", "compose"] if shutil.which("docker") else []


@unittest.skipUnless(COMPOSE, "Compose CLI required to render monitoring policy (Docker daemon not needed)")
class MonitoringPolicyTest(unittest.TestCase):
    def model(self, discovery=False, pos=False):
        env = {k: v for k, v in os.environ.items() if k != "BREWSTACK_UPDOCK_DISCOVER"}
        if discovery:
            env["BREWSTACK_UPDOCK_DISCOVER"] = "true"
        override = ["-f", "compose.pos.yaml"] if pos else []
        result = subprocess.check_output(
            [*COMPOSE, "--env-file", "tests/stack.env", "-f", "compose.yaml", *override, "config", "--format", "json"],
            cwd=ROOT, env=env,
        )
        return json.loads(result)

    def test_every_service_defaults_out_and_explicit_opt_in_stays_protected(self):
        for discovery, pos in ((False, False), (True, False), (True, True)):
            with self.subTest(discovery=discovery, pos=pos):
                model = self.model(discovery, pos)
                VALIDATE.verify(model, pos)
                for service in model["services"].values():
                    self.assertEqual(service["labels"]["updock.enable"], str(discovery).lower())
                    self.assertEqual(service["labels"]["updock.protected"], "true")
                    self.assertEqual(service["labels"]["updock.monitor-only"], "true")

    def test_validator_rejects_removed_or_weakened_updock_guards(self):
        for label in ("updock.monitor-only", "updock.protected"):
            with self.subTest(label=label):
                model = self.model(discovery=True)
                model["services"]["brewforecast-worker"]["labels"][label] = "false"
                with self.assertRaisesRegex(ValueError, "modification must remain blocked"):
                    VALIDATE.verify(model)
