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
Ordinary public PR CI builds a local proxy with no registry credentials and
does not approve any published proxy or final set.

## Publishing the public proxy via release CI

The public image contains only the compiled proxy and health probe. Keep all
production configuration, TLS keys and secrets mounted at runtime, never in
the build context or image.

After the release workflow passes PR CI, use **Actions → Publish BrewStack
proxy → Run workflow** on `main`. Select an unused numeric `MAJOR.MINOR.PATCH`
version without a leading v. CI does not create Git releases or tags, nor does
it overwrite existing version tags.

Both native builders test the actual locally built image alongside the exact
published apps, pass the existing fixable HIGH/CRITICAL scan gates, and archive
the tested proxy. Only the trusted manual main-branch publication job has
package-write access; it checks the hashes, image IDs, source revision and
native manifest digests before constructing the two-platform index.

**First publication only:** GHCR initially creates a private package. Open
[Packages](https://github.com/dwightmulcahy?tab=packages) → brewstack-proxy →
Package settings, and switch visibility to Public. This cannot be reversed.
If the package already existed, confirm that this repository is connected for
publication. No personal GitHub token is needed.

## Accepting the exact published set

The two post-publication native jobs authenticate to neither GHCR nor the
production environment. They pull the exact published proxy digest anonymously,
verify it matches the tested image configuration IDs, and repeat TLS, both
projection versions, authentication, isolation, outage, restart, recovery and
fixable HIGH/CRITICAL gates with the app candidates. If they failed on the
first publication because the package was still private, make it public and
choose **Re-run failed jobs**, not **Re-run all jobs**.

Download the native `acceptance-amd64-attempt-N` and
`acceptance-arm64-attempt-N` artifacts from the successful dispatch run.
Each contains an immutable reference for all three images, the native platform
manifest and image configuration digest checked anonymously against GHCR, the
expected source revision verified against the tested local image, and the
workflow run/attempt. Both architecture jobs must be green for the same run
and stack revision; attempts can differ when failed jobs are rerun. A receipt
alone is not production approval. When updating app candidates, update
`config/release-provenance.json` with the matching immutable digest and verified
source revision. CI rejects a provenance mismatch.

Record the index digest, source revision, two platform digests, and successful
workflow URL in [issue #4](https://github.com/dwightmulcahy/brewstack/issues/4).
This remains a same-version recovery check. Cross-version migration/rollback
and physical QNAP preflight are required separately before production approval.
CI never edits the production compatibility allowlist or deploys services.
