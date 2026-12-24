#!/usr/bin/env python3
"""Test default historical/current standalone image startup on independent synthetic restores."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time

import schema_upgrade as schema
import native_recovery as native

ROOT = Path(__file__).resolve().parents[2]
REQUIRE = native.require


def docker_env(argv, env):
    # Never attach production config or inherit any app secrets. Docker CLI
    # receives synthetic credentials through env, not values in its argv.
    p = subprocess.run(["docker", *argv], env={"PATH": os.defpath, "HOME": os.environ["HOME"], **env},
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, text=True, timeout=120)
    REQUIRE(p.returncode == 0, "Standalone Docker operation failed")
    return p.stdout.strip()


def owner(path, uid, gid):
    # CI runner only; the paths are created from isolated synthetic restores.
    p = subprocess.run(["sudo", "-n", "chown", "-hR", f"{uid}:{gid}", str(path)],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=30)
    REQUIRE(p.returncode == 0, "Disposable mount ownership change failed")


@contextmanager
def start_image(name, path, env):
    pin, _ = schema.IMAGES[name]
    cid = None
    owner(path, 1000, 1000)
    try:
        args = ["run", "-d", "--network", "none", "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=64m",
                "--mount", f"type=bind,src={path},dst=/data"]
        for key in env:
            args.extend(("-e", key))
        cid = docker_env([*args, pin], env)
        REQUIRE(re.fullmatch(r"[0-9a-f]{64}", cid), "Unexpected container identifier")
        deadline = time.monotonic() + 100
        while time.monotonic() < deadline:
            status = json.loads(docker_env(["inspect", "--format", "{{json .State}}", cid], {}))
            REQUIRE(status["Running"], "Standalone image exited before becoming healthy")
            health = status.get("Health", {}).get("Status")
            if health == "healthy":
                break
            REQUIRE(health != "unhealthy", "Standalone image became unhealthy")
            time.sleep(2)
        else:
            raise native.FixtureFailure("Standalone image failed health deadline")
        yield
        # Graceful shutdown so SQLite writers cannot overlap the next check.
        docker_env(["stop", "-t", "15", cid], {})
    finally:
        try:
            if cid:
                docker_env(["rm", "-f", "-v", cid], {})
        finally:
            owner(path, os.geteuid(), os.getegid())


def rehearsal(root, payloads):
    bundle = root / "bundle"
    bundle.mkdir(mode=0o700)
    old = native.PocketBase(payloads["crm-old"] / "pocketbase", payloads["crm-old"], root)
    old.env.update(schema.SMTP, SMTP_PASSWORD=secrets.token_urlsafe(24))
    record = native.crm_native(old, bundle)
    for name in (*schema.SMTP, "SMTP_PASSWORD"):
        del old.env[name]
    new = native.PocketBase(payloads["crm-new"] / "pocketbase", payloads["crm-new"], root)
    new.email, new.password, new.env = old.email, old.password, dict(old.env)
    native.forecast_native(payloads["forecast-old"], root, bundle, 16)

    common = ["--crm-version", schema.IMAGES["crm-old"][0].split("@")[1].replace(":", "-", 1),
              "--forecast-version", schema.IMAGES["forecast-old"][0].split("@")[1].replace(":", "-", 1),
              "--forecast-schema", "16"]
    tool = str(ROOT / "scripts/backup-bundle.py")
    native.run([sys.executable, tool, "seal", str(bundle), *common], cwd=root,
               reason="Native backup seal failed")
    unchanged = schema.bundle_hashes(bundle)
    crm_env = {key: value for key, value in old.env.items()
               if key.startswith(("PB_", "CRM_")) or key == "RATE_LIMITS"}
    forecast_env = {"BREWFORECAST_USERNAME": "fixture", "BREWFORECAST_PASSWORD": secrets.token_urlsafe(32),
                    "BREWFORECAST_WHOLESALE_TOKEN": secrets.token_urlsafe(32), "BREWFORECAST_BACKUP_ENABLED": "0"}

    for phase, instance, expected_schema in (("upgrade", new, 20), ("rollback", old, 16)):
        dest = root / ("brewstack-drill-" + phase)
        native.run([sys.executable, tool, "restore-drill", str(bundle), str(dest), *common],
                   cwd=root, reason="Independent restore failed")
        migrated = phase == "upgrade"
        version = "new" if migrated else "old"
        crm = dest / "brewcrm"
        forecast = dest / "brewforecast"
        schema.crm_index(crm / "data.db", False)
        schema.forecast_state(forecast / "brewforecast.sqlite3", 16)
        with start_image("crm-" + version, crm, crm_env):
            pass
        # The entrypoint must have applied the expected schema BEFORE the
        # payload verification restarts the app for encrypted data checks.
        schema.crm_index(crm / "data.db", migrated)
        schema.verify_crm(instance, crm, record, migrated)
        with start_image("forecast-" + version, forecast, forecast_env):
            pass
        schema.forecast_state(forecast / "brewforecast.sqlite3", expected_schema)

    REQUIRE(schema.bundle_hashes(bundle) == unchanged, "Original sealed archive changed")
    native.run([sys.executable, tool, "verify", str(bundle), *common], cwd=root,
               reason="Original bundle no longer verifies")
    print("Historical standalone image upgrade and version-matched rollback healthy; original backup unchanged.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--arch", choices=("amd64", "arm64"), required=True)
    args = p.parse_args()
    try:
        REQUIRE(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted",
                "Run only on isolated GitHub-hosted disposable runners")
        REQUIRE(platform.system() == "Linux" and platform.machine() == {"amd64": "x86_64", "arm64": "aarch64"}[args.arch],
                "Native Linux CI runner required")
        with tempfile.TemporaryDirectory(prefix="brewstack-standalone-schema-") as tmp:
            root = Path(tmp).resolve()
            payloads = {name: root / name for name in schema.IMAGES}
            for name, path in payloads.items():
                schema.extract(name, path, args.arch)
            rehearsal(root, payloads)
    except native.FixtureFailure as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError, sqlite3.Error, ValueError, KeyError):
        print("Standalone image rehearsal failed; no production data used.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
