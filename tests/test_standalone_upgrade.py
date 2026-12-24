from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent / "integration"))
import standalone_upgrade as fixture


class StandaloneTests(unittest.TestCase):
    def test_stops_and_removes_before_reverting_ownership(self):
        path = Path("/disposable/fixture")
        env = {"PB_ENCRYPTION_KEY": "fixture-only"}
        cid = "a" * 64
        with patch.object(fixture, "owner") as owner, patch.object(
                fixture, "docker_env", side_effect=[cid, '{"Running":true,"Health":{"Status":"healthy"}}', "", ""]) as docker:
            with fixture.start_image("crm-new", path, env):
                self.assertEqual(owner.call_count, 1)
            run, inspect, stop, remove = docker.call_args_list
            self.assertIn("none", run.args[0])
            self.assertIn("--read-only", run.args[0])
            self.assertNotIn("fixture-only", run.args[0])
            self.assertEqual(stop.args[0], ["stop", "-t", "15", cid])
            self.assertEqual(remove.args[0], ["rm", "-f", "-v", cid])
            self.assertEqual(owner.call_count, 2)

    def test_unhealthy_container_is_removed_and_mount_reclaimed(self):
        cid = "a" * 64
        with patch.object(fixture, "owner") as owner, patch.object(
                fixture, "docker_env", side_effect=[cid, '{"Running":true,"Health":{"Status":"unhealthy"}}', ""]) as docker:
            with self.assertRaises(fixture.native.FixtureFailure):
                with fixture.start_image("crm-new", Path("/disposable/fixture"), {}):
                    self.fail("Unhealthy service must not count as accepted")
            self.assertEqual(docker.call_args.args[0], ["rm", "-f", "-v", cid])
            self.assertEqual(owner.call_count, 2)


if __name__ == "__main__":
    unittest.main()
