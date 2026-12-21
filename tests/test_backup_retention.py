from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "backup-retention.py"
MARKER = "fixture-credential-never-report"
AS_OF = "2025-03-10T12:00:00Z"


class BackupRetentionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.archive = self.root / "archive"
        self.scratch = self.root / "scratch"
        self.archive.mkdir(mode=0o700)
        self.scratch.mkdir(mode=0o700)
        self.crm = self.root / "data.db"
        with sqlite3.connect(self.crm) as db:
            db.execute("CREATE TABLE _collections(name)")
            db.execute("INSERT INTO _collections VALUES (?)", (MARKER,))
        self.crm.chmod(0o600)

    def bundle(self, stamp, *, pin=("v1", "v2", 20)):
        dt = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
        dest = self.archive / dt.strftime("brewstack-%Y%m%dT%H%M%SZ")
        dest.mkdir(mode=0o700)
        forecast = dest / "brewforecast.sqlite3"
        with sqlite3.connect(forecast) as db:
            db.execute("CREATE TABLE beers (name)")
            db.execute("CREATE TABLE stock_events (delta_ml)")
            db.execute(f"PRAGMA user_version={pin[2]}")
            db.execute("INSERT INTO beers VALUES (?)", (MARKER,))
        crm = dest / "brewcrm.zip"
        with zipfile.ZipFile(crm, "w") as zip_:
            zip_.write(self.crm, "data.db")
            zip_.writestr("storage/test/synthetic.txt", MARKER)
        descriptions = {}
        for artifact in (forecast, crm):
            artifact.chmod(0o600)
            blob = artifact.read_bytes()
            descriptions[artifact.name] = {"size": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}
        manifest = dest / "manifest.json"
        manifest.write_text(json.dumps({"format": 1, "created_utc": stamp, "crm_version": pin[0],
                                        "forecast_version": pin[1], "forecast_schema": pin[2],
                                        "files": descriptions}))
        manifest.chmod(0o600)
        return dest

    def run_plan(self, *args, pins=None):
        if pins is None:
            pins = [("v1", "v2", "20")]
        flags = [value for pin in pins for value in ("--allow-version", *pin)]
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), str(self.archive), "--scratch-dir", str(self.scratch),
             "--as-of", AS_OF, *flags, *args],
            text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(proc.stderr, "")
        self.assertNotIn(MARKER, proc.stdout)
        self.assertNotIn(str(self.root), proc.stdout)
        self.assertEqual(list(self.scratch.iterdir()), [])
        return proc.returncode, json.loads(proc.stdout)

    def test_daily_weekly_monthly_holds_and_preservation(self):
        timestamps = ["2025-03-10T10:00:00Z", "2025-03-10T09:00:00Z", "2025-03-09T07:00:00Z",
                      "2025-03-03T07:00:00Z", "2025-03-02T07:00:00Z", "2025-02-15T07:00:00Z",
                      "2025-02-01T07:00:00Z", "2023-01-01T07:00:00Z"]
        newest, same_day, yesterday, prior_monday, old_sunday, feb, feb_older, hold = [
            self.bundle(t) for t in timestamps
        ]
        unmanaged = self.archive / MARKER
        unmanaged.mkdir()
        before = {str(p): (p.stat().st_mtime_ns, p.read_bytes())
                  for p in self.archive.glob("*/*") if p.is_file()}
        code, report = self.run_plan("--daily", "2", "--weekly", "2", "--monthly", "2",
                                     "--minimum-days", "1", "--hold", hold.name)
        self.assertEqual((code, report["mode"], report["status"]), (0, "dry-run", "planned"))
        self.assertEqual(report["ignored_entry_count"], 1)
        keep = {row["bundle"]: set(row["reasons"]) for row in report["keep"]}
        self.assertTrue({"daily", "weekly", "monthly"} <= keep[newest.name])
        self.assertNotIn("daily", keep[same_day.name])
        self.assertTrue({"daily", "weekly"} <= keep[yesterday.name])
        self.assertNotIn(prior_monday.name, keep)
        self.assertNotIn(old_sunday.name, keep)
        self.assertEqual(keep[feb.name], {"monthly"})
        self.assertEqual(keep[hold.name], {"operator-hold"})
        self.assertEqual(set(report["review_only"]), {prior_monday.name, old_sunday.name, feb_older.name})
        after = {str(p): (p.stat().st_mtime_ns, p.read_bytes())
                 for p in self.archive.glob("*/*") if p.is_file()}
        self.assertEqual(before, after)

    def test_corruption_and_incomplete_bundle_block_review(self):
        self.bundle("2025-03-09T09:00:00Z")
        damaged = self.bundle("2024-01-05T09:00:00Z")
        extra = self.archive / "brewstack-20240101T090000Z"
        extra.mkdir(mode=0o700)
        with (damaged / "brewforecast.sqlite3").open("ab") as out:
            out.write(MARKER.encode())
        code, report = self.run_plan()
        self.assertEqual((code, report["status"], report["review_only"]), (2, "blocked", []))
        self.assertIn("bundle failed native integrity verification", report["issues"])
        self.assertIn("bundle is incomplete or contains unrecognized files", report["issues"])
        self.assertEqual(report["verified_bundle_count"], 1)

    def test_seal_metadata_does_not_replace_native_integrity(self):
        b = self.bundle("2025-03-09T09:00:00Z")
        artifact = b / "brewforecast.sqlite3"
        artifact.write_bytes(MARKER.encode())
        meta = b / "manifest.json"
        rewritten = json.loads(meta.read_text())
        rewritten["files"][artifact.name] = {"size": artifact.stat().st_size,
                                             "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest()}
        meta.write_text(json.dumps(rewritten))
        code, report = self.run_plan()
        self.assertEqual(code, 2)
        self.assertIn("bundle failed native integrity verification", report["issues"])

    def test_new_and_historical_pins_are_explicit(self):
        old = self.bundle("2025-02-01T09:00:00Z", pin=("v1-old", "v2-old", 19))
        self.bundle("2025-03-06T09:00:00Z")
        code, report = self.run_plan()
        self.assertEqual(code, 2)
        self.assertIn("bundle versions and schema are not explicitly approved", report["issues"])
        code, report = self.run_plan(pins=[("v1", "v2", "20"), ("v1-old", "v2-old", "19")])
        self.assertEqual(code, 0)
        self.assertIn(old.name, {row["bundle"] for row in report["keep"]})
        self.assertNotIn("v1-old", repr(report))

    def test_minimum_copies_empty_archive_and_unknown_hold(self):
        self.assertEqual(self.run_plan()[0], 2)
        for m in range(1, 4):
            self.bundle(f"2023-0{m}-01T09:00:00Z")
        code, report = self.run_plan("--daily", "0", "--weekly", "0", "--monthly", "0")
        self.assertEqual(code, 0)
        self.assertEqual(len(report["keep"]), 2)
        self.assertEqual(len(report["review_only"]), 1)
        code, report = self.run_plan("--hold", "brewstack-20240101T090000Z")
        self.assertEqual(code, 2)
        self.assertEqual(report["review_only"], [])

    def test_bad_dates_links_and_extra_artifacts_block(self):
        bundle = self.bundle("2025-03-09T09:00:00Z")
        (self.archive / "brewstack-20250308T090000Z").symlink_to(bundle, target_is_directory=True)
        (self.archive / "brewstack-20250230T090000Z").mkdir(mode=0o700)
        (bundle / MARKER).write_text(MARKER)
        code, report = self.run_plan()
        self.assertEqual(code, 2)
        self.assertEqual(report["review_only"], [])
        self.assertEqual(report["verified_bundle_count"], 0)

    def test_future_dated_and_renamed_bundle_cannot_win(self):
        earlier = self.bundle("2025-03-09T09:00:00Z")
        earlier.rename(self.archive / "brewstack-20250310T090000Z")
        self.bundle("2025-03-10T13:00:00Z")
        code, report = self.run_plan()
        self.assertEqual(code, 2)
        self.assertIn("bundle name is future dated", report["issues"])
        self.assertIn("bundle seal timestamp is outside its capture window", report["issues"])


if __name__ == "__main__":
    unittest.main()
