#!/usr/bin/env python3
"""Exercise native PocketBase and BrewForecast backups in a disposable loopback fixture."""

from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile


class FixtureFailure(Exception):
    """Fixed message; avoid printing auth tokens, data, or raw request errors."""


def require(condition, message):
    if not condition:
        raise FixtureFailure(message)


def run(argv, *, cwd=None, env=None, reason):
    proc = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=35)
    require(proc.returncode == 0, reason)


def port():
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class PocketBase:
    def __init__(self, binary, repo, root):
        self.binary = binary
        self.repo = repo
        self.root = root
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.email = "backup-fixture@example.invalid"
        self.password = secrets.token_urlsafe(32)
        # Within the disposable fixture only, separate random 32-byte keys
        # preserve the pinned runtime's existing key formats.
        self.env = {"PATH": os.defpath, "HOME": str(root), "TZ": "UTC",
                    "PB_ADMIN_EMAIL": self.email, "PB_ADMIN_PASSWORD": self.password,
                    "PB_ENCRYPTION_KEY": secrets.token_hex(16),
                    "CRM_TOKEN_ENCRYPTION_KEY": secrets.token_hex(16),
                    "RATE_LIMITS": "0"}

    def argv(self, directory, *command):
        return [str(self.binary), *command, "--dir=" + str(directory),
                "--migrationsDir=" + str(self.repo / "pb_migrations"),
                "--hooksDir=" + str(self.repo / "pb_hooks"),
                "--publicDir=" + str(self.repo / "pb_public"),
                "--encryptionEnv=PB_ENCRYPTION_KEY"]

    def request(self, base, method, route, *, token=None, payload=None):
        headers = {}
        if token:
            headers["Authorization"] = token
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode()
        req = urllib.request.Request(base + route, method=method, data=body, headers=headers)
        try:
            with self.opener.open(req, timeout=2) as response:
                raw = response.read(256 * 1024)
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            if route == "/api/health":
                raise
            raise FixtureFailure(f"PocketBase fixture request returned HTTP {error.code}") from None
        except ValueError:
            raise FixtureFailure("PocketBase returned unexpectedly non-JSON fixture output") from None

    def prepare(self, data):
        data.mkdir(mode=0o700)
        run(self.argv(data, "migrate", "up"), cwd=self.root, env=self.env,
            reason="BrewCRM fixture migrations failed")
        # The normal PocketBase provisioning CLI needs argv credentials. They
        # are randomly generated, disposable fixture-only values, never
        # supplied by the caller or read from any real configuration.
        run(self.argv(data, "superuser", "upsert", self.email, self.password),
            cwd=self.root, env=self.env, reason="PocketBase fixture admin provisioning failed")

    @contextmanager
    def serve(self, directory):
        address = f"127.0.0.1:{port()}"
        base = "http://" + address
        proc = subprocess.Popen(
            self.argv(directory, "serve", "--http=" + address, "--hooksWatch=false"),
            cwd=self.root, env={**self.env, "APP_URL": base},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                require(proc.poll() is None, "PocketBase fixture exited during startup")
                try:
                    self.request(base, "GET", "/api/health")
                    break
                except (OSError, urllib.error.URLError):
                    time.sleep(0.1)
            else:
                raise FixtureFailure("PocketBase fixture did not become healthy")
            yield base
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

    def login(self, base, *, superuser=False):
        collection = "_superusers" if superuser else "users"
        result = self.request(base, "POST", f"/api/collections/{collection}/auth-with-password",
                              payload={"identity": self.email, "password": self.password})
        require(isinstance(result, dict) and isinstance(result.get("token"), str) and bool(result["token"]),
                "PocketBase did not return a fixture authentication token")
        return result["token"]


def crm_native(instance, bundle):
    source = instance.root / "crm-source"
    instance.prepare(source)
    # Verify path-preserving backup of an uploaded-file-shaped object too.
    sample = source / "storage" / "fixture" / "upload.txt"
    sample.parent.mkdir(mode=0o700, parents=True)
    sample.write_text("Disposable upload fixture", encoding="utf-8")
    with instance.serve(source) as base:
        token = instance.login(base)
        created = instance.request(base, "POST", "/api/collections/accounts/records",
                                   token=token, payload={"name": "Disposable Brewery Fixture"})
        record = created.get("id") if isinstance(created, dict) else None
        require(isinstance(record, str) and re.fullmatch(r"[a-z0-9]{15}", record),
                "PocketBase did not create the fixture account")
        instance.request(base, "POST", "/api/backups", token=instance.login(base, superuser=True),
                         payload={"name": "fixture-backup.zip"})
        path = source / "backups" / "fixture-backup.zip"
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            try:
                with zipfile.ZipFile(path) as backup:
                    require("data.db" in backup.namelist(), "PocketBase backup contained no root data.db")
                    sidecars = {"data.db-wal", "data.db-shm", "data.db-journal"} & set(backup.namelist())
                    require(not sidecars, "PocketBase native backup requires SQLite sidecar support")
                    require(backup.testzip() is None, "PocketBase backup ZIP integrity check failed")
                    break
            except (FileNotFoundError, zipfile.BadZipFile):
                time.sleep(0.1)
        else:
            raise FixtureFailure("PocketBase did not publish a complete fixture ZIP")
        target = bundle / "brewcrm.zip"
        shutil.copyfile(path, target)
        target.chmod(0o600)
    return record


def forecast_native(source, root, bundle, schema):
    path = root / "forecast-source.sqlite3"
    code = (
        "import sys\n"
        "from brewforecast.db import initialize, connection, SCHEMA_VERSION\n"
        "assert SCHEMA_VERSION == int(sys.argv[2])\n"
        "initialize(sys.argv[1])\n"
        "with connection(sys.argv[1]) as db:\n"
        "    db.execute(\"INSERT INTO beers(name,keg_ml,loss_bps,lead_days,safety_days) "
        "VALUES ('Disposable Forecast Fixture',19550,0,7,4)\")\n"
        "    db.execute(\"INSERT INTO stock_events(event_key,beer_id,stock_type,occurred_at,kind,volume_ml,note,recorded_at) "
        "VALUES ('fixture-stock',1,'draft','2026-01-01','count',19550,'','2026-01-01')\")\n"
    )
    env = {"PATH": os.defpath, "HOME": str(root), "TZ": "UTC", "PYTHONDONTWRITEBYTECODE": "1"}
    run([sys.executable, "-c", code, str(path), str(schema)], cwd=source, env=env,
        reason="BrewForecast synthetic database initialization failed")
    target = bundle / "brewforecast.sqlite3"
    for action in ("backup", "verify"):
        run([sys.executable, "-m", "brewforecast.backup", action, str(target),
             "--database", str(path)], cwd=source, env=env, reason="BrewForecast native backup or verify failed")


def run_fixture(ns):
    with tempfile.TemporaryDirectory(prefix="brewstack-native-recovery-") as temp:
        root = Path(temp).resolve()
        bundle = root / "bundle"
        bundle.mkdir(mode=0o700)
        instance = PocketBase(ns.pocketbase, ns.crm_source, root)
        record = crm_native(instance, bundle)
        forecast_native(ns.forecast_source, root, bundle, ns.forecast_schema)
        target = root / "brewstack-drill-native"
        common = ["--crm-version", ns.crm_pin, "--forecast-version", ns.forecast_pin,
                  "--forecast-schema", str(ns.forecast_schema)]
        for action in ("seal", "verify", "restore-drill"):
            args = [sys.executable, str(ns.bundle_tool), action, str(bundle)]
            if action == "restore-drill":
                args.append(str(target))
            run([*args, *common], cwd=root, reason=f"BrewStack bundle {action} failed")
        if ns.migration_tool:
            baseline = root / "brewstack-drill-reference"
            run([sys.executable, str(ns.bundle_tool), "restore-drill", str(bundle), str(baseline), *common],
                cwd=root, reason="BrewStack reference restore for migration verification failed")
            run([sys.executable, str(ns.migration_tool), str(baseline), str(target), "--offline-confirmed"],
                cwd=root, reason="BrewStack migration verifier rejected native restored fixtures")
        with instance.serve(target / "brewcrm") as base:
            user = instance.login(base)
            restored = instance.request(base, "GET", "/api/collections/accounts/records/" + record, token=user)
            require(isinstance(restored, dict) and restored.get("id") == record
                    and restored.get("name") == "Disposable Brewery Fixture",
                    "BrewCRM fixture record did not survive native recovery")
        uploaded = target / "brewcrm" / "storage" / "fixture" / "upload.txt"
        require(uploaded.read_text(encoding="utf-8") == "Disposable upload fixture",
                "BrewCRM fixture upload did not survive native recovery")
        restored_db = target / "brewforecast" / "brewforecast.sqlite3"
        with closing(sqlite3.connect(restored_db.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            rows = db.execute("SELECT name,volume_ml FROM beers JOIN stock_events ON beer_id=beers.id").fetchall()
            require(rows == [("Disposable Forecast Fixture", 19550)],
                    "BrewForecast fixture stock did not survive native recovery")


def fixture_path(raw):
    try:
        return Path(raw).resolve(strict=True)
    except (OSError, RuntimeError):
        raise argparse.ArgumentTypeError("required fixture input was not found") from None


def verify_pinned_sources(ns):
    git_env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    for checkout, pin in ((ns.crm_source, ns.crm_pin), (ns.forecast_source, ns.forecast_pin)):
        require(re.fullmatch(r"[a-f0-9]{40}", pin), "fixture source pin must be a commit SHA")
        base = ["git", "-C", str(checkout)]
        revision = subprocess.run([*base, "rev-parse", "HEAD"],
                                  env=git_env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, timeout=5)
        require(revision.returncode == 0 and revision.stdout.strip() == pin,
                "fixture source checkout does not match its commit pin")
        clean = subprocess.run([*base, "status", "--porcelain", "--untracked-files=no"],
                               env=git_env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, timeout=5)
        require(clean.returncode == 0 and not clean.stdout.strip(), "fixture checkout has tracked changes")
    dockerfile = (ns.crm_source / "Dockerfile").read_text(encoding="utf-8")
    version = re.search(r"^ARG PB_VERSION=([0-9]+\.[0-9]+\.[0-9]+)$", dockerfile, re.MULTILINE)
    require(version is not None, "PocketBase version is not pinned in the CRM fixture")
    pb = subprocess.run([str(ns.pocketbase), "--version"], env={"PATH": os.defpath},
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=5)
    require(pb.returncode == 0 and pb.stdout.strip().endswith(" version " + version[1]),
            "PocketBase binary version does not match the CRM fixture pin")

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pocketbase", type=fixture_path, required=True)
    p.add_argument("--crm-source", type=fixture_path, required=True)
    p.add_argument("--forecast-source", type=fixture_path, required=True)
    p.add_argument("--bundle-tool", type=fixture_path,
                   default=Path(__file__).resolve().parents[2] / "scripts" / "backup-bundle.py")
    p.add_argument("--migration-tool", type=fixture_path,
                   help="optional same-schema migration verifier to exercise on native outputs")
    p.add_argument("--crm-pin", required=True)
    p.add_argument("--forecast-pin", required=True)
    p.add_argument("--forecast-schema", default=20, type=int)
    ns = p.parse_args()
    try:
        verify_pinned_sources(ns)
        run_fixture(ns)
    except FixtureFailure as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError, sqlite3.Error, zipfile.BadZipFile, ValueError):
        print("Native recovery fixture could not complete; no production services were used.", file=sys.stderr)
        return 1
    print("Native CRM and Forecast backups sealed, verified, and restored; CRM restart and Forecast stock verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
