#!/usr/bin/env python3
"""Exercise a synthetic BrewStack Compose project, never a live installation."""
import argparse
import base64
import http.client
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import ssl
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile

import resource_sample

ROOT = Path(__file__).resolve().parents[2]
NAMES = ("brewcrm", "brewforecast", "brewforecast-worker", "brew-proxy")
CRM, FORECAST, PRIVATE = ("crm.brewstack.test", "forecast.brewstack.test", "forecast-api.brewstack.test")
ACCOUNTS = "/api/collections/accounts/records"
PROJECTION = "/api/crm/v1/wholesale"


def require(valid, message):
    if not valid:
        raise RuntimeError(message)


IMAGE_REPOS = {
    "CRM_IMAGE": "ghcr.io/dwightmulcahy/brewcrm",
    "FORECAST_IMAGE": "ghcr.io/dwightmulcahy/brewforecast",
    "PROXY_IMAGE": "ghcr.io/dwightmulcahy/brewstack-proxy",
}
SERVICE_IMAGES = dict(zip(NAMES, ("CRM_IMAGE", "FORECAST_IMAGE", "FORECAST_IMAGE", "PROXY_IMAGE")))


def checked_pin(key, value):
    repo = IMAGE_REPOS[key]
    require(isinstance(value, str) and re.fullmatch(re.escape(repo) + r"@sha256:[a-f0-9]{64}", value),
            f"{key} must be an exact digest from {repo}")
    return value


def candidate_pins(path, proxy):
    if path is None:
        require(not proxy, "A proxy digest requires a candidate app set")
        return {}
    pins = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(pins, dict) and set(pins) == {"CRM_IMAGE", "FORECAST_IMAGE"},
            "A candidate file must contain only the two app image digests")
    if proxy:
        pins["PROXY_IMAGE"] = proxy
    return {key: checked_pin(key, value) for key, value in pins.items()}


def env():
    allowed = ("PATH", "HOME", "LANG", "LC_ALL", "XDG_RUNTIME_DIR", "TMPDIR")
    result = {name: os.environ[name] for name in allowed if name in os.environ}
    result["DOCKER_HOST"] = "unix:///var/run/docker.sock"
    return result


def execute(*args, capture=False):
    return subprocess.run(args, cwd=ROOT, env=env(), check=True, text=True, capture_output=capture).stdout


class LocalHTTPS(http.client.HTTPSConnection):
    """Bind the transport to localhost without disabling TLS hostname checks."""
    def connect(self):
        sock = socket.create_connection(("127.0.0.1", self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


class Fixture:
    def __init__(self, place, arch, pins, proxy_revision=None):
        self.place, self.arch, self.pins = place, arch, pins
        self.proxy_revision = proxy_revision
        self.vars = {}
        self.images = {}
        dotenv = place / "stack.env"
        for line in dotenv.read_text().splitlines():
            m = re.fullmatch(r"([A-Z0-9_]+)='([^'\r\n]*)'", line)
            require(m and m[1] not in self.vars, "Invalid synthetic fixture environment")
            self.vars[m[1]] = m[2]
        require(self.vars["COMPOSE_PROJECT_NAME"] == place.name and self.vars["HTTPS_BIND"] == "127.0.0.1",
                "Refusing to use a non-local project")
        self.port = int(self.vars["HTTPS_PORT"])
        self.trust = ssl.create_default_context(cafile=self.vars["PROXY_CERT_FILE"])
        self.command = ("docker", "compose", "--project-name", place.name, "--env-file", str(dotenv),
                        "-f", str(ROOT / "compose.yaml"))
        if pins:
            self.vars.update(pins)
            self.write_env()
        else:
            self.command += ("-f", str(ROOT / "compose.dev.yaml"))

    def write_env(self):
        (self.place / "stack.env").write_text(
            "".join(f"{key}='{value}'\n" for key, value in self.vars.items()), encoding="utf-8")

    def prepare_images(self):
        if not self.pins:
            self.compose("--parallel", "1", "build", "brewcrm", "brewforecast", "brew-proxy")
            return
        for image in self.pins.values():
            execute("docker", "pull", image)
        if "PROXY_IMAGE" not in self.pins:
            labels = []
            if self.proxy_revision:
                labels = ["--label", f"org.opencontainers.image.revision={self.proxy_revision}",
                          "--label", "org.opencontainers.image.source=https://github.com/dwightmulcahy/brewstack"]
            execute("docker", "build", *labels, "--tag", self.vars["PROXY_IMAGE"], str(ROOT / "proxy-image"))

    def compose(self, *args, capture=False):
        return execute(*self.command, *args, capture=capture)

    def secret(self, key):
        source = Path(self.vars[key]).resolve()
        require(source.is_relative_to(self.place), "Refusing a credential outside the fixture")
        return source.read_text().strip()

    def expect(self, expected, host, path, *, method="GET", data=None, auth=None, csrf=False, trust=None):
        h = {}
        if auth:
            h["Authorization"] = auth
        if data is not None:
            h["Content-Type"] = "application/json"
        if csrf:
            h["X-BrewForecast-Request"] = "1"
        c = LocalHTTPS(host, self.port, timeout=16, context=trust or self.trust)
        try:
            c.request(method, path, json.dumps(data) if data is not None else None, h)
            response = c.getresponse()
            raw = response.read()
            require(response.status in expected if isinstance(expected, tuple) else response.status == expected,
                    f"{host}{path} returned {response.status}, not {expected}")
            return json.loads(raw) if response.headers.get_content_type() == "application/json" else None
        finally:
            c.close()

    def crm_token(self):
        return self.expect(200, CRM, "/api/collections/users/auth-with-password", method="POST",
                           data={"identity": self.secret("CRM_ADMIN_EMAIL_SECRET"),
                                 "password": self.secret("CRM_ADMIN_PASSWORD_SECRET")})["token"]

    def inspect(self):
        state = {}
        networks_by_service = {
            "brewcrm": {"crm_backend", "crm_egress"},
            "brewforecast": {"forecast_backend"},
            "brewforecast-worker": {"worker_isolated"},
            "brew-proxy": {"proxy_ingress", "crm_backend", "forecast_backend"},
        }
        for service in NAMES:
            cid = self.compose("ps", "-q", service, capture=True).strip()
            require(cid, f"{service} is not running")
            state[service] = cid
            c, = json.loads(execute("docker", "inspect", cid, capture=True))
            image, = json.loads(execute("docker", "image", "inspect", c["Image"], capture=True))
            image_id = image["Id"]
            require(re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) and c["Image"] == image_id,
                    f"{service} did not resolve to an immutable local image")
            require(self.images.setdefault(service, image_id) == image_id,
                    f"{service} changed images during the test")
            pin = self.pins.get(SERVICE_IMAGES[service])
            if pin:
                pinned, = json.loads(execute("docker", "image", "inspect", pin, capture=True))
                require(pinned["Id"] == image_id, f"{service} did not start the pulled digest")
            cfg = c["HostConfig"]
            require((image["Os"], image["Architecture"]) == ("linux", self.arch), f"{service} image is not native")
            require(cfg["ReadonlyRootfs"] and not cfg["Privileged"] and "ALL" in cfg["CapDrop"],
                    f"{service} lost runtime hardening")
            require(any(x.startswith("no-new-privileges") for x in cfg["SecurityOpt"]),
                    f"{service} can acquire new privileges")
            require(c["Config"]["User"].split(":")[0] not in {"", "root", "0"}, f"{service} runs as root")
            require(c["State"]["Health"]["Status"] == "healthy", f"{service} is not healthy")
            bindings = cfg["PortBindings"] or {}
            expected = {"8443/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(self.port)}]} if service == "brew-proxy" else {}
            require(bindings == expected, f"{service} published unexpected host ports")
            expected_networks = {f"{self.place.name}_{net}" for net in networks_by_service[service]}
            require(set(c["NetworkSettings"]["Networks"]) == expected_networks, f"{service} is not isolated")
            for mount in c["Mounts"]:
                where = mount["Destination"]
                require(where != "/var/run/docker.sock", f"{service} has Docker control")
                if where.startswith("/run/secrets/"):
                    require(not mount["RW"] and service != "brewforecast-worker",
                            f"{service} received an unexpected writable or application secret mount")
        return state

    def verify_status(self):
        status_tool = ROOT / "scripts/status.py"
        if not status_tool.is_file():
            return
        report = json.loads(execute(
            sys.executable, str(status_tool), "--project", self.place.name,
            "--compose-file", str(ROOT / "compose.yaml"), "--env-file", str(self.place / "stack.env"),
            "--certificate", self.vars["PROXY_CERT_FILE"], capture=True,
        ))
        require(report["stack"]["status"] == "healthy" and set(report["stack"]["services"]) == set(NAMES),
                "Read-only stack diagnostics do not match observed runtime")
        require(report["certificate"]["status"] == "expiration-only",
                "Status could not report the fixture certificate expiration")

    def sample_resources(self, cold_start_ms, containers):
        crm = self.crm_token()
        pair = self.secret("FORECAST_USERNAME_SECRET") + ":" + self.secret("FORECAST_PASSWORD_SECRET")
        forecast = "Basic " + base64.b64encode(pair.encode()).decode()

        def crm_health():
            self.expect(200, CRM, "/health")
            return True

        def projection():
            result = self.expect(200, CRM, PROJECTION, method="POST", data={"version": 2}, auth=crm)
            return result["status"] == "stale-pos" and result["data"]["version"] == 2

        probes = {
            "crm_health": crm_health,
            "forecast_beers": lambda: isinstance(self.expect(200, FORECAST, "/api/beers", auth=forecast), list),
            "crm_projection_v2": projection,
        }
        report = resource_sample.sample(cold_start_ms, containers, probes, env())
        report["mixed_requests"] = resource_sample.sample_mixed(probes)
        return report

    def recovery_drill(self, verify_recovered):
        """Back up running candidates, then start them on separate restored data."""
        require(self.pins, "Recovery needs an exact app digest set")
        bundle = self.place / "bundle"
        bundle.mkdir(mode=0o700)
        pb_user = self.expect(200, CRM, "/api/collections/_superusers/auth-with-password",
                              method="POST", data={"identity": self.secret("CRM_PB_EMAIL_SECRET"),
                                                   "password": self.secret("CRM_PB_PASSWORD_SECRET")})
        filename = "brewstack-recovery.zip"
        self.expect((200, 204), CRM, "/api/backups", method="POST",
                    data={"name": filename}, auth=pb_user["token"])
        crm_backup = Path(self.vars["CRM_DATA_DIR"]) / "backups" / filename
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            try:
                with zipfile.ZipFile(crm_backup) as archive:
                    require("data.db" in archive.namelist() and archive.testzip() is None,
                            "BrewCRM backup did not contain a complete native database")
                break
            except (FileNotFoundError, zipfile.BadZipFile):
                time.sleep(0.25)
        else:
            raise RuntimeError("CRM native ZIP did not become available")
        shutil.copyfile(crm_backup, bundle / "brewcrm.zip")
        (bundle / "brewcrm.zip").chmod(0o600)

        for action in ("backup", "verify"):
            self.compose("exec", "-T", "brewforecast-worker", "/opt/venv/bin/python", "-m",
                         "brewforecast.backup", action, "/backups/acceptance.sqlite3",
                         "--database", "/data/brewforecast.sqlite3")
        forecast_backup = bundle / "brewforecast.sqlite3"
        shutil.copyfile(Path(self.vars["FORECAST_BACKUP_DIR"]) / "acceptance.sqlite3", forecast_backup)
        forecast_backup.chmod(0o600)
        with sqlite3.connect(forecast_backup.as_uri() + "?mode=ro&immutable=1", uri=True) as db:
            schema, = db.execute("PRAGMA user_version").fetchone()
        common = ("--crm-version", self.pins["CRM_IMAGE"].split("@")[1].replace(":", "-", 1),
                  "--forecast-version", self.pins["FORECAST_IMAGE"].split("@")[1].replace(":", "-", 1),
                  "--forecast-schema", str(schema))
        tool = str(ROOT / "scripts/backup-bundle.py")
        execute(sys.executable, tool, "seal", str(bundle), *common)
        execute(sys.executable, tool, "verify", str(bundle), *common)
        reference = self.place / "brewstack-drill-reference"
        target = self.place / "brewstack-drill-candidate"
        for output in (reference, target):
            execute(sys.executable, tool, "restore-drill", str(bundle), str(output), *common)
        execute(sys.executable, str(ROOT / "scripts/verify-migration.py"), str(reference), str(target),
                "--offline-confirmed")

        before = {key: self.vars[key] for key in ("CRM_DATA_DIR", "FORECAST_DATA_DIR", "FORECAST_BACKUP_DIR")}
        isolated_backups = self.place / "restored-backups"
        isolated_backups.mkdir(mode=0o700)
        self.compose("down", "--volumes", "--remove-orphans")
        self.vars.update(CRM_DATA_DIR=target / "brewcrm", FORECAST_DATA_DIR=target / "brewforecast",
                         FORECAST_BACKUP_DIR=isolated_backups)
        self.write_env()
        self.compose("up", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "180")
        self.inspect()
        verify_recovered()
        # Undo only the fixture path switch. Never try an older binary on newer data.
        self.compose("down", "--volumes", "--remove-orphans")
        self.vars.update(before)
        self.write_env()
        self.compose("up", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "180")
        self.inspect()
        verify_recovered()
        print("Native app backups restored into separate mounts; both apps verified before and after path rollback.")

    def verify(self):
        for host in (CRM, FORECAST):
            self.expect(200, host, "/health")
        try:
            self.expect(200, CRM, "/health", trust=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
        except ssl.SSLCertVerificationError:
            pass
        else:
            raise RuntimeError("Proxy was trusted without the fixture CA")
        self.expect(401, FORECAST, "/api/beers")
        self.expect((401, 403), CRM, PROJECTION, method="POST", data={})
        crm = self.crm_token()
        pair = self.secret("FORECAST_USERNAME_SECRET") + ":" + self.secret("FORECAST_PASSWORD_SECRET")
        forecast = "Basic " + base64.b64encode(pair.encode()).decode()
        bearer = "Bearer " + self.secret("CRM_WHOLESALE_SECRET")
        for ver in (1, 2):
            path = f"/api/v{ver}/wholesale/projection"
            self.expect(404, FORECAST, path, method="POST", data={"events": []}, auth=bearer, csrf=True)
            result = self.expect(200, CRM, PROJECTION, method="POST", data={"version": ver}, auth=crm)
            require(result["status"] == "stale-pos" and result["data"]["version"] == ver,
                    f"CRM could not reach private HTTPS projection v{ver}")
        self.expect(404, FORECAST, "/api/v2/wholesale/reservations", method="POST", data={}, auth=bearer, csrf=True)
        self.expect(404, PRIVATE, "/api/v1/wholesale/projection", method="POST", data={"events": []}, auth=bearer, csrf=True)

        account = self.expect((200, 201), CRM, ACCOUNTS, method="POST",
                              data={"name": "Synthetic BrewStack account", "type": "bar"}, auth=crm)
        beer = self.expect(201, FORECAST, "/api/beers", method="POST",
                           data={"name": "Synthetic BrewStack beer"}, auth=forecast, csrf=True)

        def verify_account(token):
            row = self.expect(200, CRM, ACCOUNTS + "/" + account["id"], auth=token)
            require(row["name"] == account["name"], "CRM lost the fixture account")

        def verify_beer():
            rows = self.expect(200, FORECAST, "/api/beers", auth=forecast)
            require(any(r["id"] == beer["id"] and r["name"] == beer["name"] for r in rows), "Forecast lost the fixture beer")

        self.compose("stop", "brewforecast")
        verify_account(crm)
        result = self.expect(200, CRM, PROJECTION, method="POST", data={"version": 2}, auth=crm)
        require(result == {"status": "unavailable"}, "CRM fabricated availability during a Forecast outage")
        self.compose("up", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "180", "brewforecast")
        self.compose("stop", "brewcrm")
        verify_beer()
        self.compose("restart", "brewforecast")
        self.compose("up", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "180")
        original = self.inspect()
        self.compose("up", "--force-recreate", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "180")
        recreated = self.inspect()
        require(all(original[s] != recreated[s] for s in NAMES), "Some containers were not recreated")
        verify_account(self.crm_token())
        verify_beer()
        if self.pins:
            def verify_recovered():
                verify_account(self.crm_token())
                verify_beer()
            self.recovery_drill(verify_recovered)


def run(args):
    require(platform.system() == "Linux" and platform.machine() == {"amd64": "x86_64", "arm64": "aarch64"}[args.arch],
            "This runner does not have the requested native Linux architecture")
    pins = candidate_pins(args.candidate_set, args.proxy_image)
    if args.proxy_revision:
        require(pins and "PROXY_IMAGE" not in pins, "Release revision requires a locally built candidate proxy")
        require(re.fullmatch(r"[0-9a-f]{40}", args.proxy_revision)
                and execute("git", "rev-parse", "HEAD", capture=True).strip() == args.proxy_revision,
                "Release revision must match the checked-out commit")
    if pins:
        require(args.crm is None and args.forecast is None, "Candidate mode rejects source app checkouts")
        fixture_args = ("--image-fixture",)
    else:
        require(args.crm and args.forecast, "Source mode requires both checkouts")
        fixture_args = ("--crm", str(args.crm), "--forecast", str(args.forecast))
    execute("docker", "version")
    prep = execute(sys.executable, str(ROOT / "scripts/dev-config.py"), *fixture_args, capture=True)
    marker = re.search(r"^Fixture ready at (.+)\. No containers started\.$", prep, re.MULTILINE)
    require(marker is not None, "Fixture generator did not return a local path")
    place = Path(marker[1]).resolve(strict=True)
    require(place.parent == Path(tempfile.gettempdir()).resolve() and place.name.startswith("brewstack-dev-"),
            "Refusing a directory outside synthetic temporary storage")
    stack = None
    try:
        stack = Fixture(place, args.arch, pins, args.proxy_revision)
        stack.compose("config", "--quiet")
        stack.prepare_images()
        started = time.monotonic()
        stack.compose("up", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "180")
        cold_start_ms = resource_sample.duration_ms(started, time.monotonic())
        containers = stack.inspect()
        stack.verify_status()
        if args.resource_output:
            report = stack.sample_resources(cold_start_ms, containers)
            args.resource_output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        stack.verify()
        if args.github_output:
            aliases = {"brewcrm": "crm_image", "brewforecast": "forecast_image", "brew-proxy": "proxy_image"}
            with args.github_output.open("a", encoding="utf-8") as outputs:
                for service, label in aliases.items():
                    outputs.write(f"{label}={stack.images[service]}\n")
        for key, digest in pins.items():
            print(f"Tested exact {key}: {digest}")
        if pins and "PROXY_IMAGE" not in pins:
            print("Proxy built locally; this is not full published-set acceptance.")
        print(f"Native linux/{args.arch} Compose smoke passed: TLS, auth, routing, outages, restart and recreation.")
    except BaseException:
        if stack:
            try:
                stack.compose("ps", "--all")
            except subprocess.CalledProcessError:
                pass
        raise
    finally:
        if stack:
            stack.compose("down", "--volumes", "--remove-orphans")
        shutil.rmtree(place)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--crm", type=Path)
    parser.add_argument("--forecast", type=Path)
    parser.add_argument("--candidate-set", type=Path, help="test published app digests, not source builds")
    parser.add_argument("--proxy-image", help="also test the published BrewStack proxy by digest")
    parser.add_argument("--proxy-revision", help="label a locally built proxy with the checked-out commit")
    parser.add_argument("--arch", choices=("amd64", "arm64"), required=True)
    parser.add_argument("--resource-output", type=Path, help="write bounded synthetic numeric samples only")
    parser.add_argument("--github-output", type=Path, help="append only validated immutable local image IDs")
    run(parser.parse_args())
