#!/usr/bin/env python3
"""Record immutable native image evidence after the exact published-set CI checks."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
REVISION = re.compile(r"[a-f0-9]{40}")
NAMES = {
    "CRM_IMAGE": "dwightmulcahy/brewcrm",
    "FORECAST_IMAGE": "dwightmulcahy/brewforecast",
    "PROXY_IMAGE": "dwightmulcahy/brewstack-proxy",
}
ACCEPT = ", ".join((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
))


def require(condition, message):
    if not condition:
        raise ValueError(message)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url, headers=None):
    with build_opener(NoRedirect).open(Request(url, headers=headers or {}), timeout=30) as response:
        raw = response.read(4 * 1024 * 1024 + 1)
        require(len(raw) <= 4 * 1024 * 1024, "Registry response too large")
        return raw


def token(name):
    raw = fetch("https://ghcr.io/token?" + urlencode({"service": "ghcr.io", "scope": f"repository:{name}:pull"}))
    value = json.loads(raw)["token"]
    require(isinstance(value, str) and value, "No anonymous registry token")
    return value


def manifest(name, digest, bearer):
    require(DIGEST.fullmatch(digest), "Invalid manifest digest")
    raw = fetch(f"https://ghcr.io/v2/{name}/manifests/{digest}",
                {"Authorization": "Bearer " + bearer, "Accept": ACCEPT})
    require("sha256:" + hashlib.sha256(raw).hexdigest() == digest, "Manifest digest mismatch")
    return json.loads(raw)


def inspect_image(ref):
    records = json.loads(subprocess.check_output(["docker", "image", "inspect", ref], text=True))
    record, = records
    return record


def evidence(key, ref, arch, tested_id, revision):
    name = NAMES[key]
    prefix = "ghcr.io/" + name + "@"
    require(ref.startswith(prefix) and DIGEST.fullmatch(ref[len(prefix):]), "Unexpected pinned image")
    require(DIGEST.fullmatch(tested_id) and REVISION.fullmatch(revision), "Invalid tested identity")
    index_digest = ref[len(prefix):]
    bearer = token(name)
    index = manifest(name, index_digest, bearer)
    native = [entry["digest"] for entry in index["manifests"]
              if entry.get("platform", {}).get("os") == "linux"
              and entry["platform"].get("architecture") == arch]
    require(len(native) == 1, "Expected exactly one native manifest")
    platform_digest, = native
    config_digest = manifest(name, platform_digest, bearer)["config"]["digest"]
    require(config_digest == tested_id, "Published native configuration is not the tested image")
    local = inspect_image(ref)
    labels = local["Config"].get("Labels") or {}
    require(local["Id"] == tested_id and (local["Os"], local["Architecture"]) == ("linux", arch)
            and labels.get("org.opencontainers.image.revision") == revision,
            "Local image identity or source revision mismatch")
    return {"image": ref, "platform_manifest": platform_digest, "config_digest": config_digest,
            "source_revision": revision}


def app_revisions(candidates, provenance):
    require(set(candidates) == set(NAMES) - {"PROXY_IMAGE"}, "Invalid app candidate keys")
    require(set(provenance) == set(candidates), "Invalid source provenance keys")
    revisions = {}
    for key, ref in candidates.items():
        require(provenance[key]["image"] == ref, "Candidate/provenance mismatch")
        revisions[key] = provenance[key]["source_revision"]
    return revisions


def receipt(candidates, provenance, proxy, arch, ids, revision, run, attempt, *, proxy_revision=None):
    revisions = app_revisions(candidates, provenance)
    require(arch in ("amd64", "arm64") and REVISION.fullmatch(revision)
            and re.fullmatch(r"[1-9][0-9]*", run) and re.fullmatch(r"[1-9][0-9]*", attempt),
            "Invalid release context")
    refs = dict(candidates, PROXY_IMAGE=proxy)
    require(set(ids) == set(refs), "Incomplete tested identities")
    source = revision if proxy_revision is None else proxy_revision
    require(REVISION.fullmatch(source), "Invalid proxy source revision")
    revisions["PROXY_IMAGE"] = source
    return {
        "schema": 1,
        "purpose": "native CI evidence only; not production approval",
        "architecture": "linux/" + arch,
        "workflow": f"https://github.com/dwightmulcahy/brewstack/actions/runs/{run}/attempts/{attempt}",
        "stack_revision": revision,
        "images": {key: evidence(key, ref, arch, ids[key], revisions[key]) for key, ref in refs.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", required=True, type=Path)
    parser.add_argument("--provenance", required=True, type=Path)
    parser.add_argument("--app-check-only", action="store_true")
    parser.add_argument("--proxy")
    parser.add_argument("--arch", required=True, choices=("amd64", "arm64"))
    parser.add_argument("--crm-id", required=True)
    parser.add_argument("--forecast-id", required=True)
    parser.add_argument("--proxy-id")
    parser.add_argument("--revision", help="stack revision performing the acceptance")
    parser.add_argument("--proxy-revision", help="source revision of an already-published proxy (defaults to stack revision)")
    parser.add_argument("--run")
    parser.add_argument("--attempt")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    candidates = json.loads(args.candidates.read_text())
    provenance = json.loads(args.provenance.read_text())
    ids = dict(CRM_IMAGE=args.crm_id, FORECAST_IMAGE=args.forecast_id)
    if args.app_check_only:
        revisions = app_revisions(candidates, provenance)
        for key, ref in candidates.items():
            evidence(key, ref, args.arch, ids[key], revisions[key])
        print("Native published app identities and revisions verified.")
        return
    require(all((args.proxy, args.proxy_id, args.revision, args.run, args.attempt, args.output)),
            "Incomplete receipt arguments")
    result = receipt(candidates, provenance, args.proxy, args.arch, dict(ids, PROXY_IMAGE=args.proxy_id),
                     args.revision, args.run, args.attempt, proxy_revision=args.proxy_revision)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True)
        stream.write("\n")


if __name__ == "__main__":
    main()
