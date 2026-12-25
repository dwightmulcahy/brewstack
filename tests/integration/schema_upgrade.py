#!/usr/bin/env python3
"""Rehearse a real schema upgrade and version-matched rollback on synthetic backups.

Only copies executable/module payloads from the four immutable public app
images. Extraction containers are created without networking and never started.
A separate offline Python-only verifier checks read-only backup mounts.
The fixture runs those native PocketBase binaries on loopback and Forecast's
actual database/backup modules with synthetic data and randomly generated keys.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile

import native_recovery as native

ROOT = Path(__file__).resolve().parents[2]
# Historical references are fixture inputs ONLY, never production candidates.
IMAGES = {
    "crm-old": ("ghcr.io/dwightmulcahy/brewcrm@sha256:65a8946134e8cfbedae040bcda3b82b0667eb9f825a4a4ff45638b97c2ac3ff4", "edf5f8193f050e5b5e9a04722da3e5d264aeab60"),
    "crm-new": ("ghcr.io/dwightmulcahy/brewcrm@sha256:ce140294e8904ebad460265d28cc866e9500c73edecc418da3397bd605aeadec", "9a6d69d9ad055b52f0830f4c9164103cbe0477b5"),
    "forecast-old": ("ghcr.io/dwightmulcahy/brewforecast@sha256:9272c9f1fea26b9b841c34b9b82aeb1f3c89d2f8f3e0bd316cf045ea75c4d610", "cb58dfb199af74166154fa65aa28d2802f769a15"),
    "forecast-new": ("ghcr.io/dwightmulcahy/brewforecast@sha256:d6d97fc5f868d300da79bfa5806623732aaca6f149bbd363f45284d68c598406", "2c8c9a3b00602e45971343f2418855314669171c"),
}
REQUIRE = native.require
INDEX = "idx_touch_sales_date"
NEW_FORECAST_TABLES = {"variant_serving_history", "variant_serving_audit", "safety_stock_policies", "wholesale_reservations"}
SMTP = {"SMTP_HOST": "mail.fixture.invalid", "SMTP_PORT": "587",
        "SMTP_USERNAME": "backup-fixture@example.invalid",
        "SMTP_SENDER_ADDRESS": "backup-fixture@example.invalid"}


def docker(*args, capture=False, timeout=300):
    p = subprocess.run(["docker", *args], stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, text=True, timeout=timeout)
    REQUIRE(p.returncode == 0, f"Disposable Docker {args[0]} failed")
    return p.stdout if capture else None


def extract(name, target, arch):
    pin, revision = IMAGES[name]
    docker("pull", "--platform", "linux/" + arch, pin)
    info, = json.loads(docker("image", "inspect", pin, capture=True))
    REQUIRE((info["Os"], info["Architecture"]) == ("linux", arch)
            and info["Config"]["Labels"]["org.opencontainers.image.revision"] == revision,
            "Image architecture or provenance mismatch")
    target.mkdir(mode=0o700)
    # No start, no mounts, no access to the user's Docker state or production databases.
    cid = docker("create", "--network", "none", "--entrypoint", "/not-executed", pin, capture=True).strip()
    REQUIRE(re.fullmatch(r"[0-9a-f]{64}", cid), "Invalid disposable container id")
    try:
        files = ("pocketbase", "pb_hooks", "pb_migrations", "pb_public", "build.json") if name.startswith("crm-") else ("brewforecast",)
        for file in files:
            docker("cp", f"{cid}:/app/{file}", str(target / file))
    finally:
        docker("rm", "-v", cid)
    if name.startswith("crm-"):
        (target / "pocketbase").chmod(0o700)
        p = subprocess.run([str(target / "pocketbase"), "--version"], capture_output=True, text=True, timeout=5)
        REQUIRE(p.returncode == 0 and p.stdout.strip().endswith(" version 0.43.1"), "Unexpected PocketBase fixture version")


def read_database(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def crm_index(path, expected):
    with closing(read_database(path)) as db:
        REQUIRE(db.execute("PRAGMA integrity_check").fetchone() == ("ok",), "CRM database integrity check failed")
        actual = db.execute("SELECT tbl_name FROM sqlite_master WHERE type='index' AND name=?", (INDEX,)).fetchall()
        REQUIRE(actual == ([("touches",)] if expected else []), "CRM receipt index migration state differs")


def forecast_state(path, schema):
    with closing(read_database(path)) as db:
        REQUIRE(db.execute("PRAGMA user_version").fetchone() == (schema,), "Unexpected Forecast schema")
        REQUIRE(db.execute("PRAGMA integrity_check").fetchone() == ("ok",), "Forecast database integrity check failed")
        REQUIRE(not db.execute("PRAGMA foreign_key_check").fetchall(), "Forecast foreign key check failed")
        REQUIRE(db.execute("SELECT event_key,name,volume_ml FROM stock_events JOIN beers ON beer_id=beers.id").fetchall()
                == [("fixture-stock", "Disposable Forecast Fixture", 19550)], "Forecast stock history changed")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        REQUIRE((tables & NEW_FORECAST_TABLES) == (NEW_FORECAST_TABLES if schema == 20 else set()),
                "Forecast migration table set does not match schema")


def bundle_hashes(bundle):
    hashes = {}
    for p in sorted(bundle.iterdir()):
        if p.is_file():
            with p.open("rb") as stream:
                hashes[p.name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return hashes


def verify_crm(instance, path, record, migrated):
    with instance.serve(path) as base:
        token = instance.login(base)
        result = instance.request(base, "GET", "/api/collections/accounts/records/" + record, token=token)
        REQUIRE(result.get("id") == record and result.get("name") == "Disposable Brewery Fixture",
                "CRM account did not survive restore")
        # The restore instances have no SMTP configuration in their environment.
        # This reads the persisted encrypted settings, not freshly provisioned values.
        settings = instance.request(base, "GET", "/api/settings", token=instance.login(base, superuser=True))
        REQUIRE(settings["smtp"]["enabled"] and settings["smtp"]["host"] == SMTP["SMTP_HOST"]
                and settings["meta"]["senderAddress"] == SMTP["SMTP_SENDER_ADDRESS"],
                "Persisted CRM settings did not survive encrypted restore")
    REQUIRE((path / "storage" / "fixture" / "upload.txt").read_text() == "Disposable upload fixture",
            "CRM fixture upload was lost")
    crm_index(path / "data.db", migrated)


def forecast_upgrade(source, dbpath, root):
    env = {"PATH": os.defpath, "HOME": str(root), "TZ": "UTC", "PYTHONDONTWRITEBYTECODE": "1"}
    native.run([sys.executable, "-c",
                "from brewforecast.db import initialize;import sys;initialize(sys.argv[1])",
                str(dbpath)], cwd=source, env=env, reason="Forecast schema migration failed")
    native.run([sys.executable, "-m", "brewforecast.backup", "verify", str(dbpath)],
               cwd=source, env=env, reason="Forecast migrated database verification failed")


def rehearse(payloads, root):
    capture = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    source = root / "capture"
    source.mkdir(mode=0o700)
    archive = root / "archive"
    archive.mkdir(mode=0o700)
    bundle = archive / ("brewstack-" + capture)
    old = native.PocketBase(payloads["crm-old"] / "pocketbase", payloads["crm-old"], root)
    old.env.update(SMTP, SMTP_PASSWORD=secrets.token_urlsafe(24))
    record = native.crm_native(old, source)
    # Prevent either restore from replacing the persisted settings at startup.
    for name in (*SMTP, "SMTP_PASSWORD"):
        del old.env[name]
    new = native.PocketBase(payloads["crm-new"] / "pocketbase", payloads["crm-new"], root)
    new.email, new.password, new.env = old.email, old.password, dict(old.env)
    native_export = root / "native-export"
    native_export.mkdir(mode=0o700)
    native.forecast_native(payloads["forecast-old"], root, native_export, 16)
    # A read-only SQLite verifier can leave empty WAL/SHM files. Only copy
    # the completed native snapshot after its writer/verification process
    # exits; never copy a live DB or any sidecar into publication staging.
    snapshot = native_export / "brewforecast.sqlite3"
    wal = snapshot.with_name(snapshot.name + "-wal")
    REQUIRE(not wal.exists() or wal.stat().st_size == 0, "Native export has pending WAL")
    staging = source / snapshot.name
    shutil.copyfile(snapshot, staging)
    staging.chmod(0o600)

    tool = str(ROOT / "scripts/backup-bundle.py")
    common = ["--crm-version", IMAGES["crm-old"][0].split("@")[1].replace(":", "-", 1),
              "--forecast-version", IMAGES["forecast-old"][0].split("@")[1].replace(":", "-", 1),
              "--forecast-schema", "16"]
    # The publication CLI itself emits fixed diagnostics, never input paths or values.
    published = subprocess.run([sys.executable, str(ROOT / "scripts/backup-publish.py"), str(source),
                                str(archive), "--capture-start", capture, *common], cwd=root, timeout=35)
    REQUIRE(published.returncode == 0, "Native bundle publication failed")
    native.run([sys.executable, tool, "verify", str(bundle), *common], cwd=root,
               reason="Published native bundle verification failed")
    unchanged = bundle_hashes(bundle)
    # Exercise the Docker-only operator entrypoint with a completed bundle,
    # read-only archive, no app entrypoint, network, credentials or socket.
    scratch = root / "verify-scratch"
    scratch.mkdir(mode=0o700)
    isolated = (
        "run", "--rm", "--pull", "never", "--network", "none", "--read-only",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--env", "PYTHONDONTWRITEBYTECODE=1",
        "--mount", f"type=bind,source={ROOT / 'scripts'},target=/tools,readonly",
        "--mount", f"type=bind,source={scratch},target=/scratch",
        "--entrypoint", "/opt/venv/bin/python", IMAGES["forecast-new"][0],
    )
    # Insert source mount before entrypoint; Docker options precede the image.
    docker(*isolated[:-3], "--mount", f"type=bind,source={archive},target=/archive,readonly",
           *isolated[-3:], "/tools/backup-bundle.py", "verify",
           "/archive/" + bundle.name, "--scratch-dir", "/scratch", *common)
    docker(*isolated[:-3], "--mount", f"type=bind,source={archive},target=/archive,readonly",
           *isolated[-3:], "/tools/backup-retention.py", "/archive",
           "--scratch-dir", "/scratch", "--allow-version", common[1], common[3], common[5])
    REQUIRE(not list(scratch.iterdir()), "Offline verification left scratch data")
    REQUIRE(bundle_hashes(bundle) == unchanged, "Offline verification changed the backup")
    # Both targets are freshly restored from the same sealed old-version bundle.
    # No rollback ever launches old executables on the upgraded directory.
    upgrade, rollback = root / "brewstack-drill-upgrade", root / "brewstack-drill-rollback"
    for dest in (upgrade, rollback):
        native.run([sys.executable, tool, "restore-drill", str(bundle), str(dest), *common], cwd=root,
                   reason="Isolated old-version restore failed")
        crm_index(dest / "brewcrm" / "data.db", False)
        forecast_state(dest / "brewforecast" / "brewforecast.sqlite3", 16)

    native.run(new.argv(upgrade / "brewcrm", "migrate", "up"), cwd=root, env=new.env,
               reason="BrewCRM schema migration failed")
    verify_crm(new, upgrade / "brewcrm", record, True)
    forecast_upgrade(payloads["forecast-new"], upgrade / "brewforecast" / "brewforecast.sqlite3", root)
    forecast_state(upgrade / "brewforecast" / "brewforecast.sqlite3", 20)

    verify_crm(old, rollback / "brewcrm", record, False)
    forecast_upgrade(payloads["forecast-old"], rollback / "brewforecast" / "brewforecast.sqlite3", root)
    forecast_state(rollback / "brewforecast" / "brewforecast.sqlite3", 16)
    REQUIRE(bundle_hashes(bundle) == unchanged, "Original sealed backup changed")
    native.run([sys.executable, tool, "verify", str(bundle), *common], cwd=root,
               reason="Original sealed backup no longer verifies")
    print("Historical CRM receipt-index migration and Forecast schema 16 to 20 passed.")
    print("Separate old-version rollback, encrypted settings, account, upload and stock preserved; backup unchanged.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--arch", required=True, choices=("amd64", "arm64"))
    args = p.parse_args()
    try:
        REQUIRE(platform.system() == "Linux" and platform.machine() == {"amd64": "x86_64", "arm64": "aarch64"}[args.arch],
                "A native Linux runner is required")
        with tempfile.TemporaryDirectory(prefix="brewstack-schema-fixture-") as temp:
            root = Path(temp)
            payloads = {name: root / name for name in IMAGES}
            for name, dest in payloads.items():
                extract(name, dest, args.arch)
            rehearse(payloads, root)
    except native.FixtureFailure as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError, sqlite3.Error, ValueError, KeyError):
        print("Disposable schema rehearsal could not complete; no production data was used.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
