#!/usr/bin/env python3
"""Convert allowlisted BrewStack status snapshots into local monitoring events."""
import argparse
import json
from pathlib import Path
import sys

SERVICES = "brewcrm", "brewforecast", "brewforecast-worker", "brew-proxy"
MAX_INPUT = 65536


def load(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise ValueError("status snapshot exceeds limit")
    value = json.loads(raw)
    if type(value) is not dict or type(value.get("format")) is not int or value["format"] != 1:
        raise ValueError("unsupported status snapshot")
    return value


def mapping(value):
    return value if type(value) is dict else {}


def observations(snapshot):
    stack = mapping(snapshot.get("stack"))
    observed = stack.get("status")
    services = mapping(stack.get("services"))
    results = {}
    for service in SERVICES:
        row = mapping(services.get(service))
        runtime, health = row.get("runtime"), row.get("health")
        if observed not in ("healthy", "degraded") or runtime in (None, "unverified", "ambiguous"):
            state = "unverified"
        elif runtime in ("created", "paused", "restarting", "removing", "exited", "dead", "missing"):
            state = "not-running"
        elif runtime == "running" and health in ("healthy", "unhealthy", "starting"):
            state = health
        else:
            state = "unverified"
        results[service + ".health"] = state
    count = stack.get("unexpected_container_count")
    results["stack.extra-containers"] = (
        ("clear" if count == 0 else "warning") if type(count) is int and count >= 0
        and observed in ("healthy", "degraded") else "unverified"
    )
    backup, cert = (mapping(snapshot.get(x)) for x in ("backup", "certificate"))
    for sub, row, label, field in (
        ("backup.age", backup, "timestamp-only", "age_warning"),
        ("proxy.certificate-expiration", cert, "expiration-only", "expiration_warning"),
    ):
        warn = row.get(field)
        results[sub] = ("warning" if warn else "clear") if row.get("status") == label and type(warn) is bool else "unverified"
    worker = mapping(snapshot.get("worker"))
    for check, field in (("brewforecast-worker.heartbeat", "heartbeat"),
                         ("brewforecast-worker.pos-sync", "pos_sync"),
                         ("brewforecast-worker.backup-job", "worker_backup")):
        value = worker.get(field)
        results[check] = value if value in ("clear", "warning") else "unverified"
    return results


GOOD = {"clear", "healthy"}
BAD = {"warning", "not-running", "unhealthy", "starting"}


def report(current, previous=None):
    obs = observations(current)
    before = observations(previous) if previous is not None else {}
    events = []
    for identity, state in obs.items():
        previous_state = before.get(identity)
        if state == previous_state:
            continue
        if state in BAD:
            level = "warning" if state in {"warning", "starting"} else "alert"
        elif state in GOOD and previous_state in BAD:
            level = "recovery"
        elif state == "unverified" and previous_state not in (None, "unverified"):
            level = "unverified"
        else:
            continue
        events.append({"check": identity, "state": state, "event": level})
    return {"format": 1, "checks": obs, "events": events,
            "integration": "unverified", "synchronization": "unverified", "backup_integrity": "unverified"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status-file", type=Path, required=True)
    parser.add_argument("--previous", type=Path)
    args = parser.parse_args()
    try:
        now = load(args.status_file)
        before = load(args.previous) if args.previous else None
    except (OSError, ValueError, RecursionError):
        print("Unable to read a valid BrewStack status snapshot", file=sys.stderr)
        return 2
    print(json.dumps(report(now, before), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
