import fcntl
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backup-publish.py"


class PublishTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.archive = self.root / "archive"
        self.source.mkdir(mode=0o700)
        self.archive.mkdir(mode=0o700)
        self.capture = (datetime.now(timezone.utc) - timedelta(seconds=2)).strftime("%Y%m%dT%H%M%SZ")
        crm = self.root / "fixture.db"
        with sqlite3.connect(crm) as db:
            db.execute("CREATE TABLE _collections(id INTEGER)")
        with zipfile.ZipFile(self.source / "brewcrm.zip", "w") as z:
            z.write(crm, "data.db")
        with sqlite3.connect(self.source / "brewforecast.sqlite3") as db:
            db.executescript("PRAGMA user_version=20; CREATE TABLE beers(id INTEGER); CREATE TABLE stock_events(id INTEGER);")
        for p in self.source.iterdir():
            p.chmod(0o600)

    def call(self, capture=None, source=None):
        return subprocess.run([sys.executable, str(SCRIPT), str(source or self.source), str(self.archive),
                               "--capture-start", capture or self.capture, "--crm-version", "0.9.0",
                               "--forecast-version", "0.3.0", "--forecast-schema", "20"],
                              capture_output=True, text=True)

    def test_publish_verify_and_no_replace(self):
        result = self.call()
        self.assertEqual(result.returncode, 0, result.stderr)
        dest = self.archive / ("brewstack-" + self.capture)
        self.assertEqual({p.name for p in dest.iterdir()}, {"brewcrm.zip", "brewforecast.sqlite3", "manifest.json"})
        old = {p.name: p.read_bytes() for p in dest.iterdir()}
        self.assertNotEqual(self.call().returncode, 0)
        self.assertEqual(old, {p.name: p.read_bytes() for p in dest.iterdir()})
        self.assertEqual((dest / "brewcrm.zip").read_bytes(), (self.source / "brewcrm.zip").read_bytes())

    def test_existing_empty_destination_is_not_overwritten(self):
        dest = self.archive / ("brewstack-" + self.capture)
        dest.mkdir(mode=0o700)
        self.assertNotEqual(self.call().returncode, 0)
        self.assertEqual(list(dest.iterdir()), [])

    def test_corruption_leaves_no_published_bundle(self):
        (self.source / "brewcrm.zip").write_text("broken")
        result = self.call()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.archive.iterdir()), [])
        self.assertNotIn(str(self.source), result.stderr)

    def test_old_snapshot_is_rejected(self):
        p = self.source / "brewcrm.zip"
        os.utime(p, (1, 1))
        self.assertNotEqual(self.call().returncode, 0)
        self.assertEqual(list(self.archive.iterdir()), [])

    def test_sidecars_and_symlinks_rejected(self):
        sidecar = self.source / "brewforecast.sqlite3-wal"
        sidecar.touch()
        self.assertNotEqual(self.call().returncode, 0)
        sidecar.unlink()
        path = self.source / "brewforecast.sqlite3"
        path.rename(self.root / "outside.sqlite")
        path.symlink_to(self.root / "outside.sqlite")
        self.assertNotEqual(self.call().returncode, 0)
        self.assertEqual(list(self.archive.iterdir()), [])

    def test_overlapping_publish_refused(self):
        fd = os.open(self.archive, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertNotEqual(self.call().returncode, 0)
            self.assertEqual(list(self.archive.iterdir()), [])
        finally:
            os.close(fd)


if __name__ == "__main__":
    unittest.main()
