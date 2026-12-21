import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify-migration.py"
SPEC = importlib.util.spec_from_file_location("migration_verifier", SCRIPT)
migration = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = migration
SPEC.loader.exec_module(migration)
PRIVATE = "do-not-print-the-fixture-secret-99"


class MigrationVerificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.before, self.after = (self.root / f"brewstack-drill-{s}" for s in ("before", "after"))
        self.layout(self.before)
        self.crm_before = self.before / "brewcrm/data.db"
        self.forecast_before = self.before / "brewforecast/brewforecast.sqlite3"
        self.crm_after = self.after / "brewcrm/data.db"
        self.forecast_after = self.after / "brewforecast/brewforecast.sqlite3"
        self.fixture(self.crm_before, migration.CRM, forecast=False)
        self.fixture(self.forecast_before, migration.FORECAST, forecast=True)
        shutil.copytree(self.before, self.after)

    def layout(self, root):
        root.mkdir(mode=0o700)
        for name in ("brewcrm", "brewforecast"):
            (root / name).mkdir(mode=0o700)

    def fixture(self, path, tables, *, forecast):
        with sqlite3.connect(path) as db:
            if forecast:
                db.execute(f"PRAGMA user_version={migration.FORECAST_SCHEMA}")
            for name, table in tables.items():
                cols = table.keys + table.fields
                fields = ",".join(f'"{c}"' for c in cols)
                # Add an out-of-scope column to verify its content is not
                # read as a projection or printed in exception messages.
                db.execute(f'CREATE TABLE "{name}" ({fields}, private_value)')
                values = tuple(f"{PRIVATE}:{c}" if c in table.keys else 0 for c in cols)
                db.execute(f'INSERT INTO "{name}" VALUES ({",".join("?" for _ in range(len(cols)+1))})',
                           values + (PRIVATE,))
        path.chmod(0o600)

    def change(self, path, query, args=()):
        with sqlite3.connect(path) as db:
            db.execute(query, args)

    def run_tool(self, *args, confirm=True):
        command = [sys.executable, str(SCRIPT), *map(str, args or (self.before, self.after))]
        if confirm:
            command += ["--offline-confirmed"]
        run = subprocess.run(command, capture_output=True, text=True, timeout=15)
        self.assertNotIn(PRIVATE, run.stdout + run.stderr)
        self.assertEqual(run.stderr, "")
        return run.returncode, json.loads(run.stdout)

    def test_equal_fixtures_never_write_any_files(self):
        files = [self.crm_before, self.forecast_before, self.crm_after, self.forecast_after]
        before = [(p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) for p in files]
        code, output = self.run_tool()
        self.assertEqual(code, 0)
        self.assertEqual(output["status"], "match")
        self.assertEqual(output["applications"]["brewforecast"]["tables"]["stock_events"]["row_count"], "match")
        self.assertEqual(output["applications"]["brewcrm"]["tables"]["users"]["selected_fields"], "not-checked")
        self.assertEqual(before, [(p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest()) for p in files])
        self.assertTrue(all(len(list(p.parent.iterdir())) == 1 for p in files))

    def test_changed_projection_reports_mismatch_without_showing_amounts_or_ids(self):
        self.change(self.forecast_after, "UPDATE stock_events SET volume_ml=6284614")
        self.change(self.crm_after, "UPDATE wholesale_ledger SET payload=?",
                    (json.dumps({"kind": "collect", "receipt": PRIVATE, "amount_minor": 7478292}),))
        code, output = self.run_tool()
        self.assertEqual(code, 1)
        crm = output["applications"]["brewcrm"]
        forecast = output["applications"]["brewforecast"]
        self.assertEqual(crm["tables"]["wholesale_ledger"]["row_count"], "match")
        self.assertEqual(crm["tables"]["wholesale_ledger"]["selected_fields"], "mismatch")
        self.assertEqual(forecast["tables"]["stock_events"]["selected_fields"], "mismatch")
        # The exact volume and payment never appear, including numeric totals.
        self.assertNotIn("6284614", repr(output))
        self.assertNotIn("7478292", repr(output))

    def test_detects_equal_counts_but_remapped_keys_and_dropped_rows(self):
        self.change(self.crm_after, "UPDATE contacts SET id='changed'")
        self.change(self.forecast_after, "DELETE FROM pos_records")
        code, output = self.run_tool()
        self.assertEqual(code, 1)
        contacts = output["applications"]["brewcrm"]["tables"]["contacts"]
        self.assertEqual(contacts, {"row_count": "match", "stable_keys": "mismatch", "selected_fields": "mismatch"})
        pos = output["applications"]["brewforecast"]["tables"]["pos_records"]
        self.assertEqual(pos["row_count"], "mismatch")

    def test_rejects_missing_sidecar_symlink_hardlink_shared_and_unconfirmed_inputs(self):
        self.assertEqual(self.run_tool(confirm=False)[0], 2)
        self.assertEqual(self.run_tool(self.before, self.before)[0], 2)
        wal = self.forecast_after.with_name(self.forecast_after.name + "-wal")
        wal.touch()
        code, out = self.run_tool()
        self.assertEqual(code, 2)
        self.assertIn("sidecar", out["reason"])
        wal.unlink()
        self.crm_after.unlink()
        self.assertEqual(self.run_tool()[0], 2)
        self.crm_after.symlink_to(self.crm_before)
        self.assertEqual(self.run_tool()[0], 2)
        self.crm_after.unlink()
        os.link(self.crm_before, self.crm_after)
        self.assertEqual(self.run_tool()[0], 2)

    def test_rejects_schema_drift_views_and_corruption(self):
        self.change(self.forecast_after, "PRAGMA user_version=21")
        self.assertEqual(self.run_tool()[0], 2)
        self.change(self.forecast_after, "PRAGMA user_version=20")
        self.change(self.crm_after, "ALTER TABLE contacts ADD COLUMN unexpected TEXT")
        self.assertEqual(self.run_tool()[0], 2)
        self.change(self.crm_after, "DROP TABLE contacts")
        self.change(self.crm_after, "CREATE VIEW contacts AS SELECT 1 AS id")
        self.assertEqual(self.run_tool()[0], 2)
        self.crm_after.write_bytes(b"unusable contents")
        self.assertEqual(self.run_tool()[0], 2)

    def test_rejects_duplicate_keys_and_group_writable_db(self):
        self.change(self.forecast_after,
                    "INSERT INTO sync_state SELECT * FROM sync_state")
        code, result = self.run_tool()
        self.assertEqual(code, 2)
        self.assertIn("key", result["reason"])
        self.crm_after.chmod(0o660)
        self.assertEqual(self.run_tool()[0], 2)


if __name__ == "__main__":
    unittest.main()
