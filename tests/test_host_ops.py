import concurrent.futures
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "host-ops.py"
UID, GID = os.geteuid() or 12345, os.getegid() or 12345


class HostOperationsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # Resolve the system temporary path; e.g. macOS /var is a symlink.
        self.root = Path(self.temp.name).resolve()
        self.data = self.directory("data")
        self.backups = self.directory("backups")
        self.private = self.root / "credentials"
        self.private.mkdir(mode=0o700)

    def directory(self, name):
        d = self.root / name
        d.mkdir(mode=0o700)
        if os.geteuid() == 0:
            os.chown(d, UID, GID)
        return d

    def run_ops(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, timeout=15,
        )

    def storage(self, *args):
        return self.run_ops("validate-storage", "--min-free-mib", "1", *args)

    def mounts(self):
        return "--mount", "db", self.data, UID, GID, "--mount", "backup", self.backups, UID, GID

    def provision(self, name):
        return self.run_ops("provision-secret", self.private / name, "--uid", UID, "--gid", GID)

    def test_valid_non_destructive_storage_and_existing_database(self):
        db = self.data / "data.db"
        db.write_bytes(b"synthesized database path")
        result = self.storage(*self.mounts(), "--database", "db", db)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("2 mounts and 1", result.stdout)
        self.assertEqual(db.read_bytes(), b"synthesized database path")
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_malformed_paths_and_ids_fail_without_creating_directory(self):
        for path, uid in (("relative", UID), (str(self.data) + "/.", UID), (self.data, -1),
                          (self.data, 0), (self.data, "1e5"), (self.root / "missing", UID)):
            with self.subTest(path=path, uid=uid):
                result = self.storage("--mount", "db", path, uid, GID)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(str(self.root), result.stderr)
        self.assertFalse((self.root / "missing").exists())

    def test_reject_symlink_and_nested_and_duplicate_mount(self):
        nested = self.directory("data/nested")
        for second in (nested, self.data):
            with self.subTest(second=second):
                result = self.storage("--mount", "db", self.data, UID, GID, "--mount", "backup", second, UID, GID)
                self.assertIn("overlap", result.stderr)
        self.backups.rmdir()
        self.backups.symlink_to(nested, target_is_directory=True)
        self.assertIn("symlinked", self.storage(*self.mounts()).stderr)
        self.assertIn("duplicated", self.storage("--mount", "db", self.data, UID, GID,
                                                "--mount", "db", self.data, UID, GID).stderr)

    def test_reject_wrong_identity_permissions_and_insufficient_space(self):
        self.assertIn("UID:GID", self.storage("--mount", "db", self.data, UID + 1, GID).stderr)
        self.data.chmod(0o777)
        self.assertIn("group/world", self.storage(*self.mounts()).stderr)
        self.data.chmod(0o700)
        result = self.run_ops("validate-storage", *self.mounts(), "--min-free-mib", "999999999")
        self.assertIn("less than", result.stderr)

    def test_database_outside_mount_linked_or_repeated(self):
        db = self.data / "data.db"
        db.touch(mode=0o600)
        self.assertIn("outside", self.storage(*self.mounts(), "--database", "backup", db).stderr)
        self.assertIn("more than once", self.storage(*self.mounts(), "--database", "db", db,
                                                     "--database", "db", db).stderr)
        sym = self.data / "symlink"
        sym.symlink_to(db)
        self.assertIn("regular", self.storage(*self.mounts(), "--database", "db", sym).stderr)
        os.link(db, self.data / "hardlink")
        self.assertIn("unaliased", self.storage(*self.mounts(), "--database", "db", db).stderr)

    def test_provision_secret_private_unique_no_leak_no_overwrite(self):
        results = [self.provision("first"), self.provision("second")]
        first, second = (self.private / name for name in ["first", "second"])
        for result, path in zip(results, [first, second]):
            self.assertEqual(result.returncode, 0, result.stderr)
            info = path.stat()
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
            self.assertEqual((info.st_uid, info.st_gid), (UID, GID))
            value = path.read_text().strip()
            self.assertTrue(re.fullmatch(r"[A-Za-z0-9_-]{43}", value))
            self.assertNotIn(value, result.stdout + result.stderr)
        saved = first.read_bytes()
        self.assertNotEqual(saved, second.read_bytes())
        self.assertIn("no secret was overwritten", self.provision("first").stderr)
        self.assertEqual(saved, first.read_bytes())
        self.assertEqual(sorted(p.name for p in self.private.iterdir()), ["first", "second"])

    def test_secret_parent_permissions_symlink_and_target_symlink_fail(self):
        out = self.root / "unrelated"
        out.write_text("unchanged")
        (self.private / "target").symlink_to(out)
        self.assertIn("no secret was overwritten", self.provision("target").stderr)
        self.assertEqual(out.read_text(), "unchanged")
        self.private.chmod(0o755)
        self.assertIn("0700", self.provision("other").stderr)
        self.assertFalse((self.private / "other").exists())
        alternate = self.root / "alternate"
        alternate.symlink_to(self.private, target_is_directory=True)
        self.assertNotEqual(self.run_ops("provision-secret", alternate / "other", "--uid", UID, "--gid", GID).returncode, 0)

    def test_concurrent_initialization_exactly_one_writer(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.provision("shared"), range(8)))
        self.assertEqual(sum(r.returncode == 0 for r in results), 1)
        self.assertTrue(all("no secret was overwritten" in r.stderr for r in results if r.returncode))
        self.assertEqual([p.name for p in self.private.iterdir()], ["shared"])


if __name__ == "__main__":
    unittest.main()
