"""Ensure candidate fixtures cannot use mutable or foreign images."""
import importlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent / "integration"))
runtime = importlib.import_module("compose_runtime")


class CandidateTests(unittest.TestCase):
    crm = "ghcr.io/dwightmulcahy/brewcrm@sha256:" + "a" * 64
    forecast = "ghcr.io/dwightmulcahy/brewforecast@sha256:" + "b" * 64
    proxy = "ghcr.io/dwightmulcahy/brewstack-proxy@sha256:" + "c" * 64

    def test_valid_staging_and_exact_sets(self):
        pins = {"CRM_IMAGE": self.crm, "FORECAST_IMAGE": self.forecast}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "images.json"
            path.write_text(json.dumps(pins))
            self.assertEqual(runtime.candidate_pins(path, None), pins)
            self.assertEqual(runtime.candidate_pins(path, self.proxy), {**pins, "PROXY_IMAGE": self.proxy})

    def test_rejects_wrong_repository_or_mutable_reference(self):
        for pin in (self.forecast, self.crm.replace("ghcr.io", "example.com"),
                    self.crm.split("@")[0] + ":0.9.0", self.crm + "\n"):
            with self.subTest(pin=pin), self.assertRaises(RuntimeError):
                runtime.checked_pin("CRM_IMAGE", pin)

    def test_rejects_partial_or_unexpected_json_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "images.json"
            for payload in ([], {"CRM_IMAGE": self.crm},
                            {"CRM_IMAGE": self.crm, "FORECAST_IMAGE": self.forecast, "PROXY_IMAGE": self.proxy}):
                with self.subTest(payload=payload), self.assertRaises(RuntimeError):
                    path.write_text(json.dumps(payload))
                    runtime.candidate_pins(path, None)

    def test_no_proxy_without_candidate_set(self):
        self.assertEqual(runtime.candidate_pins(None, None), {})
        with self.assertRaises(RuntimeError):
            runtime.candidate_pins(None, self.proxy)
