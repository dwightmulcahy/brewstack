#!/usr/bin/env python3
"""Show allowlisted, read-only BrewStack runtime and local evidence; never dump env or logs."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import re
import stat
import subprocess
import time


SERVICES = ("brewcrm", "brewforecast", "brewforecast-worker", "brew-proxy")
STATES = frozenset({"created", "running", "paused", "restarting", "removing", "exited", "dead"})
HEALTH = frozenset({"healthy", "unhealthy", "starting"})
CONTAINER_ID = re.compile(r"[0-9a-f]{12,64}")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
MAX_COMPOSE_OUTPUT = 2 * 1024 * 1024


class Unobservable(Exception):
    """Failure with a fixed, sanitized reason."""


def command(args: list[str], *, limit: int = MAX_COMPOSE_OUTPUT) -> str:
    try:
        result = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        raise Unobservable("command-timeout") from None
    except OSError:
        raise Unobservable("command-unavailable") from None
    if result.returncode != 0:
        raise Unobservable("command-failed")
    if len(result.stdout) > limit:
        raise Unobservable("response-too-large")
    try:
        return result.stdout.decode("utf-8").strip()
    except UnicodeError:
        raise Unobservable("invalid-response") from None


def compose_rows(raw: str) -> list[dict]:
    # Compose versions emit either a JSON array, newline-delimited objects, or
    # empty stdout for no services. Never parse the display/table form.
    try:
        if not raw:
            rows = []
        elif raw.startswith("["):
            rows = json.loads(raw)
        else:
            rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    except (ValueError, RecursionError):
        raise Unobservable("invalid-compose-json") from None
    if (not isinstance(rows, list) or len(rows) > 512
            or any(not isinstance(row, dict) or not isinstance(row.get("Service"), str)
                   for row in rows)):
        raise Unobservable("invalid-compose-json")
    return rows


def safe_enum(raw, allowed) -> str:
    return raw if isinstance(raw, str) and raw in allowed else "unverified"


def inspect_image(row: dict, project: str, service: str) -> dict:
    key = row.get("ID")
    if not isinstance(key, str) or not CONTAINER_ID.fullmatch(key):
        return {"status": "unverified"}
    # Return only labels needed to establish that the inspected container still
    # belongs to the selected project and service, plus the local image ID.
    fmt = '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}} {{.Image}}'
    try:
        answer = command(["docker", "inspect", "--type", "container", "--format", fmt, "--", key], limit=512)
    except Unobservable:
        return {"status": "unverified"}
    parts = answer.split(" ")
    if len(parts) != 3 or parts[:2] != [project, service] or not IMAGE_ID.fullmatch(parts[2]):
        return {"status": "unverified"}
    return {"status": "observed", "local_image_id": parts[2]}


def observe(ns) -> dict:
    args = ["docker", "compose", "--project-name", ns.project, "--file", ns.compose_file]
    if ns.env_file:
        args += ["--env-file", ns.env_file]
    raw = command(args + ["ps", "--all", "--format", "json"])
    by_service: dict[str, list[dict]] = {name: [] for name in SERVICES}
    extra = 0
    for row in compose_rows(raw):
        name = row["Service"]
        if row.get("Project") != ns.project:
            raise Unobservable("compose-project-unverified")
        if name in by_service:
            by_service[name].append(row)
        else:
            extra += 1
    services = {}
    for name, rows in by_service.items():
        if not rows:
            services[name] = {"runtime": "missing", "health": "unverified", "image": {"status": "unverified"}}
        elif len(rows) != 1:
            services[name] = {"runtime": "ambiguous", "health": "unverified", "image": {"status": "unverified"}}
        else:
            row = rows[0]
            runtime = safe_enum(row.get("State"), STATES)
            # Health applies only to a running container, never to an exited
            # container even if last-known health was "healthy".
            health = safe_enum(row.get("Health"), HEALTH) if runtime == "running" else "unverified"
            services[name] = {"runtime": runtime, "health": health,
                              "image": inspect_image(row, ns.project, name)}
    healthy = all(s["runtime"] == "running" and s["health"] == "healthy" for s in services.values())
    return {"status": "healthy" if healthy and extra == 0 else "degraded",
            "services": services, "unexpected_container_count": extra}


def backup_evidence(path: str | None, now: float, max_hours: int) -> dict:
    if path is None:
        return {"status": "unverified", "reason": "not-requested"}
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError:
        return {"status": "unverified", "reason": "unavailable"}
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077:
        return {"status": "unverified", "reason": "not-a-private-regular-file"}
    age = now - info.st_mtime
    if age < 0:
        return {"status": "unverified", "reason": "future-timestamp"}
    return {"status": "timestamp-only", "age_hours": int(age // 3600),
            "age_warning": age > max_hours * 3600, "integrity": "unverified"}


def certificate_evidence(path: str | None, now: float, warn_days: int) -> dict:
    if path is None:
        return {"status": "unverified", "reason": "not-requested"}
    # openssl prints only the expiry date. Other cert attributes and failures
    # remain hidden; dates do not establish hostname or CA trust.
    try:
        info = os.stat(path, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 512 * 1024:
            raise Unobservable("invalid-certificate-file")
        raw = command(["openssl", "x509", "-in", path, "-noout", "-enddate"], limit=256)
        match = re.fullmatch(r"notAfter=([A-Z][a-z]{2}) +([0-9]{1,2}) ([0-9]{2}):([0-9]{2}):([0-9]{2}) ([0-9]{4}) GMT", raw)
        if not match:
            raise Unobservable("invalid-certificate-date")
        month_name, day, hour, minute, second, year = match.groups()
        month = ("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split().index(month_name) + 1)
        expiry = datetime(int(year), month, int(day), int(hour), int(minute), int(second), tzinfo=timezone.utc)
    except (Unobservable, OSError, ValueError):
        return {"status": "unverified", "reason": "certificate-date-unavailable"}
    left = expiry.timestamp() - now
    return {"status": "expiration-only", "expires_utc": expiry.isoformat(),
            "expiration_warning": left <= warn_days * 86400,
            "trust_and_hostname": "unverified"}



WORKER_MAX_INPUT = 65536
WORKER_JOBS = ("POS sync", "Email alerts", "Database backup")


def timestamp_age(value, now):
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            return None
        age = now - stamp.timestamp()
        return age if age >= 0 else None
    except (ValueError, OverflowError, OSError):
        return None


def worker_evidence(path, now, heartbeat_seconds, job_seconds, pos_hours, backup_hours):
    """Only the fixed, documented worker status keys are examined."""
    unknown = {"heartbeat": "unverified", "pos_sync": "unverified",
               "worker_backup": "unverified"}
    if path is None:
        return unknown
    try:
        # No directory or file creation, no database reads. Reject special
        # files and symlinks before reading, including a FIFO swapped in
        # after the caller selected the path.
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_mode & 0o077 or not 0 < info.st_size <= WORKER_MAX_INPUT):
                return unknown
            raw = stream.read(WORKER_MAX_INPUT + 1)
        if len(raw) > WORKER_MAX_INPUT:
            return unknown
        data = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return unknown
    if type(data) is not dict or type(data.get("jobs")) is not dict:
        return unknown
    age = timestamp_age(data.get("heartbeat_at"), now)
    started = timestamp_age(data.get("started_at"), now)
    if age is None or started is None or age > started:
        return unknown
    if data.get("state") in ("stopped", "starting"):
        return {**unknown, "heartbeat": "warning"}
    if data.get("state") != "running":
        return unknown
    jobs = data["jobs"]
    active = data.get("active_job")
    if "active_job" not in data:
        return unknown
    if active is not None:
        if active not in WORKER_JOBS or type(jobs.get(active)) is not dict:
            return unknown
        elapsed = timestamp_age(jobs[active].get("last_started_at"), now)
        if elapsed is None or elapsed > started:
            return unknown
        stale = elapsed > job_seconds or age > job_seconds
    else:
        stale = age > heartbeat_seconds
    if stale:
        return {**unknown, "heartbeat": "warning"}
    result = {**unknown, "heartbeat": "clear"}
    for label, key, limit in (("POS sync", "pos_sync", pos_hours),
                              ("Database backup", "worker_backup", backup_hours)):
        row = jobs.get(label)
        if type(row) is not dict:
            continue
        count = row.get("consecutive_failures")
        if type(count) is not int or count < 0:
            continue
        success = timestamp_age(row.get("last_success_at"), now)
        if count > 0:
            result[key] = "warning"
        elif success is not None and success <= started:
            result[key] = "warning" if success > limit * 3600 else "clear"
        elif row.get("last_success_at") is None and started > limit * 3600:
            result[key] = "warning"
    return result


def positive(raw: str) -> int:
    if not re.fullmatch(r"[0-9]{1,6}", raw) or int(raw) < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return int(raw)


def project_name(raw: str) -> str:
    if not PROJECT.fullmatch(raw):
        raise argparse.ArgumentTypeError("invalid Compose project name")
    return raw


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. Run with --help for allowed options.\n")


def parse(argv=None):
    p = SafeParser(description=__doc__)
    p.add_argument("--project", default="brewstack", type=project_name)
    p.add_argument("--compose-file", default="compose.yaml", type=os.path.abspath)
    p.add_argument("--env-file", type=os.path.abspath)
    p.add_argument("--backup-manifest", type=os.path.abspath,
                   help="optional private manifest file; reads its timestamp only")
    p.add_argument("--backup-max-hours", default=36, type=positive)
    p.add_argument("--worker-status", type=os.path.abspath,
                   help="optional private BrewForecast worker status JSON (not logs or SQLite)")
    p.add_argument("--worker-heartbeat-seconds", type=positive, default=180)
    p.add_argument("--worker-job-seconds", type=positive, default=3600)
    p.add_argument("--pos-max-hours", type=positive, default=1)
    p.add_argument("--worker-backup-max-hours", type=positive, default=36)
    p.add_argument("--certificate", type=os.path.abspath,
                   help="optional expected public PEM leaf certificate; not inspected via network")
    p.add_argument("--cert-warn-days", type=positive, default=30)
    return p.parse_args(argv)


def main(argv=None) -> int:
    ns = parse(argv)
    now = time.time()
    try:
        stack = observe(ns)
    except Unobservable as err:
        stack = {"status": "unverified", "reason": str(err),
                 "services": {name: {"runtime": "unverified", "health": "unverified",
                                     "image": {"status": "unverified"}} for name in SERVICES}}
    worker = {"heartbeat": "unverified", "pos_sync": "unverified", "worker_backup": "unverified"}
    if stack["services"]["brewforecast-worker"]["runtime"] == "running":
        worker = worker_evidence(ns.worker_status, now, ns.worker_heartbeat_seconds,
                                 ns.worker_job_seconds, ns.pos_max_hours, ns.worker_backup_max_hours)
    result = {"format": 1, "stack": stack, "worker": worker,
              "backup": backup_evidence(ns.backup_manifest, now, ns.backup_max_hours),
              "certificate": certificate_evidence(ns.certificate, now, ns.cert_warn_days),
              "integration": {"status": "unverified", "reason": "network-not-probed"}}
    print(json.dumps(result, indent=2))
    if stack["status"] == "unverified":
        return 2
    return 0 if stack["status"] == "healthy" else 1


if __name__ == "__main__":
    raise SystemExit(main())
