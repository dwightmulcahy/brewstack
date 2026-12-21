#!/usr/bin/env python3
"""Plan UTC BrewStack backup retention after verifying approved native bundles. No deletion."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import runpy
import sqlite3
import stat
import tempfile
import zipfile


NAME = re.compile(r"brewstack-([0-9]{8}T[0-9]{6}Z)")
TIME = "%Y-%m-%dT%H:%M:%SZ"
FILES = ("brewcrm.zip", "brewforecast.sqlite3", "manifest.json")
MAX_BUNDLES = 1500
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,79}")


class Blocked(Exception):
    """A fixed reason safe for a diagnostic report."""


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. Run with --help for allowed options.\n")


def uint(raw, min_value, max_value):
    if not re.fullmatch(r"[0-9]{1,6}", raw) or not min_value <= int(raw) <= max_value:
        raise argparse.ArgumentTypeError("integer out of supported range")
    return int(raw)


def exact_time(raw, pattern):
    value = datetime.strptime(raw, pattern).replace(tzinfo=timezone.utc)
    # strptime accepts less than full numerical precision in some fields.
    if value.strftime(pattern) != raw:
        raise ValueError("noncanonical UTC time")
    return value


def name_time(name):
    match = NAME.fullmatch(name)
    if not match:
        raise ValueError("invalid bundle name")
    return exact_time(match[1], "%Y%m%dT%H%M%SZ")


def safe_dir(path, *, private):
    if not path.is_absolute() or path != path.resolve(strict=True):
        raise Blocked("a directory path is not physical and absolute")
    st = path.lstat()
    if (not stat.S_ISDIR(st.st_mode) or
            (private and (st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700))):
        raise Blocked("the archive and managed bundle directories must be private and operator-owned")
    return st


def stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def bundle_stamp(bundle):
    directory = safe_dir(bundle, private=True)
    if {entry.name for entry in bundle.iterdir()} != set(FILES):
        raise Blocked("bundle is incomplete or contains unrecognized files")
    identifiers = []
    for name in FILES:
        info = (bundle / name).lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or info.st_mode & 0o077 or not info.st_size):
            raise Blocked("bundle artifacts must be owner-only, nonempty regular files without links")
        identifiers.append(stamp(info))
    return tuple([stamp(directory), *identifiers])


def load_pins(rows):
    pins = set()
    for crm, forecast, raw_schema in rows:
        if not VERSION.fullmatch(crm) or not VERSION.fullmatch(forecast):
            raise Blocked("invalid approved version pin")
        try:
            schema = uint(raw_schema, 1, 1_000_000)
        except argparse.ArgumentTypeError:
            raise Blocked("invalid approved schema pin") from None
        pins.add((crm, forecast, schema))
    return pins


def verify_bundles(root, scratch, ns, as_of, pins):
    # The sibling bundle helper already owns archive integrity, ZIP safety,
    # and native SQLite checks. Stage in private scratch, not in the archive.
    impl = runpy.run_path(str(Path(__file__).resolve().with_name("backup-bundle.py")))
    invalid = (impl["BundleError"], OSError, ValueError, RuntimeError, sqlite3.Error, zipfile.BadZipFile)
    archive_stamp = stamp(safe_dir(root, private=True))
    completed, identified, unverified = [], set(), Counter()
    ignored = 0
    scanned = 0
    for bundle in sorted(root.iterdir()):
        if not bundle.name.startswith("brewstack-"):
            ignored += 1
            continue
        scanned += 1
        if scanned > MAX_BUNDLES:
            raise Blocked("managed bundle count exceeds the scan limit")
        try:
            capture_start = name_time(bundle.name)
            if capture_start > as_of:
                raise Blocked("bundle name is future dated")
            original = bundle_stamp(bundle)
            if original[0][:2] in identified:
                raise Blocked("bundle directory aliases another managed bundle")
            identified.add(original[0][:2])
            try:
                meta = impl["read_manifest"](bundle)
                created = exact_time(meta["created_utc"], TIME)
            except invalid:
                raise Blocked("bundle manifest could not be verified") from None
            if not capture_start <= created <= as_of:
                raise Blocked("bundle seal timestamp is outside its capture window")
            pin = meta["crm_version"], meta["forecast_version"], meta["forecast_schema"]
            if pin not in pins:
                raise Blocked("bundle versions and schema are not explicitly approved")
            if any(m["size"] > ns.max_mib * impl["CHUNK"] for m in meta["files"].values()):
                raise Blocked("bundle exceeds configured verification size limit")
            try:
                with tempfile.TemporaryDirectory(prefix="brewstack-retention-", dir=scratch) as work:
                    impl["stage"](Path(work), bundle, pin[2], ns.max_mib * impl["CHUNK"], meta["files"])
            except invalid:
                raise Blocked("bundle failed native integrity verification") from None
            if original != bundle_stamp(bundle):
                raise Blocked("bundle changed while being verified")
            completed.append((bundle.name, created, original))
        except Blocked as error:
            unverified[str(error)] += 1
        except invalid:
            unverified["bundle path or artifacts were unavailable"] += 1
    if stamp(safe_dir(root, private=True)) != archive_stamp:
        raise Blocked("backup archive changed during planning")
    # Refuse to emit a plan if a bundle changed after its turn in the scan.
    for name, _, original in completed:
        if original != bundle_stamp(root / name):
            raise Blocked("backup archive changed during planning")
    return completed, ignored, unverified


def period_keys(when: datetime, today: date, ns) -> list[tuple[str, object]]:
    day = when.date()
    week = day - timedelta(days=day.weekday())
    current_week = today - timedelta(days=today.weekday())
    month = day.year * 12 + day.month
    current_month = today.year * 12 + today.month
    keys = []
    if (today - day).days < ns.daily:
        keys.append(("daily", day))
    if (current_week - week).days // 7 < ns.weekly:
        keys.append(("weekly", week))
    if current_month - month < ns.monthly:
        keys.append(("monthly", month))
    return keys


def retention(completed, ns, as_of, holds):
    seen = set()
    keep, review = [], []
    # Newest seal wins. Timestamp-coded folder breaks a tie deterministically.
    ordered = sorted(completed, key=lambda row: (row[1], row[0]), reverse=True)
    for idx, (name, created, _) in enumerate(ordered):
        reasons = []
        if name in holds:
            reasons.append("operator-hold")
        if idx < ns.minimum_copies:
            reasons.append("minimum-copies")
        if as_of - created < timedelta(days=ns.minimum_days):
            reasons.append("minimum-age")
        for period in period_keys(created, as_of.date(), ns):
            if period not in seen:
                seen.add(period)
                reasons.append(period[0])
        if reasons:
            keep.append({"bundle": name, "reasons": reasons})
        else:
            review.append(name)
    return keep, review


def parse(argv):
    parser = SafeParser(description=__doc__)
    parser.add_argument("archive", help="physical private directory containing completed bundles")
    parser.add_argument("--allow-version", required=True, nargs=3, action="append",
                        metavar=("CRM_VERSION", "FORECAST_VERSION", "SCHEMA"),
                        help="approved tuple from deployment records; repeat for historical versions")
    parser.add_argument("--hold", default=[], action="append", metavar="BUNDLE",
                        help="keep this verified bundle regardless of age; repeat")
    parser.add_argument("--daily", type=lambda raw: uint(raw, 0, 3660), default=14)
    parser.add_argument("--weekly", type=lambda raw: uint(raw, 0, 520), default=8)
    parser.add_argument("--monthly", type=lambda raw: uint(raw, 0, 1200), default=12)
    parser.add_argument("--minimum-days", type=lambda raw: uint(raw, 1, 3660), default=7)
    parser.add_argument("--minimum-copies", type=lambda raw: uint(raw, 2, 1500), default=2)
    parser.add_argument("--max-mib", type=lambda raw: uint(raw, 1, 1_000_000), default=4096)
    parser.add_argument("--scratch-dir", help="physical private directory outside the archive for staging")
    parser.add_argument("--as-of", metavar="UTC", help="optional fixed UTC planning time, e.g. 2026-12-21T23:59:59Z")
    return parser.parse_args(argv)


def result(status, **fields):
    print(json.dumps({"format": 1, "mode": "dry-run", "status": status, **fields}, indent=2))


def main(argv=None):
    ns = parse(argv)
    try:
        walltime = datetime.now(timezone.utc)
        if ns.as_of:
            try:
                now = exact_time(ns.as_of, TIME)
            except ValueError:
                raise Blocked("invalid planning time") from None
            if now > walltime:
                raise Blocked("planning time may not be in the future")
        else:
            now = walltime
        pins = load_pins(ns.allow_version)
        try:
            for hold in ns.hold:
                name_time(hold)
            holds = set(ns.hold)
        except ValueError:
            raise Blocked("invalid operator hold name") from None
        root = Path(ns.archive)
        safe_dir(root, private=True)
        scratch = Path(ns.scratch_dir) if ns.scratch_dir is not None else Path(tempfile.gettempdir()).resolve()
        safe_dir(scratch, private=ns.scratch_dir is not None)
        if scratch.is_relative_to(root):
            raise Blocked("verification scratch directory must be outside the backup archive")
        candidates, ignored, unverified = verify_bundles(root, scratch, ns, now, pins)
        if not holds <= {name for name, _, _ in candidates}:
            unverified["one or more holds do not identify verified bundles"] += 1
        if not candidates:
            unverified["no complete verified bundles found"] += 1
        if unverified:
            result("blocked", verified_bundle_count=len(candidates), ignored_entry_count=ignored,
                   issues=dict(unverified), review_only=[])
            return 2
        keep, review = retention(candidates, ns, now, holds)
        result("planned", computed_at_utc=now.strftime(TIME), ignored_entry_count=ignored,
               keep=keep, review_only=review)
    except Blocked as error:
        result("blocked", reason=str(error), review_only=[])
        return 2
    except (OSError, ValueError, RuntimeError, OverflowError):
        result("blocked", reason="archive or verification tools were unavailable", review_only=[])
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
