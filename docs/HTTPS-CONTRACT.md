# Source integration contract

The contract CI workflow pins BrewCRM to `27adb204259079a34026ded59c07482330dae886`
and BrewForecast to `bd0d62d1b1a1ac25efb53dc56268b8d92cc7285c`.
It uses a checksum-verified PocketBase binary, the real BrewForecast ASGI
application, temporary databases, a synthetic POS source, and one ephemeral
private CA. The test does not need a browser binary despite invoking Playwright,
since the BrewCRM scenario uses its HTTP request fixture rather than a page.

The BrewCRM server connects to BrewForecast over verified HTTPS. Negative checks
cover untrusted roots, hostname mismatch, absent and invalid bearer credentials,
and the missing `X-BrewForecast-Request: 1` header. The applications are tested
using v1 and v2 projections, stale inventory behavior, dated commitments, partial
shipments, duplicate requests, and cancellation. Physical stock and durable
BrewForecast reservations are checked for changes after the exercise.

Run locally using disposable checkouts on a Linux development machine, with
Node 24, Python 3.13, OpenSSL, curl, and unzip:

```sh
(cd /path/to/disposable/brewcrm && npm ci)
python -m pip install -r /path/to/disposable/BrewForecast/requirements.txt
export PB_BIN="$(/path/to/disposable/brewcrm/scripts/fetch-pocketbase.sh)"
export PYTHONPATH=/path/to/disposable/BrewForecast
python tests/integration/https_contract.py --crm-checkout /path/to/disposable/brewcrm
```

Use a virtual environment or an isolated CI machine for dependencies. Nothing
connects to production, and the fixture server binds only to loopback. This
workflow validates the pinned source pair and verified TLS behavior. It does not
validate the shipped proxy configuration, container image builds, QNAP hardware,
or private-network routing; these require separate deployment tests.

## A release prerequisite, not a source regression

Public GHCR manifests verified 2026-12-21:

| Image | Manifest index | Architectures |
|---|---|---|
| `ghcr.io/dwightmulcahy/brewcrm:0.8.0` | `sha256:5613f6b797b54b20f8872f06ba7fded0603c6cc4f002f20e871969743e35fce0` | Linux AMD64 and ARM64 |
| `ghcr.io/dwightmulcahy/brewforecast:0.1.2` | `sha256:9272c9f1fea26b9b841c34b9b82aeb1f3c89d2f8f3e0bd316cf045ea75c4d610` | Linux AMD64 and ARM64 |

The published Forecast v0.1.2 revision does not contain the v2 route. A Forecast
Git tag at v0.2.0 is not proof of a published image; its public GHCR manifest
was not available when checked. The production configuration requiring dated
v2 projections and both applications' native secret-file support must wait for
verified compatible images. Do not use an unreleased version number or substitute
a v1-only image to make a production acceptance check pass.
