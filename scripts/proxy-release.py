#!/usr/bin/env python3
"""Only publish the native proxy image archives tested by release CI."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler

REPO = "ghcr.io/dwightmulcahy/brewstack-proxy"
NAME = "dwightmulcahy/brewstack-proxy"
SOURCE = "https://github.com/dwightmulcahy/brewstack"
ARCHES = ("amd64", "arm64")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
REVISION = re.compile(r"[a-f0-9]{40}")
VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def version(value):
    require(len(value) <= 40 and VERSION.fullmatch(value), "Use a new numeric MAJOR.MINOR.PATCH tag")
    return value


def docker(*args, capture=False, stdin=None):
    return subprocess.run(["docker", *args], text=True, check=True, input=stdin,
                          stdout=subprocess.PIPE if capture else None).stdout


def image_info(ref, arch, revision, expected):
    require(DIGEST.fullmatch(expected) and REVISION.fullmatch(revision), "Invalid image identity")
    data, = json.loads(docker("image", "inspect", ref, capture=True))
    labels = data["Config"].get("Labels") or {}
    require(data["Id"] == expected and (data["Os"], data["Architecture"]) == ("linux", arch)
            and labels.get("org.opencontainers.image.revision") == revision
            and labels.get("org.opencontainers.image.source") == SOURCE,
            "Native image identity or source revision mismatch")


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def archive(directory, arch, revision, image_id):
    image_info(image_id, arch, revision, image_id)
    directory.mkdir(parents=True, exist_ok=False)
    tag = "brewstack-release:" + arch
    docker("tag", image_id, tag)
    bundle = directory / "image.tar"
    docker("save", "-o", str(bundle), tag)
    (directory / "metadata.json").write_text(json.dumps({
        "arch": arch, "revision": revision, "image_id": image_id, "archive_sha256": file_hash(bundle)
    }) + "\n", encoding="utf-8")


def load_archive(directory, arch, revision):
    metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
    bundle = directory / "image.tar"
    require(set(metadata) == {"arch", "revision", "image_id", "archive_sha256"}
            and metadata["arch"] == arch and metadata["revision"] == revision
            and DIGEST.fullmatch(metadata["image_id"]) and file_hash(bundle) == metadata["archive_sha256"],
            "Tested image archive integrity mismatch")
    docker("load", "-i", str(bundle))
    image_info("brewstack-release:" + arch, arch, revision, metadata["image_id"])
    return metadata["image_id"]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def registry_token(actor, password):
    url = "https://ghcr.io/token?" + urlencode({"service": "ghcr.io", "scope": f"repository:{NAME}:pull"})
    basic = base64.b64encode(f"{actor}:{password}".encode()).decode("ascii")
    req = Request(url, headers={"Authorization": "Basic " + basic})
    with build_opener(NoRedirect).open(req, timeout=30) as response:
        token = json.load(response)["token"]
    require(isinstance(token, str) and bool(token), "Missing registry pull token")
    return token


def registry_manifest(ref, token, *, missing_ok=False):
    require(DIGEST.fullmatch(ref) or re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,127}", ref),
            "Invalid registry manifest reference")
    req = Request(f"https://ghcr.io/v2/{NAME}/manifests/{ref}", headers={
        "Authorization": "Bearer " + token,
        "Accept": ", ".join(("application/vnd.oci.image.index.v1+json",
                             "application/vnd.docker.distribution.manifest.list.v2+json",
                             "application/vnd.oci.image.manifest.v1+json",
                             "application/vnd.docker.distribution.manifest.v2+json")),
    })
    try:
        with build_opener(NoRedirect).open(req, timeout=30) as response:
            raw = response.read(4 * 1024 * 1024 + 1)
            digest = "sha256:" + hashlib.sha256(raw).hexdigest()
            require(len(raw) <= 4 * 1024 * 1024 and response.headers.get("Docker-Content-Digest") == digest,
                    "Registry manifest digest mismatch")
            if DIGEST.fullmatch(ref):
                require(ref == digest, "Registry returned a different digest")
            return digest, json.loads(raw)
    except HTTPError as error:
        if missing_ok and error.code == 404:
            return None
        raise


def check_index(index, expected):
    entries = index.get("manifests", [])
    require(len(entries) == 2, "Published index must have exactly two native images")
    found = {}
    for entry in entries:
        platform = entry["platform"]
        arch = platform["architecture"]
        require(platform["os"] == "linux" and arch in ARCHES and arch not in found,
                "Unexpected platform in published index")
        found[arch] = entry["digest"]
    require(found == expected, "Published native manifest digests do not match tested images")


def publish(directory, tag, revision, run, attempt, output):
    version(tag)
    require(REVISION.fullmatch(revision) and run.isdecimal() and attempt.isdecimal(), "Invalid release context")
    password = os.environ.pop("GHCR_TOKEN")
    actor = os.environ["GITHUB_ACTOR"]
    image_ids = {arch: load_archive(directory / ("proxy-" + arch), arch, revision) for arch in ARCHES}
    with tempfile.TemporaryDirectory(prefix="brewstack-registry-") as auth:
        old_config = os.environ.get("DOCKER_CONFIG")
        os.environ["DOCKER_CONFIG"] = auth
        try:
            docker("login", "ghcr.io", "--username", actor, "--password-stdin", stdin=password + "\n")
            stages = {}
            for arch in ARCHES:
                stage = f"ci-{run}-{attempt}-{arch}"
                docker("tag", image_ids[arch], REPO + ":" + stage)
                docker("push", REPO + ":" + stage)
                stages[arch] = stage
            # Staging creates the first package. Only an authenticated 404 means
            # the requested release tag is absent; other failures stop publication.
            token = registry_token(actor, password)
            require(registry_manifest(tag, token, missing_ok=True) is None,
                    "Release tag already exists; refusing to overwrite")
            manifests = {}
            for arch, stage in stages.items():
                digest, manifest = registry_manifest(stage, token)
                require(manifest.get("config", {}).get("digest") == image_ids[arch],
                        "Registry image configuration differs from tested image")
                manifests[arch] = digest
            docker("buildx", "imagetools", "create", "--tag", REPO + ":" + tag,
                   *(REPO + "@" + manifests[arch] for arch in ARCHES))
            digest, index = registry_manifest(tag, token)
            check_index(index, manifests)
            with output.open("a", encoding="utf-8") as stream:
                print("proxy_image=" + REPO + "@" + digest, file=stream)
                for arch in ARCHES:
                    print(f"{arch}_image={image_ids[arch]}", file=stream)
                    print(f"{arch}_manifest={manifests[arch]}", file=stream)
            print("Published exact native manifest index:", REPO + "@" + digest)
        finally:
            if old_config is None:
                os.environ.pop("DOCKER_CONFIG", None)
            else:
                os.environ["DOCKER_CONFIG"] = old_config


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check-version")
    check.add_argument("version")
    save = sub.add_parser("archive")
    save.add_argument("directory", type=Path)
    save.add_argument("arch", choices=ARCHES)
    save.add_argument("revision")
    save.add_argument("image_id")
    release = sub.add_parser("publish")
    release.add_argument("directory", type=Path)
    release.add_argument("version")
    release.add_argument("revision")
    release.add_argument("run")
    release.add_argument("attempt")
    release.add_argument("output", type=Path)
    verify = sub.add_parser("verify")
    verify.add_argument("ref")
    verify.add_argument("arch", choices=ARCHES)
    verify.add_argument("revision")
    verify.add_argument("image_id")
    args = parser.parse_args()
    if args.command == "check-version":
        version(args.version)
    elif args.command == "archive":
        archive(args.directory, args.arch, args.revision, args.image_id)
    elif args.command == "publish":
        publish(args.directory, args.version, args.revision, args.run, args.attempt, args.output)
    else:
        image_info(args.ref, args.arch, args.revision, args.image_id)
