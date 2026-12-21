import contextlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
CADDY = os.environ.get("CADDY_BIN") or shutil.which("caddy")
CRM = "crm.brewstack.test"
FORECAST = "forecast.brewstack.test"
API = "forecast-api.brewstack.test"


class Echo(BaseHTTPRequestHandler):
    def do_POST(self):
        self.do_GET()

    def do_GET(self):
        length = int(self.headers.get("content-length", "0"))
        if length:
            self.rfile.read(length)
        if self.headers.get("x-fixture-redirect") == "yes":
            self.send_response(302)
            self.send_header("Location", "http://fixture.invalid/")
            self.end_headers()
            return
        payload = json.dumps({
            "backend": self.server.backend,
            "path": self.path,
            "authorization": self.headers.get("authorization"),
            "forwarded": self.headers.get("forwarded"),
            "real_ip": self.headers.get("x-real-ip"),
            "x_forwarded_for": self.headers.get("x-forwarded-for"),
            "x_forwarded_proto": self.headers.get("x-forwarded-proto"),
        }).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


def spare_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipUnless(CADDY, "Caddy binary required for live proxy verification")
class TestProxy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        resources = contextlib.ExitStack()
        cls.addClassCleanup(resources.close)
        work = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        ports = {}
        for service in ("crm", "forecast"):
            stub = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
            stub.backend = service
            threading.Thread(target=stub.serve_forever, daemon=True).start()
            resources.callback(stub.server_close)
            resources.callback(stub.shutdown)
            ports[service] = stub.server_port
        cert, key = work / "cert.pem", work / "key.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-subj", f"/CN={CRM}", "-addext", f"subjectAltName=DNS:{CRM},DNS:{FORECAST},DNS:{API}",
             "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True,
        )
        cls.public, cls.private, health = spare_port(), spare_port(), spare_port()
        conf = ROOT.joinpath("config/proxy/Caddyfile").read_text()
        substitutions = {
            "/run/secrets/proxy_cert": str(cert), "/run/secrets/proxy_key": str(key),
            "brewcrm:8080": f'127.0.0.1:{ports["crm"]}', "brewforecast:8080": f'127.0.0.1:{ports["forecast"]}',
            ":8443": f":{cls.public}", ":9443": f":{cls.private}", ":8888": f":{health}",
        }
        for a, b in substitutions.items():
            conf = conf.replace(a, b)
        config = work / "Caddyfile"
        config.write_text(conf)
        cls.ctx = ssl.create_default_context(cafile=str(cert))
        env = {**os.environ, "XDG_CONFIG_HOME": str(work), "XDG_DATA_HOME": str(work),
               "CRM_HOST": CRM, "FORECAST_HOST": FORECAST, "FORECAST_API_HOST": API}
        proc = subprocess.Popen(
            [CADDY, "run", "--config", str(config), "--adapter", "caddyfile"],
            cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

        def stop():
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()

        resources.callback(stop)
        for _ in range(100):
            if proc.poll() is not None:
                raise RuntimeError(proc.communicate()[1])
            try:
                with socket.create_connection(("127.0.0.1", health), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            raise RuntimeError("Caddy fixture did not become ready")

    def request(self, host, port, path, method="GET", body=b"", headers=None, ctx=None):
        raw = socket.create_connection(("127.0.0.1", port), timeout=4)
        with raw, (ctx or self.ctx).wrap_socket(raw, server_hostname=host) as sock:
            conn = http.client.HTTPConnection(host, port, timeout=4)
            conn.sock = sock
            conn.request(method, path, body, headers or {})
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read()

    def test_public_hosts_and_security_headers(self):
        for hostname, backend in ((CRM, "crm"), (FORECAST, "forecast")):
            with self.subTest(hostname=hostname):
                status, headers, body = self.request(hostname, self.public, "/")
                self.assertEqual(status, 200)
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(json.loads(body)["backend"], backend)
        self.assertNotEqual(self.request(API, self.public, "/")[0], 200)

    def test_projection_routes_and_public_wholesale_denied(self):
        for version in (1, 2):
            base = f"/api/v{version}/wholesale"
            self.assertEqual(self.request(FORECAST, self.public, base + "/projection", "POST")[0], 404)
            self.assertEqual(self.request(FORECAST, self.public, base + "/reservations", "POST")[0], 404)
            self.assertEqual(self.request(API, self.private, base + "/projection")[0], 404)
            self.assertEqual(self.request(API, self.private, base + "/reservations", "POST")[0], 404)
            status, _, body = self.request(API, self.private, base + "/projection", "POST", b"{}",
                                           {"Authorization": "Bearer synthetic", "Forwarded": "for=bogus",
                                            "X-Real-IP": "bogus", "X-Forwarded-For": "bogus"})
            echo = json.loads(body)
            self.assertEqual(status, 200)
            self.assertEqual(echo["authorization"], "Bearer synthetic")
            self.assertIsNone(echo["forwarded"])
            self.assertIsNone(echo["real_ip"])
            self.assertNotIn("bogus", echo["x_forwarded_for"])
            self.assertEqual(echo["x_forwarded_proto"], "https")

    def test_private_upstream_redirect_fails_closed(self):
        status, headers, _ = self.request(API, self.private, "/api/v2/wholesale/projection", "POST",
                                          headers={"X-Fixture-Redirect": "yes"})
        self.assertEqual(status, 502)
        self.assertNotIn("Location", headers)

    def test_untrusted_certificate_fails(self):
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.request(CRM, self.public, "/", ctx=ssl.create_default_context())


if __name__ == "__main__":
    unittest.main()
