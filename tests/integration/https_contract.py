#!/usr/bin/env python3
"""Run real BrewCRM/PocketBase → BrewForecast over verified fixture HTTPS.

The script needs an isolated BrewCRM checkout with npm ci and its pinned
PocketBase in PB_BIN, plus BrewForecast on PYTHONPATH with its requirements
installed. Never use production credentials, addresses, or databases.
"""
import argparse
import http.client
import json
import os
import signal
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import threading
import time

import uvicorn
from brewforecast.api import create_app
from brewforecast.db import connection, initialize

# Matches the fixture token in BrewCRM's Playwright launcher; not usable outside
# this synthetic test, which binds a temporary listener on the loopback only.
FIXTURE_TOKEN = "fixture-only-forecast-test-0000000001"
PROJECTION_PATH = "/api/v{version}/wholesale/projection"
FIXTURE_IDENTITY = "e2e-admin@example.com"
FIXTURE_CRM_PASSWORD = "Brewery-tests-pass-26!"


def make_certificates(folder):
    extensions = folder / "server.ext"
    extensions.write_text(
        "subjectAltName=IP:127.0.0.1\n"
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n",
        encoding="utf-8",
    )

    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=folder, check=True, capture_output=True)

    openssl("req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-sha256", "-subj", "/CN=BrewStack isolated CI CA",
            "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
            "-keyout", "root.key", "-out", "root.crt")
    openssl("req", "-new", "-newkey", "rsa:2048", "-nodes",
            "-subj", "/CN=brewstack-ci", "-keyout", "server.key", "-out", "server.csr")
    openssl("x509", "-req", "-in", "server.csr", "-CA", "root.crt", "-CAkey", "root.key",
            "-CAcreateserial", "-days", "1", "-sha256", "-extfile", "server.ext",
            "-out", "server.crt")
    # Go's standard TLS client honors SSL_CERT_FILE. Append instead of replacing
    # public roots; the only additional anchor is this run's disposable CA.
    bundle = folder / "trust.pem"
    public_roots = ssl.get_default_verify_paths().cafile
    bundle.write_bytes(
        (Path(public_roots).read_bytes() + b"\n" if public_roots else b"")
        + (folder / "root.crt").read_bytes()
    )
    return bundle


def seed_database(db):
    initialize(db)
    with connection(db) as conn:
        conn.execute("INSERT INTO beers(name,keg_ml,loss_bps,lead_days,safety_days) "
                     "VALUES('Test IPA',19560,0,7,2)")
        conn.execute("INSERT INTO product_mappings(variant_id,beer_id,serving_ml,channel) "
                     "VALUES('fixture-keg',1,19560,'distribution')")
        conn.execute("""
            INSERT INTO stock_events(event_key,beer_id,stock_type,occurred_at,kind,volume_ml,note,recorded_at)
            VALUES('test',1,'draft','2026-01-01T00:00:00Z','count',78240,'test','2026-01-01T00:00:00Z')
        """)


def projection(port, version, context, *, host="127.0.0.1", token=FIXTURE_TOKEN, request_header=True):
    headers = {"Content-Type": "application/json"}
    if request_header:
        headers["X-BrewForecast-Request"] = "1"
    if token:
        headers["Authorization"] = "Bearer " + token
    with_https = http.client.HTTPSConnection(host, port, timeout=5, context=context)
    try:
        with_https.request("POST", PROJECTION_PATH.format(version=version), b'{"events":[]}', headers)
        response = with_https.getresponse()
        return response.status, json.loads(response.read())
    finally:
        with_https.close()


def verify_boundaries(port, bundle):
    trusted = ssl.create_default_context(cafile=str(bundle))
    for context, host in (
        (ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT), "127.0.0.1"),
        (trusted, "localhost"),
    ):
        try:
            projection(port, 1, context, host=host)
        except ssl.SSLCertVerificationError:
            pass
        else:
            raise AssertionError("TLS accepted an untrusted certificate or incorrect hostname")
    for version in (1, 2):
        code, body = projection(port, version, trusted)
        assert (code, body["version"]) == (200, version)
        assert projection(port, version, trusted, token=None)[0] == 401
        assert projection(port, version, trusted, token="wrong-fixture-token")[0] == 401
        assert projection(port, version, trusted, request_header=False)[0] == 403


def unused_loopback_ports(count):
    sockets = []
    try:
        for _ in range(count):
            sock = socket.socket()
            sockets.append(sock)
            sock.bind(("127.0.0.1", 0))
        return [sock.getsockname()[1] for sock in sockets]
    finally:
        for sock in sockets:
            sock.close()


def crm_environment(port, *, bundle=None):
    crm_port, mock_port = unused_loopback_ports(2)
    env = {
        **os.environ, "E2E_FORECAST_URL": f"https://127.0.0.1:{port}",
        "E2E_PORT": str(crm_port), "E2E_MOCK_PORT": str(mock_port),
        "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
    }
    if bundle is not None:
        env["SSL_CERT_FILE"] = str(bundle)
    return env


def verify_crm_rejects_untrusted_service(crm, port):
    """Real PocketBase must give no forecast when its OS trust lacks the fixture CA."""
    env = crm_environment(port)
    process = subprocess.Popen(
        ["node", "tests/e2e/start.mjs"], cwd=crm, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, start_new_session=True,
    )

    def call(method, path, data=None, token=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = token
        client = http.client.HTTPConnection("127.0.0.1", int(env["E2E_PORT"]), timeout=15)
        try:
            client.request(method, path, json.dumps(data) if data is not None else None, headers)
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and process.poll() is None:
            try:
                if call("GET", "/health")[0] == 200:
                    break
            except (ConnectionError, TimeoutError):
                pass
            time.sleep(0.05)
        else:
            raise RuntimeError("Fixture PocketBase did not start")
        code, auth = call("POST", "/api/collections/users/auth-with-password", {
            "identity": FIXTURE_IDENTITY, "password": FIXTURE_CRM_PASSWORD,
        })
        assert code == 200, "Fixture BrewCRM authentication failed"
        for version in (1, 2):
            code, result = call("POST", "/api/crm/v1/wholesale", {"version": version}, auth["token"])
            assert (code, result) == (200, {"status": "unavailable"}), (
                "BrewCRM returned forecast data without a trusted certificate"
            )
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)


def run(crm):
    playwright = crm / "node_modules" / ".bin" / "playwright"
    pocketbase = Path(os.environ.get("PB_BIN", ""))
    if not playwright.is_file() or not pocketbase.is_absolute() or not os.access(pocketbase, os.X_OK):
        raise RuntimeError("Run npm ci in BrewCRM and set PB_BIN to the absolute path of its verified binary")
    # Never inherit live service configuration, client secrets, proxy URLs, or
    # custom trust paths from the machine running this synthetic fixture.
    safe_keys = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "PB_BIN", "CI", "PW_CHROMIUM_PATH")
    safe_env = {key: os.environ[key] for key in safe_keys if key in os.environ}
    os.environ.clear()
    os.environ.update(safe_env)
    os.environ["BREWFORECAST_WHOLESALE_TOKEN"] = FIXTURE_TOKEN
    with tempfile.TemporaryDirectory(prefix="brewstack-https-") as temporary, socket.socket() as listener:
        folder = Path(temporary)
        bundle = make_certificates(folder)
        db = folder / "forecast.sqlite"
        seed_database(db)
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        app = create_app(db, credentials=("fixture", "fixture-only-password"))
        server = uvicorn.Server(uvicorn.Config(
            app, log_level="warning", access_log=False,
            ssl_certfile=folder / "server.crt", ssl_keyfile=folder / "server.key",
        ))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.05)
            if not server.started:
                raise RuntimeError("Fixture BrewForecast did not start")
            verify_boundaries(port, bundle)
            verify_crm_rejects_untrusted_service(crm, port)
            subprocess.run(
                [str(playwright), "test", "-c", "playwright.e2e.config.mjs",
                 "22-forecast", "--timeout=120000"],
                cwd=crm, check=True,
                env=crm_environment(port, bundle=bundle),
            )
            with connection(db) as conn:
                assert tuple(conn.execute("SELECT count(*),sum(volume_ml) FROM stock_events").fetchone()) == (1, 78240)
                assert conn.execute("SELECT count(*) FROM wholesale_reservations").fetchone()[0] == 0
        finally:
            server.should_exit = True
            thread.join(10)
        if thread.is_alive():
            raise RuntimeError("Fixture BrewForecast failed to stop")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--crm-checkout", required=True, type=Path)
    run(parser.parse_args().crm_checkout.resolve())
