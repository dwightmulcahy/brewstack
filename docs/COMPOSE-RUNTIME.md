# Native Compose acceptance

The native runtime GitHub Actions job runs the checked-in Compose model and
development build override against audited Git commits for BrewCRM and
BrewForecast. It does not require app registry credentials and does not publish
images. Both AMD64 and ARM64 jobs verify the native host architecture and every
service image’s architecture without QEMU.

The test uses disposable checkouts, a unique Compose project, a local-only
browser listener, .test DNS names, one-day fixture TLS, and randomly generated
fixture credentials. It proves that both browser-facing services and the
forecast worker become healthy, CRM can retrieve real v1 and v2 projections
via the un-published HTTPS listener, auth is checked, and the browser listener
does not expose wholesale routes. It also checks Docker runtime restrictions,
network membership, separate storage persistence, normal service behavior during
peer outages, and secret-mount isolation. If the optional status utility is
present, it verifies local diagnostics agree with actual container health.
Native runner execution does not constitute QNAP hardware acceptance.

To reproduce on a disposable Linux host, install Docker Engine, Compose v2 with
the build-context and `up --wait` features, Buildx, OpenSSL, and Python 3.13.
Use a non-root user who can access the default local Docker socket. Do not run
on a production host. The fixed test port 18443 must be free. Check out the
source revisions pinned in the workflow, then run:

```sh
python tests/integration/compose_runtime.py \
  --arch amd64 --crm /path/to/brewcrm --forecast /path/to/BrewForecast
```

Use `--arch arm64` on native ARM64. The test removes its synthetic containers,
networks, and files. It does not remove Docker build cache or local test images;
use a disposable runner or remove those test images separately.

[GitHub documents standard native ARM64 labels for private repositories](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#standard-github-hosted-runners-for-private-repositories),
subject to account usage/billing and runner policy. A queued or unavailable
runner does not count as native runtime acceptance.

After the smoke passes, CI scans the exact locally inspected immutable
BrewCRM, BrewForecast (also used by its worker), and Caddy image IDs. It gates
fixable HIGH and CRITICAL OS and library findings. The harness does not export
raw Docker inspection or application logs to CI.

The disposable proxy is built from the standard modules for Caddy v2.11.9
with Go 1.27.5 and fixed dependencies locked in `proxy-image/go.mod` and
`go.sum`. The final image is shell-less and contains Caddy and a fixed
local-only health probe. No extra plugins or distribution packages are
included. Production requires its own approved digest for a proxy built this
way. A passing local build does not authorize publishing or deployment.
