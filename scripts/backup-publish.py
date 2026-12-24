#!/usr/bin/env python3
"""Publish two completed native snapshots together, after validation, without overwrite."""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import runpy
import sqlite3
import sys
import tempfile
import zipfile

BUNDLE = runpy.run_path(str(Path(__file__).with_name("backup-bundle.py")))
NAME_FORMAT = "%Y%m%dT%H%M%SZ"


class Reject(Exception):
    pass


def captured_at(raw):
    value = datetime.strptime(raw, NAME_FORMAT).replace(tzinfo=timezone.utc)
    if value.strftime(NAME_FORMAT) != raw:
        raise ValueError("invalid capture")
    return value


def stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def copy_native(source, target, started, now, limit):
    # Require an explicitly exported, completed file from this capture window.
    # A canonical name and mtime are guards, not proof of native provenance.
    if source != source.resolve(strict=True):
        raise Reject("Snapshot path is not physical.")
    if any(os.path.lexists(str(source) + suffix) for suffix in ("-wal", "-shm", "-journal")):
        raise Reject("Snapshot has SQLite sidecars.")
    with BUNDLE["input_file"](source) as inp:
        before = os.fstat(inp.fileno())
        if (before.st_uid != os.geteuid() or not before.st_size
                or not started.timestamp() <= before.st_mtime <= now.timestamp()):
            raise Reject("Snapshot is not private, complete or fresh for this capture.")
        with BUNDLE["new_file"](target) as out:
            copied = BUNDLE["copy_hash"](inp, out, limit)
        if copied["size"] != before.st_size or stamp(before) != stamp(os.fstat(inp.fileno())):
            raise Reject("Snapshot changed during copy.")
        if stamp(before) != stamp(source.lstat()):
            raise Reject("Snapshot was replaced during copy.")
        if any(os.path.lexists(str(source) + suffix) for suffix in ("-wal", "-shm", "-journal")):
            raise Reject("Snapshot acquired SQLite sidecars.")
    return stamp(before)


def publish_noreplace(dirfd, source, destination):
    # Linux renameat2 is the only publication primitive used; do not fall back
    # to rename(), which may overwrite even an empty destination directory.
    try:
        rename = ctypes.CDLL(None, use_errno=True).renameat2
    except AttributeError:
        raise Reject("Atomic no-replace publication is unavailable.") from None
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(dirfd, os.fsencode(source), dirfd, os.fsencode(destination), 1):
        raise OSError(ctypes.get_errno(), "Atomic no-replace publication failed")


def run(ns):
    archive = BUNDLE["private_directory"](ns.archive)
    source = BUNDLE["private_directory"](ns.source)
    if source.is_relative_to(archive) or archive.is_relative_to(source):
        raise Reject("Capture and archive directories must be separate.")
    started = captured_at(ns.capture_start)
    now = datetime.now(timezone.utc)
    if not 0 <= (now - started).total_seconds() <= ns.max_age_minutes * 60:
        raise Reject("Capture start is outside the allowed window.")
    filename = "brewstack-" + ns.capture_start
    dirfd = os.open(archive, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY | os.O_CLOEXEC)
    try:
        try:
            fcntl.flock(dirfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Reject("Another publication is in progress.") from None
        if os.path.lexists(archive / filename):
            raise Reject("Capture already exists.")
        # Hidden transient directory is outside retention's managed namespace.
        with tempfile.TemporaryDirectory(prefix=".capture-", dir=archive) as temporary:
            stage = Path(temporary) / "bundle"
            stage.mkdir(mode=0o700)
            files = (BUNDLE["CRM"], BUNDLE["FORECAST"])
            stamps = {name: copy_native(source / name, stage / name, started, now,
                                        ns.max_mib * BUNDLE["CHUNK"]) for name in files}
            BUNDLE["seal"](ns, stage)
            BUNDLE["verify"](ns, stage)
            if any(stamp((source / name).lstat()) != stamps[name] for name in files):
                raise Reject("A snapshot changed before publication.")
            if any(os.path.lexists(str(source / name) + suffix) for name in files
                   for suffix in ("-wal", "-shm", "-journal")):
                raise Reject("Snapshot acquired SQLite sidecars before publication.")
            if stamp(os.fstat(dirfd))[:2] != stamp(archive.lstat())[:2]:
                raise Reject("Archive directory changed.")
            BUNDLE["sync_dir"](stage)
            publish_noreplace(dirfd, str(stage.relative_to(archive)), filename)
            os.fsync(dirfd)
    finally:
        os.close(dirfd)


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. Use --help.\n")


def main(argv=None):
    parser = SafeParser(description=__doc__)
    parser.add_argument("source", help="private directory containing only completed native snapshot inputs")
    parser.add_argument("archive", help="separate private archive")
    parser.add_argument("--capture-start", required=True, help="UTC start before both native captures: YYYYMMDDTHHMMSSZ")
    parser.add_argument("--crm-version", required=True, type=BUNDLE["version_arg"])
    parser.add_argument("--forecast-version", required=True, type=BUNDLE["version_arg"])
    parser.add_argument("--forecast-schema", required=True, type=BUNDLE["positive"])
    parser.add_argument("--max-mib", default=4096, type=BUNDLE["positive"])
    parser.add_argument("--max-age-minutes", default=60, type=BUNDLE["positive"])
    ns = parser.parse_args(argv)
    try:
        run(ns)
    except Reject as exc:
        print(f"Backup publication blocked: {exc}", file=sys.stderr)
        return 1
    except (BUNDLE["BundleError"], OSError, ValueError, RuntimeError, sqlite3.Error, zipfile.BadZipFile):
        print("Backup publication failed; inspect capture integrity, permissions and archive state privately.", file=sys.stderr)
        return 1
    print("Verified native backup bundle published.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
