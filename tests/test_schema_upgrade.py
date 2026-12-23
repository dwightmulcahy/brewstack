from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

INTEGRATION = Path(__file__).parents[1] / "tests" / "integration"
sys.path.insert(0, str(INTEGRATION))
import schema_upgrade as schema


class SchemaChecks(unittest.TestCase):
    def test_crm_receipt_index_requires_expected_version(self):
        with tempfile.TemporaryDirectory() as temp:
            dbpath = Path(temp) / "record.db"
            with sqlite3.connect(dbpath) as db:
                db.execute("CREATE TABLE touches(source TEXT, type TEXT, occurred_at TEXT, id TEXT)")
            schema.crm_index(dbpath, False)
            with self.assertRaises(schema.native.FixtureFailure):
                schema.crm_index(dbpath, True)
            with sqlite3.connect(dbpath) as db:
                db.execute("CREATE INDEX idx_touch_sales_date ON touches(source,type,occurred_at DESC,id)")
            schema.crm_index(dbpath, True)
            with self.assertRaises(schema.native.FixtureFailure):
                schema.crm_index(dbpath, False)

    def test_forecast_rejects_missing_tables_and_changed_stock(self):
        with tempfile.TemporaryDirectory() as temp:
            dbpath = Path(temp) / "forecast.sqlite3"
            with sqlite3.connect(dbpath) as db:
                db.executescript("""PRAGMA user_version=16;
                    CREATE TABLE beers(id INTEGER PRIMARY KEY,name TEXT);
                    CREATE TABLE stock_events(event_key TEXT, beer_id INTEGER REFERENCES beers(id),volume_ml INTEGER);
                    INSERT INTO beers VALUES(1,'Disposable Forecast Fixture');
                    INSERT INTO stock_events VALUES('fixture-stock',1,19550);
                """)
            schema.forecast_state(dbpath, 16)
            with sqlite3.connect(dbpath) as db:
                db.execute("PRAGMA user_version=20")
            with self.assertRaises(schema.native.FixtureFailure):
                schema.forecast_state(dbpath, 20)
            with sqlite3.connect(dbpath) as db:
                for table in schema.NEW_FORECAST_TABLES:
                    db.execute(f"CREATE TABLE {table}(id INTEGER)")
            schema.forecast_state(dbpath, 20)
            with sqlite3.connect(dbpath) as db:
                db.execute("UPDATE stock_events SET volume_ml=1")
            with self.assertRaises(schema.native.FixtureFailure):
                schema.forecast_state(dbpath, 20)

    def test_archive_mutation_detected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            member = root / "fixture"
            member.write_bytes(b"old")
            original = schema.bundle_hashes(root)
            member.write_bytes(b"new")
            self.assertNotEqual(schema.bundle_hashes(root), original)

    def test_extract_rejects_wrong_provenance_before_creating(self):
        pin, revision = schema.IMAGES["crm-old"]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "payload"
            responses = [None, '[{"Os":"linux","Architecture":"arm64","Config":{"Labels":{"org.opencontainers.image.revision":"' + revision + '"}}}]']
            with patch.object(schema, "docker", side_effect=responses) as docker:
                with self.assertRaises(schema.native.FixtureFailure):
                    schema.extract("crm-old", path, "amd64")
                self.assertEqual(docker.call_count, 2)
                self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
