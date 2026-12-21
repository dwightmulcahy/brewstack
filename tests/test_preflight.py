import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import preflight

class PreflightTests(unittest.TestCase):
    def test_secret_permissions_symlinks_and_empty_files(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory) / "token"
            p.write_text("synthetic")
            p.chmod(0o600)
            self.assertEqual(preflight.safe_file(str(p), os.getuid()).st_size, 9)
            p.chmod(0o644)
            with self.assertRaisesRegex(preflight.Unsafe, "mode 0400 or 0600"):
                preflight.safe_file(str(p), os.getuid())
            self.assertEqual(preflight.safe_file(str(p), os.getuid(), public=True).st_size, 9)
            p.chmod(0o600)
            with self.assertRaisesRegex(preflight.Unsafe, "service UID"):
                preflight.safe_file(str(p), os.getuid()+1)
            link = Path(directory) / "link"
            link.symlink_to(p)
            with self.assertRaisesRegex(preflight.Unsafe, "single, nonempty"):
                preflight.safe_file(str(link), os.getuid())
            p.write_text("")
            with self.assertRaisesRegex(preflight.Unsafe, "single, nonempty"):
                preflight.safe_file(str(p), os.getuid())

    def test_tls_key_names_and_expiration_with_real_certificate(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)
            names = ("crm.brewstack.test", "forecast.brewstack.test", "api.brewstack.test")
            key = str(p / "key.pem")
            cert = str(p / "cert.pem")
            command = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                       "-subj", f"/CN={names[0]}", "-addext",
                       "subjectAltName=" + ",".join("DNS:"+h for h in names)]
            subprocess.run(command + ["-keyout", key, "-out", cert], check=True, capture_output=True)
            model = {"secrets": {"proxy_cert": {"file": cert}, "proxy_key": {"file": key}},
                     "services": {"brew-proxy": {"environment": dict(zip(preflight.HOST_LABELS, names))}}}
            preflight.inspect_tls(model, 24)
            with self.assertRaisesRegex(preflight.Unsafe, "expires too soon"):
                preflight.inspect_tls(model, 72)
            model["services"]["brew-proxy"]["environment"]["FORECAST_API_HOST"] = "wrong.brewstack.test"
            with self.assertRaisesRegex(preflight.Unsafe, "lacks a configured hostname"):
                preflight.inspect_tls(model, 24)
            with (p / "key.pem").open("w") as wrong:
                wrong.write("not a private key")
            with self.assertRaisesRegex(preflight.Unsafe, "cannot be loaded together"):
                preflight.inspect_tls(model, 24)

if __name__ == "__main__":
    unittest.main()
