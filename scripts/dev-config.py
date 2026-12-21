#!/usr/bin/env python3
"""Prepare synthetic credentials, storage and TLS for a disposable Compose run."""
import argparse
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HOSTS = "crm.brewstack.test", "forecast.brewstack.test", "forecast-api.brewstack.test"


def checkout(value):
    p = Path(value).resolve()
    if not (p / "Dockerfile").is_file() or not (p / ".git").is_dir():
        raise argparse.ArgumentTypeError("need a local Dockerfile and .git directory")
    if any(c in str(p) for c in "\r\n'$"):
        raise argparse.ArgumentTypeError("unsupported characters in checkout path")
    return p


def fixture_directory():
    # Use one unique name for both the temporary directory and OCI image
    # repositories. tempfile.mkdtemp may insert an invalid trailing "_".
    parent = Path(tempfile.gettempdir()).resolve()
    for _ in range(10):
        candidate = parent / ("brewstack-dev-" + secrets.token_hex(12))
        try:
            candidate.mkdir(mode=0o700)
        except FileExistsError:
            continue
        return candidate
    raise FileExistsError("could not allocate a unique fixture directory")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--crm", required=True, type=checkout)
    parser.add_argument("--forecast", required=True, type=checkout)
    args = parser.parse_args()
    os.umask(0o077)
    if not os.getuid() or not os.getgid():
        parser.error("run as a non-root user so fixture service identities stay non-root")
    place = fixture_directory()
    for name in ("crm", "forecast", "forecast-backup", "ca", "tls", "secrets"):
        place.joinpath(name).mkdir()
    project = place.name
    env = {
        "COMPOSE_PROJECT_NAME": project, "CRM_IMAGE": f"{project}-crm:0.0.0",
        "FORECAST_IMAGE": f"{project}-forecast:0.0.0", "PROXY_IMAGE": "caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0",
        "BREWSTACK_DEV_CRM_DIR": args.crm, "BREWSTACK_DEV_FORECAST_DIR": args.forecast,
        "CRM_DATA_DIR": place/"crm", "FORECAST_DATA_DIR": place/"forecast",
        "FORECAST_BACKUP_DIR": place/"forecast-backup", "CRM_CA_DIR": place/"ca",
        "HTTPS_BIND": "127.0.0.1", "HTTPS_PORT": "18443",
    }
    env.update(zip(("CRM_HOST", "FORECAST_HOST", "FORECAST_API_HOST"), HOSTS))
    for service in ("CRM", "FORECAST", "PROXY"):
        env[service+"_UID"], env[service+"_GID"] = os.getuid(), os.getgid()
    token = secrets.token_urlsafe(40)
    for key, value in {
        "CRM_PB_EMAIL": "superuser@brewstack.test", "CRM_ADMIN_EMAIL": "operator@brewstack.test",
        "CRM_PB_PASSWORD": secrets.token_hex(24), "CRM_ADMIN_PASSWORD": secrets.token_hex(24),
        "CRM_PB_KEY": secrets.token_hex(16), "CRM_TOKEN_KEY": secrets.token_hex(16),
        "CRM_WHOLESALE": token, "FORECAST_WHOLESALE": token, "FORECAST_USERNAME": "forecast-fixture",
        "FORECAST_PASSWORD": secrets.token_hex(24),
    }.items():
        p = place / "secrets" / key
        p.write_text(value + "\n")
        env[key+"_SECRET"] = p
    cert, key = place/"tls"/"fixture.pem", place/"tls"/"fixture.key"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", f"/CN={HOSTS[0]}", "-addext", "subjectAltName="+",".join("DNS:"+h for h in HOSTS),
         "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True,
    )
    place.joinpath("ca", "fixture.pem").write_bytes(cert.read_bytes())
    env["PROXY_CERT_FILE"], env["PROXY_KEY_FILE"] = cert, key
    f = place / "stack.env"
    f.write_text("".join(f"{k}='{v}'\n" for k, v in env.items()))
    cmd = [
        "docker", "compose", "--env-file", str(f), "-f", str(ROOT/"compose.yaml"),
        "-f", str(ROOT/"compose.dev.yaml"),
    ]
    print(f"Fixture ready at {place}. No containers started.")
    print("On a disposable Docker host: " + shlex.join(cmd + ["up", "--build", "-d"]))
    print("Set only local test DNS (or use curl --resolve) for the .test names.")


if __name__ == "__main__":
    main()
