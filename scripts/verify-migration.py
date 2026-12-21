#!/usr/bin/env python3
"""Compare two private, stopped BrewStack restore drills without exporting data."""

from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
from dataclasses import dataclass
import json
from itertools import zip_longest
import os
from pathlib import Path
import re
import sqlite3
import stat


DRILL = re.compile(r"brewstack-drill-[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
FORECAST_SCHEMA = 20
SIDECARS = ("-wal", "-shm", "-journal")
MISSING = object()


@dataclass(frozen=True)
class Projection:
    keys: tuple[str, ...]
    fields: tuple[str, ...] = ()


CRM = {
    "_collections": Projection(("id",), ("name",)),
    "users": Projection(("id",)),
    "accounts": Projection(("id",), ("type", "pos_customer_id", "order_count", "order_total")),
    "contacts": Projection(("id",), ("account", "is_primary")),
    "deals": Projection(("id",), ("account", "stage", "est_liters_month", "value", "currency", "package_estimate")),
    "touches": Projection(("id",), ("account", "deal", "type", "source", "external_id", "occurred_at", "amount", "pos_lines")),
    "leads": Projection(("id",), ("status", "account")),
    "products": Projection(("id",), ("variant_key", "pack", "origin_kind", "active", "crc_minor", "usd_minor")),
    "product_events": Projection(("id",), ("product", "account", "kind", "pack", "currency", "quantity", "total_minor")),
    "wholesale_ledger": Projection(("id",), ("quote", "event_key", "sequence", "payload")),
    "variant_history": Projection(("id",)),
    "opportunity_events": Projection(("id",)),
    # IDs and storage keys only. Never fetch credentials, token/encryption
    # values, passwords, email addresses, customer notes, or auth settings.
    "kv": Projection(("id",), ("key",)),
}
FORECAST = {
    "beers": Projection(("id",), ("name", "keg_ml", "active", "batch_yield_ml", "supply_type", "draft_enabled",
                                   "can_enabled", "can_inventory_mode", "can_ml")),
    "product_mappings": Projection(("variant_id",), ("beer_id", "serving_ml", "channel")),
    "stock_events": Projection(("id",), ("event_key", "beer_id", "stock_type", "occurred_at", "kind", "volume_ml",
                                          "revision", "deleted_at", "original_quantity", "original_unit")),
    "stock_event_audit": Projection(("id",), ("event_id", "action", "changed_at")),
    "monthly_sales": Projection(("month",), ("taproom_pints", "distribution_kegs", "distribution_cans",
                                                "pint_ml", "keg_ml", "can_ml")),
    "pos_month_verification": Projection(("month",), ("fingerprint", "verified_at")),
    "packaging_settings": Projection(("effective_month",), ("pint_ml", "keg_ml", "can_ml")),
    "forecast_settings": Projection(("id",), ("include_keg_distribution",)),
    "equipment": Projection(("id",), ("kind", "capacity_ml", "active")),
    "batches": Projection(("id",), ("beer_id", "batch_key", "brew_date", "ready_date", "transfer_date",
                                    "draft_ml", "can_ml", "status", "brewhouse_id", "fermenter_id", "brite_id")),
    "sync_state": Projection(("resource",), ("watermark",)),
    "pos_records": Projection(("resource", "record_id"), ("updated_at",)),
    "mapping_audit": Projection(("id",), ("variant_id", "changed_at")),
    "variant_serving_history": Projection(("variant_id", "effective_date"), ("serving_ml",)),
    "variant_serving_audit": Projection(("id",), ("variant_id", "changed_at")),
    "safety_stock_policies": Projection(("beer_id", "stock_type"), ("policy_json",)),
    "wholesale_reservations": Projection(("event_id",), ("original_json", "event_json")),
}
CRM_COUNTERS = {
    "account-order-counts": "SELECT type, SUM(order_count) FROM accounts GROUP BY type ORDER BY type COLLATE BINARY",
    "deal-stage-counts": "SELECT stage, COUNT(*) FROM deals GROUP BY stage ORDER BY stage COLLATE BINARY",
    "loyverse-order-count": "SELECT COUNT(*) FROM touches WHERE source='loyverse' AND type='order'",
    "product-event-totals": """SELECT kind, pack, currency, SUM(quantity), SUM(total_minor)
                               FROM product_events GROUP BY kind, pack, currency
                               ORDER BY kind COLLATE BINARY, pack COLLATE BINARY, currency COLLATE BINARY""",
    "wholesale-events-count": "SELECT COUNT(*) FROM wholesale_ledger",
}
FORECAST_COUNTERS = {
    "ledger-volume-by-kind": """SELECT stock_type, kind, SUM(volume_ml) FROM stock_events WHERE deleted_at IS NULL
                                 GROUP BY stock_type, kind ORDER BY stock_type COLLATE BINARY, kind COLLATE BINARY""",
    "historical-unit-totals": "SELECT SUM(taproom_pints), SUM(distribution_kegs), SUM(distribution_cans) FROM monthly_sales",
    "production-by-status": """SELECT status, SUM(draft_ml), SUM(can_ml) FROM batches
                                GROUP BY status ORDER BY status COLLATE BINARY""",
    "reservation-count": "SELECT COUNT(*) FROM wholesale_reservations",
}


class Refused(Exception):
    """Fixed sanitized input failure; never include path or SQLite errors."""


def safe_root(raw):
    root = Path(raw)
    try:
        info = root.lstat()
        if (not root.is_absolute() or not DRILL.fullmatch(root.name) or root.resolve(strict=True) != root
                or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise Refused("use a private mode-0700 physical restore-drill directory")
    except OSError:
        raise Refused("one or both restore-drill paths are unavailable") from None
    return root


def file_stamp(path):
    for suffix in SIDECARS:
        if os.path.lexists(str(path) + suffix):
            raise Refused("a snapshot contains a SQLite sidecar; create a fresh offline native snapshot")
    try:
        info = path.lstat()
        if (path.resolve(strict=True) != path or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or info.st_mode & 0o077 or not info.st_size):
            raise Refused("snapshot databases must be owner-only regular files without links")
    except OSError:
        raise Refused("a required snapshot database is missing or inaccessible") from None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def database(path, stack):
    db = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)))
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA temp_store=MEMORY")
    return db


def quoted(identifier):
    # Names here come strictly from checked-in allowlists, never DB or caller.
    return '"' + identifier + '"'


def verify_table_objects(db, tables):
    ordinary = {row[1] for row in db.execute("PRAGMA main.table_list")
                if row[0] == "main" and row[2] == "table"}
    if not tables.keys() <= ordinary:
        raise Refused("unsupported snapshot schema: required ordinary tables are missing")


def table_schema(db, table, spec):
    rows = db.execute("PRAGMA main.table_xinfo(" + quoted(table) + ")").fetchall()
    columns = {row[1] for row in rows if not row[6]}
    if not set(spec.keys + spec.fields) <= columns:
        raise Refused("unsupported snapshot schema: a required projection column is missing")
    return [tuple(row[1:]) for row in rows]


def count(db, table):
    return db.execute("SELECT COUNT(*) FROM main." + quoted(table)).fetchone()[0]


def rows_for(db, table, spec, keys_only=False):
    columns = spec.keys if keys_only else spec.keys + spec.fields
    select = ", ".join(map(quoted, columns))
    order = ", ".join(quoted(k) + " COLLATE BINARY" for k in spec.keys)
    return db.execute("SELECT " + select + " FROM main." + quoted(table) + " ORDER BY " + order)


def same_rows(before_rows, after_rows, *, key_width=0):
    seen = [MISSING, MISSING]
    equal = True
    for a, b in zip_longest(before_rows, after_rows, fillvalue=MISSING):
        if key_width:
            for idx, row in enumerate((a, b)):
                if row is MISSING:
                    continue
                key = row[:key_width]
                if any(type(col) not in (str, int) or col == "" for col in key) or key == seen[idx]:
                    raise Refused("snapshot contains a missing, invalid, or repeated stable key")
                seen[idx] = key
        if a is MISSING or b is MISSING or a != b or tuple(map(type, a)) != tuple(map(type, b)):
            equal = False
    return equal


def status(success):
    return "match" if success else "mismatch"


def compare_app(before, after, tables, counters, *, forecast=False):
    for db in (before, after):
        if db.execute("PRAGMA integrity_check(1)").fetchall() != [("ok",)]:
            raise Refused("a snapshot failed SQLite integrity verification")
        verify_table_objects(db, tables)
        if forecast and db.execute("PRAGMA foreign_key_check").fetchone():
            raise Refused("a BrewForecast snapshot failed foreign-key verification")
    before_ver, after_ver = (db.execute("PRAGMA user_version").fetchone()[0] for db in (before, after))
    if before_ver != after_ver or (forecast and before_ver != FORECAST_SCHEMA):
        raise Refused("snapshots do not share a supported SQLite schema version")
    report = {"tables": {}, "business_counters": {}}
    for table, spec in tables.items():
        if table_schema(before, table, spec) != table_schema(after, table, spec):
            raise Refused("snapshots have different table schemas; validate an application upgrade separately")
        row_count = count(before, table) == count(after, table)
        keys = same_rows(rows_for(before, table, spec, True), rows_for(after, table, spec, True),
                         key_width=len(spec.keys))
        # A projection cannot match if a row was added, removed, or rekeyed.
        projection = keys and same_rows(rows_for(before, table, spec), rows_for(after, table, spec))
        report["tables"][table] = {
            "row_count": status(row_count),
            "stable_keys": status(keys),
            "selected_fields": status(projection) if spec.fields else "not-checked",
        }
    for name, query in counters.items():
        report["business_counters"][name] = status(same_rows(before.execute(query), after.execute(query)))
    return report


def unchanged(report):
    return all(
        value != "mismatch"
        for app in report.values()
        for value in [
            *app["business_counters"].values(),
            *(v for entry in app["tables"].values() for v in entry.values()),
        ]
    )


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. Run with --help.\n")


def main(argv=None):
    parser = SafeParser(description=__doc__)
    parser.add_argument("reference", help="absolute path to a new private reference restore drill")
    parser.add_argument("candidate", help="absolute path to a separate private migration/recovery drill")
    parser.add_argument("--offline-confirmed", action="store_true", help="both isolated fixtures are stopped")
    ns = parser.parse_args(argv)
    try:
        if not ns.offline_confirmed:
            raise Refused("explicitly confirm both isolated fixtures are stopped")
        before, after = map(safe_root, (ns.reference, ns.candidate))
        if os.path.samefile(before, after) or before in after.parents or after in before.parents:
            raise Refused("reference and candidate must be separate restore drills")
        endpoints = ("brewcrm/data.db", "brewforecast/brewforecast.sqlite3")
        paths = [before / rel for rel in endpoints] + [after / rel for rel in endpoints]
        stamps = list(map(file_stamp, paths))
        if len({stamp[:2] for stamp in stamps}) != 4:
            raise Refused("reference and candidate databases must not alias")
        with ExitStack() as stack:
            old_crm, old_forecast, new_crm, new_forecast = (database(p, stack) for p in paths)
            reports = {
                "brewcrm": compare_app(old_crm, new_crm, CRM, CRM_COUNTERS),
                "brewforecast": compare_app(old_forecast, new_forecast, FORECAST, FORECAST_COUNTERS, forecast=True),
            }
        if stamps != list(map(file_stamp, paths)):
            raise Refused("a snapshot changed during comparison")
    except Refused as err:
        print(json.dumps({"format": 1, "status": "unverified", "reason": str(err)}))
        return 2
    except (OSError, RuntimeError, OverflowError, ValueError, sqlite3.Error):
        print(json.dumps({"format": 1, "status": "unverified",
                          "reason": "snapshot data or schema could not be verified"}))
        return 2
    matched = unchanged(reports)
    print(json.dumps({"format": 1, "status": status(matched), "applications": reports}, indent=2))
    return 0 if matched else 1


if __name__ == "__main__":
    raise SystemExit(main())
