import runpy
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERIFY = runpy.run_path(str(ROOT / "scripts/validate.py"))["verify_compatibility"]


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.images = [f"example.invalid/{name}:1.0.0@sha256:" + str(i) * 64
                       for i, name in enumerate(("brewcrm", "brewforecast", "brewstack-proxy"), 1)]
        self.services = {name: {"image": image} for name, image in
                         zip(("brewcrm", "brewforecast", "brew-proxy"), self.images)}
        self.approval = dict(zip(("crm_image", "forecast_image", "proxy_image"), self.images))
        self.approval.update(projection_versions=[1, 2], architectures=["linux/amd64", "linux/arm64"])
        self.policy = {"known_incompatible": [], "required_projection_versions": [1, 2],
                       "expected_architectures": ["linux/amd64", "linux/arm64"],
                       "approved_pairs": [self.approval]}

    def verify(self):
        VERIFY({"services": self.services}, self.policy)

    def test_approved_set_requires_exact_proxy_digest(self):
        self.verify()
        self.services["brew-proxy"]["image"] = self.images[2].replace("3" * 64, "4" * 64)
        with self.assertRaisesRegex(ValueError, "not been approved"):
            self.verify()

    def test_legacy_approval_cannot_authorize_unknown_proxy(self):
        del self.approval["proxy_image"]
        with self.assertRaisesRegex(ValueError, "not been approved"):
            self.verify()

    def test_even_listed_mutable_proxy_tag_is_refused(self):
        self.approval["proxy_image"] = self.services["brew-proxy"]["image"] = self.images[2].split("@")[0]
        with self.assertRaisesRegex(ValueError, "not been approved"):
            self.verify()
