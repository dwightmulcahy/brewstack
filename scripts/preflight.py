#!/usr/bin/env python3
"""Read-only inspection of an approved BrewStack configuration and host paths."""
import argparse
import importlib.util
import json
import os
import ssl
import stat
import subprocess
import sys

from validate import ROOT, verify, verify_compatibility

SPEC = importlib.util.spec_from_file_location("host_ops", ROOT / "scripts/host-ops.py")
HOST_OPS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HOST_OPS)
Unsafe = HOST_OPS.UnsafeConfiguration
HOST_LABELS = ("CRM_HOST", "FORECAST_HOST", "FORECAST_API_HOST")


def safe_file(path, uid, public=False):
    parts = HOST_OPS.absolute_parts(path)
    with HOST_OPS.open_directory(parts[:-1]) as (directory, _, _):
        info = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
        mode = stat.S_IMODE(info.st_mode)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
            raise Unsafe("expected a single, nonempty regular file")
        if public:
            if mode & 0o022 or not (mode & 0o004 or info.st_uid == uid and mode & 0o400):
                raise Unsafe("public certificate must be readable and not group/world writable")
        elif info.st_uid != uid or mode not in (0o400, 0o600):
            raise Unsafe("secret must belong to its service UID with mode 0400 or 0600")
        return info


def inspect_mounts(model, min_free):
    rows = []
    for name in ("brewcrm", "brewforecast", "brewforecast-worker"):
        service = model["services"][name]
        uid, gid = service["user"].split(":")
        for mount in service["volumes"]:
            if name == "brewforecast-worker" and mount["target"] == "/data":
                continue
            if mount["target"] in ("/data", "/backups"):
                label = name + ("-backup" if mount["target"] == "/backups" else "-data")
                rows.append((label, mount["source"], uid, gid))
    HOST_OPS.validate_storage(argparse.Namespace(mount=rows, database=[], min_free_mib=min_free))
    crm = model["services"]["brewcrm"]
    ca_dir = next(v["source"] for v in crm["volumes"] if v["target"] == "/run/brewstack-ca")
    try:
        with HOST_OPS.open_directory(HOST_OPS.absolute_parts(ca_dir)) as (_, info, _):
            if stat.S_IMODE(info.st_mode) & 0o022:
                raise Unsafe("the certificate authority directory is group/world writable")
    except OSError:
        raise Unsafe("the certificate authority directory is missing, inaccessible or symlinked") from None


def inspect_secrets(model):
    seen = set()
    for service in model["services"].values():
        uid = int(service["user"].split(":")[0])
        for secret in service.get("secrets", []):
            label = secret["source"]
            path = model["secrets"][label]["file"]
            try:
                info = safe_file(path, uid, public=label == "proxy_cert")
                stamp = (info.st_dev, info.st_ino)
                if stamp in seen:
                    raise Unsafe("use a separate file for each Compose secret")
                seen.add(stamp)
            except Unsafe as e:
                raise Unsafe(f"{label}: {e}") from None
            except OSError:
                raise Unsafe(f"{label}: file not readable by operator or its parent is invalid") from None


def inspect_tls(model, minimum_hours, run=subprocess.run):
    path = model["secrets"]["proxy_cert"]["file"]
    key = model["secrets"]["proxy_key"]["file"]
    env = model["services"]["brew-proxy"]["environment"]
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(path, key, password="")
    except (OSError, ssl.SSLError):
        raise Unsafe("proxy certificate and key cannot be loaded together") from None
    checks = [("-checkend", str(minimum_hours * 3600))]
    checks.extend(("-checkhost", env[name]) for name in HOST_LABELS)
    for flag, value in checks:
        result = run(["openssl", "x509", "-in", path, "-noout", flag, value],
                     capture_output=True, text=True, timeout=5)
        # Older OpenSSL exits successfully for both hostname outcomes.
        hostname_check = flag == "-checkhost"
        if result.returncode or hostname_check and "does match certificate" not in result.stdout:
            raise Unsafe("proxy certificate expires too soon or lacks a configured hostname")
    # Hostname match and key check do not imply trust on operator devices.
    print("Proxy certificate matches the configured names and key, and is not near expiry.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--compose-bin")
    parser.add_argument("--pos", action="store_true")
    parser.add_argument("--min-free-mib", default=512, type=HOST_OPS.mib_arg)
    parser.add_argument("--min-cert-hours", default=168, type=HOST_OPS.mib_arg)
    args = parser.parse_args()
    command = [args.compose_bin] if args.compose_bin else ["docker", "compose"]
    files = ["-f", str(ROOT / "compose.yaml")]
    if args.pos:
        files += ["-f", str(ROOT / "compose.pos.yaml")]
    try:
        result = subprocess.run(command + ["--env-file", args.env_file] + files + ["config", "--format", "json"],
                                capture_output=True, text=True, check=True, timeout=30)
        model = json.loads(result.stdout)
        verify(model, args.pos)
        verify_compatibility(model, json.loads((ROOT / "config/compatibility.json").read_text()))
        inspect_mounts(model, args.min_free_mib)
        inspect_secrets(model)
        inspect_tls(model, args.min_cert_hours)
    except (Unsafe, ValueError, KeyError, TypeError) as e:
        # Model file contents never contain secret values. Arbitrary malformed JSON is not echoed.
        print(f"Preflight refused: {e}", file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError):
        print("Preflight refused: Compose or OpenSSL could not complete its checks.", file=sys.stderr)
        return 1
    print("Read-only preflight passed. No Docker containers started; verify trust and runtime separately.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
