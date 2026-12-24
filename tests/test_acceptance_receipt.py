"""Test receipt guards with synthetic metadata, without network or Docker."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("acceptance_receipt", Path(__file__).parents[1] / "scripts/acceptance-receipt.py")
receipt = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(receipt)
REV = "a" * 40
INDEX = "sha256:" + "1" * 64
PLATFORM = "sha256:" + "2" * 64
IMAGE = "sha256:" + "3" * 64
REF = "ghcr.io/dwightmulcahy/brewcrm@" + INDEX


class ReceiptTests(unittest.TestCase):
    def test_native_evidence(self):
        index = {"manifests": [{"platform": {"os": "linux", "architecture": "amd64"}, "digest": PLATFORM}]}
        native = {"config": {"digest": IMAGE}}
        local = {"Id": IMAGE, "Os": "linux", "Architecture": "amd64",
                 "Config": {"Labels": {"org.opencontainers.image.revision": REV}}}
        with patch.object(receipt, "token", return_value="synthetic"), \
                patch.object(receipt, "manifest", side_effect=[index, native]), \
                patch.object(receipt, "inspect_image", return_value=local):
            result = receipt.evidence("CRM_IMAGE", REF, "amd64", IMAGE, REV)
        self.assertEqual(result, dict(image=REF, platform_manifest=PLATFORM,
                                     config_digest=IMAGE, source_revision=REV))
        for altered_index, altered_native, altered_local in [
            ({"manifests": []}, native, local),
            ({"manifests": index["manifests"] * 2}, native, local),
            (index, {"config": {"digest": INDEX}}, local),
            (index, native, dict(local, Architecture="arm64")),
            (index, native, dict(local, Config={"Labels": {}})),
        ]:
            with patch.object(receipt, "token", return_value="synthetic"), \
                    patch.object(receipt, "manifest", side_effect=[altered_index, altered_native]), \
                    patch.object(receipt, "inspect_image", return_value=altered_local), self.assertRaises(ValueError):
                receipt.evidence("CRM_IMAGE", REF, "amd64", IMAGE, REV)

    def test_ref_and_manifest_validation(self):
        with patch.object(receipt, "token") as token:
            for bad in ("ghcr.io/other/brewcrm@" + INDEX, "ghcr.io/dwightmulcahy/brewcrm:latest"):
                with self.assertRaises(ValueError):
                    receipt.evidence("CRM_IMAGE", bad, "amd64", IMAGE, REV)
            token.assert_not_called()
        with patch.object(receipt, "fetch", return_value=b"{}"), self.assertRaises(ValueError):
            receipt.manifest(receipt.NAMES["CRM_IMAGE"], INDEX, "synthetic")

    def test_receipt_binds_the_three_images_and_context(self):
        candidates = {key: "ghcr.io/" + name + "@" + INDEX for key, name in receipt.NAMES.items()
                      if key != "PROXY_IMAGE"}
        provenance = {key: {"image": value, "source_revision": REV} for key, value in candidates.items()}
        proxy = "ghcr.io/" + receipt.NAMES["PROXY_IMAGE"] + "@" + INDEX
        ids = dict.fromkeys(receipt.NAMES, IMAGE)
        args = (candidates, provenance, proxy, "arm64", ids, REV, "123", "2")
        with patch.object(receipt, "evidence", return_value={"synthetic": True}) as evidence:
            result = receipt.receipt(*args)
            self.assertEqual(set(result["images"]), set(receipt.NAMES))
            self.assertEqual(result["architecture"], "linux/arm64")
            self.assertTrue(result["workflow"].endswith("/123/attempts/2"))
            self.assertIn("not production approval", result["purpose"])
            self.assertEqual(evidence.call_count, 3)
            proxy_revision = "b" * 40
            result = receipt.receipt(*args, proxy_revision=proxy_revision)
            self.assertEqual(result["stack_revision"], REV)
            self.assertEqual(evidence.call_args.args[-1], proxy_revision)
            with self.assertRaises(ValueError):
                receipt.receipt(*args, proxy_revision="latest")
        with patch.object(receipt, "evidence") as evidence:
            for invalid in [(candidates, {}, proxy, "arm64", ids, REV, "123", "2"),
                            (candidates, dict(provenance, CRM_IMAGE={"image": proxy}), proxy, "arm64", ids, REV, "123", "2"),
                            (candidates, provenance, proxy, "arm64", {}, REV, "123", "2"),
                            (candidates, provenance, proxy, "arm64", ids, REV, "0", "2")]:
                with self.assertRaises(ValueError):
                    receipt.receipt(*invalid)
            evidence.assert_not_called()


if __name__ == "__main__":
    unittest.main()
