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
Without a proxy digest supplied to the workflow, CI uses a locally built proxy;
that result does **not** accept a published proxy or the final set.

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
  --label "org.opencontainers.image.source=https://github.com/dwightmulcahy/brewstack" \
  --label "org.opencontainers.image.revision=$revision" \
  --provenance=mode=max --sbom=true \
  --tag "$repo:$version" --push proxy-image
docker buildx imagetools inspect "$repo:$version"
```

Record the index digest, per-platform digests and source revision in the
[release acceptance issue](https://github.com/dwightmulcahy/brewstack/issues/4).
Keep the package private. Give the BrewStack repository read access under the
package’s Actions access settings; only a manual run from main uses a temporary
read-only GitHub token for the proxy pull. In **Native Compose runtime**, use
**Run workflow** on main with `proxy_image` set to `ghcr.io/dwightmulcahy/brewstack-proxy@sha256:…`
(the index digest, not the tag). Verify the two published-apps jobs exercised
all three digests and passed strict image scans. Also require a disposable
native backup/restore and migration/rollback acceptance on that set before
changing the allowlist. Hardware and firewall preflight are separate.
