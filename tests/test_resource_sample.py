import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

FILE = Path(__file__).resolve().parent / "integration/resource_sample.py"
SPEC = importlib.util.spec_from_file_location("resource_sample", FILE)
RESOURCE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RESOURCE)


class TestResourceSample(unittest.TestCase):
    def test_stats_memory_units(self):
        self.assertEqual(RESOURCE.parse_stats(b"0.25%\t5.5MiB / 128MiB\n"), (0.25, 5767168))
        self.assertEqual(RESOURCE.parse_stats(b"2%\t60kB / 5GB"), (2, 60000))
        self.assertEqual(RESOURCE.parse_stats(b"0.00%\t0B / 0B"), (0, 0))
        self.assertEqual(RESOURCE.parse_stats(b"75.5%\t1.05GiB / 2GiB\n"), (75.5, 1127428915))

    def test_invalid_stats_are_not_copied(self):
        for raw in (b"NaN%\t5MiB", b"25%\ttext", b"1%\t99EiB",
                    b"10001%\t5B", b"20%\t7MiB\n99%\t1B",
                    b"1%\t5\xffB", b"0.2%\t0B" * 100):
            with self.subTest(raw=raw):
                self.assertIsNone(RESOURCE.parse_stats(raw))

    def test_bounded_docker_invocation(self):
        with patch.object(RESOURCE.subprocess, "run", side_effect=subprocess.TimeoutExpired("docker", 8)) as run:
            self.assertIsNone(RESOURCE.observe("invalid id; echo private", {}))
            run.assert_not_called()
            self.assertIsNone(RESOURCE.observe("abcdef012345", {"DOCKER_HOST": "unix:///var/run/docker.sock"}))
            cmd, = run.call_args.args
            self.assertEqual(cmd[-1], "abcdef012345")
            self.assertEqual(cmd[:3], ["docker", "stats", "--no-stream"])
            self.assertEqual(run.call_args.kwargs["timeout"], 8)
            self.assertEqual(run.call_args.kwargs["stderr"], subprocess.DEVNULL)

    def test_schema_keeps_fixed_names_and_omits_missing_values(self):
        seen = []
        stat = lambda i, env: seen.append(i) or ((1, 1024) if i == "one-id" else None)
        seconds = iter((0, 0.001, 1, 1.010, 2, 2.020))
        summary = RESOURCE.sample(505, {"brewcrm": "one-id", "secret-container": "owner-id"},
                                  {"crm_health": lambda: True, "unknown-probe-token": lambda: True},
                                  {}, stats=stat, clock=lambda: next(seconds), wait=lambda _: None)
        self.assertEqual(len(seen), 12)
        self.assertEqual(set(summary["services"]), set(RESOURCE.SERVICES))
        self.assertEqual(set(summary["probes"]), set(RESOURCE.PROBES))
        self.assertEqual(summary["services"]["brewcrm"]["memory_bytes_max"], 1024)
        self.assertEqual(summary["services"]["brewforecast"], {"samples": 0})
        self.assertEqual(summary["probes"]["crm_health"]["latency_ms_median"], 10)
        self.assertEqual(summary["probes"]["crm_health"]["latency_ms_max"], 20)
        for fragment in ("one-id", "owner-id", "secret-container", "unknown-probe-token"):
            self.assertNotIn(fragment, json.dumps(summary))

    def test_failed_probe_returns_no_synthetic_latency(self):
        def missing():
            raise OSError("private error detail")
        seconds = iter(range(6))
        self.assertEqual(RESOURCE.summarize_latency(missing, lambda: next(seconds)), {"samples": 0})
        self.assertIsNone(RESOURCE.duration_ms(1, 0))
        self.assertIsNone(RESOURCE.duration_ms(0, 400))
        self.assertIsNone(RESOURCE.duration_ms(0, float("inf")))

    def test_mixed_requests_count_failures_and_allowlist(self):
        def failed():
            raise OSError("hidden private response")
        report = RESOURCE.sample_mixed({
            "crm_health": lambda: True,
            "forecast_beers": failed,
            "crm_projection_v2": lambda: False,
            "secret_probe": lambda: self.fail("unknown callback invoked"),
        })
        self.assertEqual(report["attempted"], 12)
        self.assertEqual(report["successful"], 4)
        self.assertEqual(report["probes"]["crm_health"]["samples"], 4)
        self.assertEqual(report["probes"]["forecast_beers"], {"samples": 0})
        self.assertEqual(report["probes"]["crm_projection_v2"], {"samples": 0})
        self.assertNotIn("private", json.dumps(report))
        self.assertNotIn("secret", json.dumps(report))
        self.assertEqual(report["rounds"], 4)
        self.assertEqual(report["max_concurrent_requests"], 3)

    def test_mixed_requests_actually_overlap(self):
        from threading import Barrier
        barrier = Barrier(3)
        def probe():
            barrier.wait(timeout=2)
            return True
        report = RESOURCE.sample_mixed(dict.fromkeys(RESOURCE.PROBES, probe))
        self.assertEqual(report["successful"], 12)
