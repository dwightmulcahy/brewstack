import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backup-bundle.py"


class BackupBundleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.bundle = self.root / "snapshot"
        self.bundle.mkdir(mode=0o700)
        self.output = self.root / "output"
        self.output.mkdir(mode=0o700)
        self.target = self.output / "brewstack-drill-fixture"
        self.crm = self.bundle / "brewcrm.zip"
        self.forecast = self.bundle / "brewforecast.sqlite3"
        self.native_crm = self.root / "data.db"
        with sqlite3.connect(self.native_crm) as db:
            db.execute("CREATE TABLE _collections(name)")
            db.execute("INSERT INTO _collections VALUES ('fixture')")
        self.write_crm()
        with sqlite3.connect(self.forecast) as db:
            db.execute("CREATE TABLE beers(name)")
            db.execute("INSERT INTO beers VALUES ('Synthetic lager')")
            db.execute("CREATE TABLE stock_events(delta_ml)")
            db.execute("PRAGMA user_version=20")
        self.forecast.chmod(0o600)

    def write_crm(self, extras=()):
        with zipfile.ZipFile(self.crm, "w") as archive:
            archive.write(self.native_crm, "data.db")
            archive.writestr("storage/synthetic/label.txt", "Synthetic upload")
            for member, body in extras:
                archive.writestr(member, body)
        self.crm.chmod(0o600)

    def run_ops(self, command, target=None, schema=20, forecast="v1.2.3", extra=()):
        args = [sys.executable, str(SCRIPT), command, str(self.bundle)]
        if target is not None:
            args.append(str(target))
        return subprocess.run(
            [*args, "--crm-version", "v3.2.1", "--forecast-version", forecast, "--forecast-schema", str(schema), *extra],
            capture_output=True, text=True, timeout=15,
        )

    def seal(self):
        result = self.run_ops("seal")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_seal_verify_and_restore_both_snapshots_to_new_target(self):
        self.seal()
        manifest = self.bundle / "manifest.json"
        self.assertEqual(stat.S_IMODE(manifest.stat().st_mode), 0o600)
        info = json.loads(manifest.read_text())
        self.assertEqual(info["files"]["brewcrm.zip"]["sha256"], hashlib.sha256(self.crm.read_bytes()).hexdigest())
        self.assertEqual(self.run_ops("verify").returncode, 0)
        result = self.run_ops("restore-drill", self.target)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.target / "brewcrm/storage/synthetic/label.txt").read_text(), "Synthetic upload")
        for app, name, table, value in (
            ("brewcrm", "data.db", "_collections", "fixture"),
            ("brewforecast", "brewforecast.sqlite3", "beers", "Synthetic lager"),
        ):
            with sqlite3.connect(self.target / app / name) as db:
                self.assertEqual(db.execute(f"SELECT name FROM {table}").fetchone()[0], value)

    def test_verify_uses_external_scratch_without_writing_archive(self):
        self.seal()
        before = self.bundle.stat().st_mtime_ns
        result = self.run_ops("verify", extra=("--scratch-dir", str(self.output)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(before, self.bundle.stat().st_mtime_ns)
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertEqual(self.run_ops("verify").returncode, 0)
        self.assertEqual(before, self.bundle.stat().st_mtime_ns)

    def test_verify_rejects_internal_or_nonprivate_scratch(self):
        self.seal()
        nested = self.bundle / "nested"
        nested.mkdir(mode=0o700)
        result = self.run_ops("verify", extra=("--scratch-dir", str(nested)))
        self.assertIn("outside the bundle", result.stderr)
        self.output.chmod(0o755)
        self.assertNotEqual(self.run_ops("verify", extra=("--scratch-dir", str(self.output))).returncode, 0)
        alias = self.root / "alias"
        alias.symlink_to(nested, target_is_directory=True)
        self.assertNotEqual(self.run_ops("verify", extra=("--scratch-dir", str(alias))).returncode, 0)

    def test_restoration_does_not_overwrite_and_rejects_arbitrary_target(self):
        self.seal()
        self.target.mkdir()
        keep = self.target / "marker"
        keep.write_text("keep")
        result = self.run_ops("restore-drill", self.target)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(keep.read_text(), "keep")
        arbitrary = self.output / "not-a-drill"
        self.assertNotEqual(self.run_ops("restore-drill", arbitrary).returncode, 0)
        self.assertFalse(arbitrary.exists())

    def test_tamper_rejected_and_failed_stage_removed(self):
        self.seal()
        with self.forecast.open("ab") as out:
            out.write(b"changed")
        result = self.run_ops("restore-drill", self.target)
        self.assertIn("checksum", result.stderr)
        self.assertFalse(self.target.exists())
        self.assertNotIn("changed", result.stdout)

    def test_corrupt_sqlite_mismatched_versions_and_schema_rejected(self):
        self.assertIn("schema", self.run_ops("seal", schema=19).stderr)
        self.seal()
        self.assertIn("versions", self.run_ops("verify", forecast="v1.2.4").stderr)
        manifest = self.bundle / "manifest.json"
        manifest.unlink()
        self.forecast.write_bytes(b"not SQLite")
        self.assertNotEqual(self.run_ops("seal").returncode, 0)
        self.assertFalse(manifest.exists())

    def test_malicious_archive_paths_symlinks_duplicates_and_sidecars_rejected(self):
        symbolic = zipfile.ZipInfo("symlink")
        symbolic.create_system = 3
        symbolic.external_attr = (stat.S_IFLNK | 0o777) << 16
        for entries in (
            [("../../escape", "payload")],
            [("/absolute", "payload")],
            [(symbolic, "data.db")],
            [("DATA.DB", "duplicate")],
            [("data.db-wal", "active sidecar")],
            [("storage/synthetic/label.txt/child", "not a directory")],
        ):
            with self.subTest(entries=entries):
                self.write_crm(entries)
                result = self.run_ops("seal")
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((self.bundle / "manifest.json").exists())
                self.assertFalse((self.root / "escape").exists())

    def test_zip_size_and_private_permissions_and_reseal_guard(self):
        self.write_crm([("large-payload", b"x" * (1024 * 1024))])
        self.assertIn("size limit", self.run_ops("seal", extra=("--max-mib", "1")).stderr)
        self.write_crm()
        self.crm.chmod(0o644)
        self.assertIn("private regular", self.run_ops("seal").stderr)
        self.crm.chmod(0o600)
        self.seal()
        self.assertIn("already sealed", self.run_ops("seal").stderr)


if __name__ == "__main__":
    unittest.main()
