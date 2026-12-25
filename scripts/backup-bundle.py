#!/usr/bin/env python3
"""Seal completed native snapshots, verify them, or stage fixtures for a restore drill."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import zipfile


CRM, FORECAST, MANIFEST = "brewcrm.zip", "brewforecast.sqlite3", "manifest.json"
MAX_MANIFEST_BYTES = 16 * 1024
MAX_ENTRIES = 100_000
CHUNK = 1024 * 1024
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,79}")
SHA256 = re.compile(r"[0-9a-f]{64}")


class BundleError(Exception):
    """A generic diagnostic that is safe to print."""


def fail(message):
    raise BundleError(message)


def private_directory(raw):
    p = Path(raw)
    if not p.is_absolute() or p != p.resolve(strict=True):
        fail("Use a physical absolute directory path without symlinks.")
    st = p.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
        fail("Bundle and drill-parent directories must be operator-owned mode 0700.")
    return p


@contextmanager
def input_file(path):
    with os.fdopen(os.open(path, os.O_NOFOLLOW | os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK), "rb") as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_mode & 0o077:
            fail("Bundle files must be private regular files without hard links.")
        yield stream


def copy_hash(stream, dest, limit):
    digest = hashlib.sha256()
    count = 0
    while True:
        chunk = stream.read(CHUNK)
        if not chunk:
            break
        count += len(chunk)
        if count > limit:
            fail("Snapshot exceeds the configured drill size limit.")
        dest.write(chunk)
        digest.update(chunk)
    return {"size": count, "sha256": digest.hexdigest()}


@contextmanager
def new_file(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "wb") as stream:
        yield stream
        stream.flush()
        os.fsync(stream.fileno())


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sqlite_verify(path, forecast_schema=None):
    with sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            fail("SQLite integrity check failed.")
        if forecast_schema is None:
            required = ("_collections",)
        else:
            schema = db.execute("PRAGMA user_version").fetchone()[0]
            if schema != forecast_schema:
                fail("BrewForecast schema does not match the expected snapshot version.")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                fail("BrewForecast snapshot failed its foreign-key check.")
            required = ("beers", "stock_events")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if not set(required).issubset(tables):
            fail("SQLite snapshot is missing expected application tables.")


def crm_entries(archive, limit):
    entries = archive.infolist()
    if len(entries) > MAX_ENTRIES or sum(z.file_size for z in entries) > limit:
        fail("BrewCRM snapshot exceeds the configured entry or unpacked size limit.")
    paths = {}
    for entry in entries:
        name = entry.orig_filename
        isdir = entry.is_dir()
        clean = name[:-1] if isdir else name
        parts = PurePosixPath(clean).parts
        mode = stat.S_IFMT(entry.external_attr >> 16) if entry.create_system == 3 else 0
        if (not parts or clean != "/".join(parts) or any(x in (".", "..", "/") for x in parts)
                or not all(ch.isprintable() for ch in clean) or any(ch in clean for ch in ("\\", ":"))
                or mode not in (0, stat.S_IFDIR if isdir else stat.S_IFREG)
                or entry.flag_bits & 1):
            fail("BrewCRM snapshot contains an unsafe, non-regular, or encrypted ZIP member.")
        kinds = [(tuple(x.casefold() for x in parts[:i]), parts[:i], True)
                 for i in range(1, len(parts))]
        kinds.append((tuple(x.casefold() for x in parts), parts, isdir))
        for key, original, directory in kinds:
            existing = paths.get(key)
            if existing is not None and (existing[:2] != (original, directory) or
                                         (key == kinds[-1][0] and existing[2])):
                fail("BrewCRM snapshot contains duplicate, colliding, or conflicting ZIP members.")
            paths[key] = (original, directory, (existing[2] if existing else False) or key == kinds[-1][0])
        if len(parts) == 1 and parts[0].casefold() in ("data.db-wal", "data.db-shm", "data.db-journal"):
            fail("BrewCRM snapshot must contain a portable data.db, not live database sidecars.")
        yield entry, parts
    rootdb = paths.get(("data.db",))
    if rootdb != (("data.db",), False, True):
        fail("BrewCRM snapshot is missing its root data.db.")


def unpack_crm(zip_path, target, limit):
    target.mkdir(mode=0o700)
    with zipfile.ZipFile(zip_path) as archive:
        entries = list(crm_entries(archive, limit))
        for entry, parts in entries:
            destination = target.joinpath(*parts)
            if entry.is_dir():
                destination.mkdir(parents=True, exist_ok=True, mode=0o700)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with archive.open(entry) as source, new_file(destination) as output:
                result = copy_hash(source, output, entry.file_size)
                if result["size"] != entry.file_size:
                    fail("BrewCRM member size mismatch.")
    sqlite_verify(target / "data.db")


def stage(work, bundle, schema, limit, expected=None):
    # Copy from opened handles once into a private fixture, then inspect only
    # those copies. An optional manifest detects changed or mixed artifacts.
    actual = {}
    staging = work / ".snapshots"
    staging.mkdir(mode=0o700)
    for filename in (CRM, FORECAST):
        if filename == FORECAST:
            (work / "brewforecast").mkdir(mode=0o700)
            target = work / "brewforecast" / FORECAST
        else:
            target = staging / CRM
        with input_file(bundle / filename) as source, new_file(target) as dest:
            actual[filename] = copy_hash(source, dest, limit)
        if expected is not None and actual[filename] != expected[filename]:
            fail("Bundle artifact does not match its recorded size and checksum.")
    sqlite_verify(work / "brewforecast" / FORECAST, schema)
    unpack_crm(staging / CRM, work / "brewcrm", limit)
    shutil.rmtree(staging)
    return actual


def version_arg(raw):
    if not VERSION.fullmatch(raw):
        raise argparse.ArgumentTypeError("invalid version identifier")
    return raw


def positive(value):
    try:
        result = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a positive integer") from None
    if not 1 <= result <= 1_000_000:
        raise argparse.ArgumentTypeError("expected a positive integer no greater than 1000000")
    return result


def read_manifest(bundle):
    with input_file(bundle / MANIFEST) as source:
        payload = source.read(MAX_MANIFEST_BYTES + 1)
    if len(payload) > MAX_MANIFEST_BYTES:
        fail("Bundle manifest is too large.")
    info = json.loads(payload)
    if (not isinstance(info, dict) or set(info) != {"format", "created_utc", "crm_version",
                                                    "forecast_version", "forecast_schema", "files"}
            or type(info["format"]) is not int or info["format"] != 1
            or not isinstance(info["created_utc"], str)
            or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", info["created_utc"])
            or type(info["forecast_schema"]) is not int or info["forecast_schema"] < 1
            or not all(isinstance(info[n], str) and VERSION.fullmatch(info[n])
                       for n in ("crm_version", "forecast_version"))
            or not isinstance(info["files"], dict) or set(info["files"]) != {CRM, FORECAST}):
        fail("Invalid bundle manifest.")
    for entry in info["files"].values():
        if (not isinstance(entry, dict) or set(entry) != {"size", "sha256"}
                or type(entry["size"]) is not int or entry["size"] <= 0
                or not isinstance(entry["sha256"], str) or not SHA256.fullmatch(entry["sha256"])):
            fail("Invalid bundle artifact entry.")
    return info


def seal(ns, bundle):
    if os.path.lexists(bundle / MANIFEST):
        fail("This bundle is already sealed; use a new snapshot directory.")
    with tempfile.TemporaryDirectory(prefix=".brewstack-check-", dir=bundle) as tmp:
        work = Path(tmp)
        files = stage(work, bundle, ns.forecast_schema, ns.max_mib * CHUNK)
        meta = {"format": 1, "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "crm_version": ns.crm_version, "forecast_version": ns.forecast_version,
                "forecast_schema": ns.forecast_schema, "files": files}
        generated = work / MANIFEST
        with new_file(generated) as output:
            output.write((json.dumps(meta, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        os.link(generated, bundle / MANIFEST, follow_symlinks=False)
        sync_dir(bundle)


def verified_stage(ns, bundle, work):
    info = read_manifest(bundle)
    if (info["crm_version"], info["forecast_version"], info["forecast_schema"]) != (
            ns.crm_version, ns.forecast_version, ns.forecast_schema):
        fail("The bundle versions or schema do not match the operator's requested versions.")
    stage(work, bundle, info["forecast_schema"], ns.max_mib * CHUNK, info["files"])


def verify(ns, bundle):
    # A read-only archive is a supported input; only scratch is writable.
    scratch = (private_directory(ns.scratch_dir) if getattr(ns, "scratch_dir", None)
               else Path(tempfile.gettempdir()).resolve())
    if scratch.is_relative_to(bundle):
        fail("Verification scratch must be outside the bundle.")
    with tempfile.TemporaryDirectory(prefix=".brewstack-check-", dir=scratch) as tmp:
        verified_stage(ns, bundle, Path(tmp))


def drill(ns, bundle):
    target = Path(ns.target)
    if not target.is_absolute() or not re.fullmatch(r"brewstack-drill-[A-Za-z0-9][A-Za-z0-9._-]{0,79}", target.name):
        fail("Drill target must be absolute and named brewstack-drill-SUFFIX.")
    parent = private_directory(str(target.parent))
    if parent.is_relative_to(bundle) or bundle.is_relative_to(target):
        fail("Drill output must be separate from the bundle.")
    # Never restore in place: claim a new destination before writing any data.
    target.mkdir(mode=0o700)
    try:
        verified_stage(ns, bundle, target)
        sync_dir(parent)
    except BaseException:
        shutil.rmtree(target)
        raise


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(required=True)
    for name, handler in (("seal", seal), ("verify", verify), ("restore-drill", drill)):
        cmd = sub.add_parser(name)
        cmd.add_argument("bundle", help="operator-owned mode 0700 directory of completed snapshots")
        cmd.add_argument("--crm-version", type=version_arg, required=True)
        cmd.add_argument("--forecast-version", type=version_arg, required=True)
        cmd.add_argument("--forecast-schema", type=positive, required=True)
        cmd.add_argument("--max-mib", type=positive, default=4096,
                         help="upper bound per source file and unpacked CRM snapshot")
        if name == "verify":
            cmd.add_argument("--scratch-dir", help="private physical directory outside the bundle")
        if name == "restore-drill":
            cmd.add_argument("target", metavar="ABSOLUTE_DRILL_PATH",
                             help="new path named brewstack-drill-* in a separate private directory")
        cmd.set_defaults(handler=handler)
    return p


def main(argv=None):
    ns = parser().parse_args(argv)
    try:
        bundle = private_directory(ns.bundle)
        ns.handler(ns, bundle)
    except BundleError as exc:
        print(f"Backup bundle rejected: {exc}", file=sys.stderr)
        return 1
    except FileExistsError:
        print("Backup bundle rejected: no existing file or directory was replaced.", file=sys.stderr)
        return 1
    except (ValueError, OSError, RuntimeError, sqlite3.Error, zipfile.BadZipFile):
        print("Backup bundle failed: check paths, permissions, free space, and native archive integrity.", file=sys.stderr)
        return 1
    print("Backup bundle operation succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
