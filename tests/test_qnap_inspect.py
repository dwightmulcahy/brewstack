import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/qnap-inspect.sh"


class QnapInspectionTests(unittest.TestCase):
    def setUp(self):
        # /tmp is intentionally rejected as a world-writable ancestor.
        self.root = tempfile.TemporaryDirectory(dir=Path.home().resolve())
        self.addCleanup(self.root.cleanup)
        self.path = Path(self.root.name)
        self.uid = str(os.getuid())
        self.gid = str(os.getgid())
        if "0" in (self.uid, self.gid):
            self.skipTest("inspection expects a non-root service identity")

    def run_check(self, kind, path, uid=None, gid=None):
        return subprocess.run(
            ["sh", str(SCRIPT), kind, str(path), uid or self.uid, gid or self.gid],
            capture_output=True, text=True,
        )

    def test_storage_and_writable_ancestor(self):
        d = self.path / "app"
        d.mkdir(mode=0o700)
        self.assertEqual(self.run_check("storage", d).returncode, 0)
        self.path.chmod(0o777)
        result = self.run_check("storage", d)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ancestor is group/world writable", result.stderr)
        self.assertNotIn(str(d), result.stderr)
        self.path.chmod(0o700)
        d.chmod(0o755)
        self.assertNotEqual(self.run_check("storage", d).returncode, 0)

    def test_secret_never_reads_or_emits_content(self):
        p = self.path / "credential"
        p.write_text("synthetic-content-must-never-appear")
        p.chmod(0o600)
        result = self.run_check("secret", p)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("synthetic-content", result.stdout + result.stderr)
        self.assertNotIn(str(p), result.stdout + result.stderr)
        p.chmod(0o644)
        self.assertNotEqual(self.run_check("secret", p).returncode, 0)
        p.chmod(0o400)
        self.assertEqual(self.run_check("secret", p).returncode, 0)
        self.assertNotEqual(self.run_check("secret", p, uid=str(os.getuid()+1)).returncode, 0)
        link = self.path / "symlink"
        link.symlink_to(p)
        self.assertNotEqual(self.run_check("secret", link).returncode, 0)
        hard = self.path / "hardlink"
        hard.hardlink_to(p)
        self.assertNotEqual(self.run_check("secret", p).returncode, 0)

    def test_database_checks_all_present_sidecars(self):
        db = self.path / "data.db"
        db.touch(mode=0o600)
        self.assertEqual(self.run_check("database", db).returncode, 0)
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = self.path / (db.name + suffix)
            sidecar.touch(mode=0o644)
            self.assertNotEqual(self.run_check("database", db).returncode, 0)
            sidecar.chmod(0o600)
            self.assertEqual(self.run_check("database", db).returncode, 0)
            sidecar.unlink()
            sidecar.symlink_to(self.path / "missing")
            self.assertNotEqual(self.run_check("database", db).returncode, 0)
            sidecar.unlink()

    def test_local_digest_match_and_mismatch(self):
        digest = "ghcr.io/example/application@sha256:" + "a"*64
        image = "sha256:" + "b"*64
        docker = self.path / "docker"
        docker.write_text(
            "#!/bin/sh\n"
            "case \"$1 $2\" in\n"
            f"  'inspect --type') printf '%s\\n' '{image}';;\n"
            f"  'image inspect') printf '%s\\n' '{digest}';;\n"
            "  *) exit 1;;\nesac\n"
        )
        docker.chmod(0o700)
        env = {**os.environ, "PATH": str(self.path) + ":" + os.environ["PATH"]}
        for pin, expected in ((digest, 0), (digest[:-1]+"f", 1), ("latest", 1),
                              (digest+"\nlatest", 1), ("latest\n"+digest, 1)):
            result = subprocess.run(["sh", str(SCRIPT), "image", "fixture", pin],
                                    env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, expected)
            self.assertNotIn(digest, result.stdout + result.stderr)
        docker.write_text(docker.read_text().replace(image, image+"\nmalformed"))
        result = subprocess.run(["sh", str(SCRIPT), "image", "fixture", digest],
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("unexpected image ID", result.stderr)
