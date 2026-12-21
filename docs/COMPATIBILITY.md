# Compatibility and acceptance ledger

The production allowlist is `config/compatibility.json`. It remains closed
until a complete image set is accepted. The separate
`config/release-candidates.json` file is for disposable CI only.

| Component | Published candidate | Source revision |
|---|---|---|
| BrewCRM | [v0.9.0](https://github.com/dwightmulcahy/brewcrm/releases/tag/v0.9.0) | `9a6d69d9ad055b52f0830f4c9164103cbe0477b5` (native secret files) |
| BrewForecast | [v0.3.0](https://github.com/dwightmulcahy/BrewForecast/releases/tag/v0.3.0) | `2c8c9a3b00602e45971343f2418855314669171c` (native secret files and projection v2) |
| BrewStack proxy | No approved published image | Locked build in `proxy-image/` |

Both candidate app indexes were fetched from GHCR, checked against their
reported digests, and verified to contain Linux AMD64 and ARM64 manifests.
The OCI revision label on each platform matches the source revision above.
Registry availability is not runtime acceptance. CI exercises the exact app
digests using synthetic mounted secrets, a real TLS connection, both projection
versions, native backups with a separate restored-data startup and path rollback,
and the existing restart, network isolation and security scan gates. The
recovery drill is same-version and does not prove cross-version rollback.
Public CI always uses a locally built proxy and never authenticates to the
private registry package. A green public run does **not** accept the published
proxy or the final set.

## Publishing the proxy (owner only)

Choose the accepted BrewStack commit, use a clean checkout of that commit on a
disposable builder with native builders for both target platforms, and sign in
to GHCR with your package-publishing credentials. Choose a new, immutable
version tag. From the checkout, run these steps only when you intend to
publish; CI does not run them automatically:

```sh
set -eu
test -z "$(git status --porcelain)"
repo=ghcr.io/dwightmulcahy/brewstack-proxy
version=REPLACE_WITH_NEW_VERSION
test "$version" != REPLACE_WITH_NEW_VERSION
revision=$(git rev-parse HEAD)
docker buildx build --platform linux/amd64,linux/arm64 \
  --label "org.opencontainers.image.revision=$revision" \
  --provenance=mode=max --sbom=true \
  --tag "$repo:$version" --push proxy-image
docker buildx imagetools inspect "$repo:$version"
```

Keep the GHCR package private and independent of the public BrewStack
repository. Do not link it to that repository or add the repository under
**Manage Actions access**. If it was already linked, verify visibility, disable
inherited access, and remove the public repository's Actions access before
acceptance. Do not put registry credentials in public CI.

## Accepting the exact published set (owner only)

Use two trusted disposable native Linux Docker hosts, one AMD64 and one ARM64,
or an independently authorized private runner setup. Use no production data,
secrets or NAS mounts. On each host, check out the reviewed BrewStack revision
and inspect the private OCI index (including both native manifests, source
revision and provenance) with a read-only owner-authorized registry login.
Use a disposable account home for this test, sign in via Docker's password-stdin
or credential helper, and don't save credentials as environment files or logs.
Run the following on each host, choosing its matching architecture:

```sh
set -eu
arch=amd64 # use arm64 on the native ARM64 host
proxy=ghcr.io/dwightmulcahy/brewstack-proxy@sha256:REPLACE_WITH_INDEX_DIGEST
docker buildx imagetools inspect "$proxy"
results=$(mktemp)
trap 'rm -f "$results"; docker logout ghcr.io >/dev/null 2>&1 || true' EXIT
python3 tests/integration/compose_runtime.py --arch "$arch" \
  --candidate-set config/release-candidates.json --proxy-image "$proxy" \
  --github-output "$results"
for label in crm_image forecast_image proxy_image; do
  image=$(sed -n "s/^$label=//p" "$results")
  test -n "$image"
  trivy image --image-src docker --scanners vuln --vuln-type os,library \
    --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 "$image"
done
```

This reproduces the current CI scan threshold: fixable HIGH and CRITICAL
OS/library findings fail the run. Use a current Trivy vulnerability database.
Record the index digest, platform digests, source revision and sanitized
results from both hosts in the [release acceptance issue](https://github.com/dwightmulcahy/brewstack/issues/4).
Never post credentials. Require both successful runs and a separate disposable
cross-version migration and rollback rehearsal before changing the allowlist.
The QNAP and firewall preflight is separate.
