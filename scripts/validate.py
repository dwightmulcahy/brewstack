#!/usr/bin/env python3
"""Validate rendered BrewStack Compose without contacting the Docker daemon."""
import argparse
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$", re.ASCII)
IMAGE = re.compile(r"[^\s@]+(?::v?\d+\.\d+\.\d+(?:[-.][\w.-]+)?|@sha256:[a-f0-9]{64})$", re.ASCII)
EXPECTED = {
    "brewcrm": {"crm_pb_email", "crm_pb_password", "crm_pb_key", "crm_admin_email",
                "crm_admin_password", "crm_token_key", "crm_wholesale_token"},
    "brewforecast": {"forecast_username", "forecast_password", "forecast_wholesale_token"},
    "brewforecast-worker": set(),
    "brew-proxy": {"proxy_cert", "proxy_key"},
}


def verify(model, pos=False):
    services = model["services"]
    if set(services) != EXPECTED.keys():
        raise ValueError("unexpected services")
    for name, service in services.items():
        image = service.get("image", "")
        if not IMAGE.fullmatch(image) or re.search(r":latest(?:@|$)", image, re.I):
            raise ValueError(f"{name}: require an exact version or digest, not latest")
        uid, _, gid = service.get("user", "").partition(":")
        if any(not x.isdecimal() or int(x) <= 0 for x in (uid, gid)):
            raise ValueError(f"{name}: require positive numeric UID and GID")
        if not service.get("read_only") or service.get("cap_drop") != ["ALL"]:
            raise ValueError(f"{name}: runtime hardening missing")
        if any(service.get(k) for k in ("build", "privileged", "cap_add", "network_mode", "pid", "ipc", "devices", "env_file")):
            raise ValueError(f"{name}: unexpected host privilege or deployment configuration")
        if "no-new-privileges:true" not in service.get("security_opt", []):
            raise ValueError(f"{name}: privilege escalation protection missing")
        labels = service.get("labels", {})
        if (labels.get("updock.enable") not in ("true", "false")
                or labels.get("updock.monitor-only") != "true" or labels.get("updock.protected") != "true"):
            raise ValueError(f"{name}: Updock discovery must be explicit and modification must remain blocked")
        ports = service.get("ports", [])
        if (name != "brew-proxy" and ports) or (
            name == "brew-proxy" and (len(ports) != 1 or ports[0]["target"] != 8443 or
                                      not ports[0].get("host_ip"))
        ):
            raise ValueError(f"{name}: unexpected published ports")
        names = {s["source"] for s in service.get("secrets", [])}
        extra = {"forecast_loyverse"} if pos and name == "brewforecast-worker" else set()
        if names != EXPECTED[name] | extra:
            raise ValueError(f"{name}: unexpected secret mounts")
        for v in service.get("volumes", []):
            if v.get("type") != "bind" or v.get("bind", {}).get("create_host_path") is not False:
                raise ValueError(f"{name}: unsafe bind mount")
            if v["source"] in ("/", "/var/run", "/run") or v["source"].endswith("/docker.sock"):
                raise ValueError(f"{name}: forbidden host mount")
    hosts = services["brew-proxy"]["environment"]
    names = [hosts[k] for k in ("CRM_HOST", "FORECAST_HOST", "FORECAST_API_HOST")]
    if len(set(names)) != 3 or not all(HOST.fullmatch(s) for s in names):
        raise ValueError("provide three distinct lowercase DNS hostnames")
    api_url = services["brewcrm"]["environment"]["BREWFORECAST_URL"]
    if api_url != f"https://{names[2]}:9443":
        raise ValueError("the private integration must use its HTTPS hostname")
    networks = model["networks"]
    for name in ("crm_backend", "forecast_backend", "worker_isolated"):
        if not networks[name].get("internal"):
            raise ValueError(f"{name}: backend network must be internal")
    membership = {
        "brewcrm": {"crm_backend", "crm_egress"},
        "brewforecast": {"forecast_backend"},
        "brewforecast-worker": {"worker_isolated", "worker_egress"} if pos else {"worker_isolated"},
        "brew-proxy": {"crm_backend", "forecast_backend", "proxy_ingress"},
    }
    if any(set(services[k]["networks"]) != v for k, v in membership.items()):
        raise ValueError("unexpected network membership")
    if services["brewforecast"]["image"] != services["brewforecast-worker"]["image"]:
        raise ValueError("Forecast web and worker must use the same image")
    for name in ("brewcrm", "brewforecast", "brewforecast-worker"):
        if any(not Path(v["source"]).is_absolute() for v in services[name].get("volumes", [])):
            raise ValueError(f"{name}: use absolute host mounts")
    for path in model["secrets"].values():
        if not Path(path["file"]).is_absolute():
            raise ValueError("use absolute host secret paths")


def verify_compatibility(model, config):
    services = model["services"]
    actual = (services["brewcrm"]["image"], services["brewforecast"]["image"])
    proxy = services["brew-proxy"]["image"]
    for incompatible in config["known_incompatible"]:
        if any(image.split("@", 1)[0] == incompatible["image"] for image in (*actual, proxy)):
            raise ValueError(f'{incompatible["image"]}: {incompatible["reason"]}')
    if not any(
        (pair["crm_image"], pair["forecast_image"]) == actual
        and pair.get("proxy_image") == proxy
        and all(re.search(r"@sha256:[a-f0-9]{64}$", image) for image in (*actual, proxy))
        and set(config["required_projection_versions"]) <= set(pair["projection_versions"])
        and set(config["expected_architectures"]) <= set(pair["architectures"])
        for pair in config["approved_pairs"]
    ):
        raise ValueError("this app/proxy image set has not been approved for BrewStack")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--compose-bin", help="standalone Compose executable; otherwise use docker compose")
    parser.add_argument("--pos", action="store_true")
    parser.add_argument("--model-only", action="store_true",
                        help="verify config structure only, without approving it for production")
    args = parser.parse_args()
    binary = [args.compose_bin] if args.compose_bin else ["docker", "compose"]
    files = ["-f", str(ROOT / "compose.yaml")]
    if args.pos:
        files += ["-f", str(ROOT / "compose.pos.yaml")]
    try:
        result = subprocess.run(
            binary + ["--env-file", args.env_file] + files + ["config", "--format", "json"],
            check=True, capture_output=True, text=True,
        )
        model = json.loads(result.stdout)
        verify(model, args.pos)
        if not args.model_only:
            verify_compatibility(model, json.loads((ROOT / "config/compatibility.json").read_text()))
    except subprocess.CalledProcessError:
        parser.exit(1, "Compose rejected the configuration. Check required variables and Compose version.\n")
    except (OSError, ValueError, KeyError, TypeError) as e:
        parser.exit(1, f"Configuration rejected: {e}\n")
    label = "Compose model" if args.model_only else "Production Compose configuration"
    print(f"{label} validated (runtime not contacted).")


if __name__ == "__main__":
    main()
