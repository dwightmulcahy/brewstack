"""Exercise publication guards without contacting the registry or Docker."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("proxy_release", Path(__file__).parents[1] / "scripts/proxy-release.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)
REV = "a" * 40
AMD = "sha256:" + "1" * 64
ARM = "sha256:" + "2" * 64
AMD_MAN = "sha256:" + "3" * 64
ARM_MAN = "sha256:" + "4" * 64
INDEX = "sha256:" + "5" * 64


def index():
    return {"manifests": [
        {"platform": {"os": "linux", "architecture": "amd64"}, "digest": AMD_MAN},
        {"platform": {"os": "linux", "architecture": "arm64"}, "digest": ARM_MAN},
    ]}


class ReleaseTests(unittest.TestCase):
    def test_version(self):
        self.assertEqual(release.version("0.1.0"), "0.1.0")
        for value in ("latest", "v1.0.0", "01.0.0", "1.0.0\n", "1.0", "1.0.0;echo bad"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                release.version(value)

    def test_index_exactly_native(self):
        release.check_index(index(), {"amd64": AMD_MAN, "arm64": ARM_MAN})
        release.check_index({"manifests": list(reversed(index()["manifests"]))},
                            {"amd64": AMD_MAN, "arm64": ARM_MAN})
        for bad in ({}, {"manifests": index()["manifests"] * 2},
                    {"manifests": [index()["manifests"][0]] * 2}):
            with self.assertRaises(ValueError):
                release.check_index(bad, {"amd64": AMD_MAN, "arm64": ARM_MAN})
        with self.assertRaises(ValueError):
            release.check_index(index(), {"amd64": ARM_MAN, "arm64": AMD_MAN})

    def test_image_identity(self):
        data = {"Id": AMD, "Os": "linux", "Architecture": "amd64", "Config": {"Labels": {
            "org.opencontainers.image.revision": REV, "org.opencontainers.image.source": release.SOURCE}}}
        with patch.object(release, "docker", return_value=json.dumps([data])):
            release.image_info("local", "amd64", REV, AMD)
            for arch, revision, image_id in (("arm64", REV, AMD), ("amd64", "b" * 40, AMD),
                                             ("amd64", REV, ARM)):
                with self.assertRaises(ValueError):
                    release.image_info("local", arch, revision, image_id)

    def test_archive_hash_must_match_before_load(self):
        with tempfile.TemporaryDirectory() as place:
            p = Path(place)
            (p / "image.tar").write_bytes(b"modified")
            (p / "metadata.json").write_text(json.dumps({"arch": "amd64", "revision": REV,
                "image_id": AMD, "archive_sha256": "0" * 64}))
            with patch.object(release, "docker") as docker:
                with self.assertRaises(ValueError):
                    release.load_archive(p, "amd64", REV)
                docker.assert_not_called()

    def test_publish_uses_config_digests_and_refuses_existing_tag(self):
        for existing in (True, False):
            with self.subTest(existing=existing), tempfile.TemporaryDirectory() as place:
                output = Path(place) / "output"
                with patch.dict(os.environ, {"GHCR_TOKEN": "synthetic-token", "GITHUB_ACTOR": "test"}), \
                        patch.object(release, "load_archive", side_effect=[AMD, ARM]), \
                        patch.object(release, "docker") as docker, \
                        patch.object(release, "registry_token", return_value="synthetic-pull"), \
                        patch.object(release, "registry_manifest", side_effect=[
                            (INDEX, index()) if existing else None,
                            (AMD_MAN, {"config": {"digest": AMD}}),
                            (ARM_MAN, {"config": {"digest": ARM}}), (INDEX, index())]):
                    if existing:
                        with self.assertRaises(ValueError):
                            release.publish(Path(place), "0.1.0", REV, "10", "1", output)
                        self.assertFalse(output.exists())
                    else:
                        release.publish(Path(place), "0.1.0", REV, "10", "1", output)
                        self.assertIn(release.REPO + "@" + INDEX, output.read_text())
                    calls = [call for call in docker.call_args_list if call.args[:2] == ("buildx", "imagetools")]
                    self.assertEqual(len(calls), int(not existing))
                    if not existing:
                        self.assertIn(release.REPO + "@" + AMD_MAN, calls[0].args)
                        self.assertIn(release.REPO + "@" + ARM_MAN, calls[0].args)
                    self.assertNotIn("GHCR_TOKEN", os.environ)


if __name__ == "__main__":
    unittest.main()
