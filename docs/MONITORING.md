# Local monitoring and upgrade visibility

BrewStack does not add a monitor container, a Docker socket mount, an API token,
a webhook, or an automatic upgrade path. Use local sanitized snapshots, and
optionally the **existing** Updock installation if its host access is already
approved.

## Updock: opt-in discovery, never upgrades

The four core services are excluded from Updock by default. If the operator
chooses to use an existing trusted installation, set
`BREWSTACK_UPDOCK_DISCOVER=true` at the next normal operator-approved
recreation. `updock.protected=true` remains enforced for each service:
Updock's update, deployment, restart, and deletion paths reject protected
services. `updock.monitor-only=true` separately keeps scheduled jobs at
check-only. The labels are guardrails for Updock specifically, not access
controls against other Docker administrators.

| Task | What to check |
|---|---|
| Current installed image | `scripts/status.py` reports local image IDs; those are not published manifest digests or version assertions. Use original deployment image references and the operator’s registry to establish versions/digests. |
| Available versions and notes | In an existing private Updock UI, inspect the read-only **Versions** / **Release notes** views. Registry access follows the existing administrator configuration. Do not click deploy or wire an update webhook. |
| Candidate compatibility | Check both exact images and architectures against `config/compatibility.json` and the release/security notes. A newer tag or apparent update does not establish compatibility, security scan success, or v2 support. |
| Digest-pinned images | Updock can skip checking these; use trusted release notes and inspect candidate registry manifests independently. Do not remove digest pins to make an update visible. |

Leave Updock's public API and metrics disabled. Do not share its bearer token
with BrewStack: the same token authenticates write endpoints as well as reads.
The protected settings do not make the entire separate Updock service
unprivileged. Keep manual upgrades and rollback under the operator workflow.

## Sanitized events instead of raw Logwatch ingestion

The inspected Logwatch implementation accepts `TARGET_CONTAINER` and reads
Docker logs for that target. It does not offer a supported JSON/file/stdin input
for externally sanitized events. Its existing reports may email logs or use
Claude, depending on mode. Consequently do not point Logwatch at the CRM,
Forecast, the worker, or the proxy, and do not give it new Docker access for
this stack. No compatibility with a direct Logwatch ingestion path is claimed.
A future Logwatch input for structured, allowlisted events needs independent
review before use.

An operator or already-approved local monitor can consume fixed check names
and states instead. Capture a status snapshot under private permissions
(the status program may return 1 or 2 and still report structured status):

```sh
umask 077
python3 scripts/status.py --project brewstack --env-file .env > current-status.json
python3 scripts/monitor-report.py --status-file current-status.json
# When a prior snapshot exists, suppress identical findings and show recoveries:
python3 scripts/monitor-report.py --status-file current-status.json --previous previous-status.json
```

Optional status arguments that collect backup age and certificate expiration are
documented in [Status](STATUS.md). Observed unhealthy/missing containers, new extra-container observations,
configured age/expiration warnings, and optional bounded worker-sidecar
heartbeat or job-history warnings become alerts or warnings. A transition to missing evidence is reported as
unverified, not as recovery. This produces local JSON only; it does not
send any notification or change the stack. Synchronization, integration
availability, backup integrity, raw logs, and detailed error causes are not
verified by this report. Keep empirical tests and application runbooks for them.

## QNAP synthetic resource evidence (no host Python)

Use the host's existing Docker CLI, POSIX shell, `timeout`, and `awk`. The
operator must prepare a **disposable** Compose project named
`brewstack-probe-<suffix>` using synthetic credentials and storage, no real POS
or notification integration, and no production network or data mounts. Never
use the CI `tests/stack.env` to start containers. The project name is only an
accident-prevention guard, not proof of isolation. Prepare fixtures on a
supported development machine using the [development setup](../README.md)
and verify the deployment before sampling. Do not run any test against the
live stack or expose the Docker socket to a monitoring container.

On the actual intended test host, use the checkout/archive's shell script:

```sh
sh scripts/qnap-resource-probe.sh --synthetic-project brewstack-probe-test
```

It makes three bounded rounds of host CLI observations; each Docker command
has an eight-second timeout. It checks one container per fixed service by
Compose project and service label, requires it to be running, and reports
CPU percentage, memory usage and memory limit in bytes. It does not generate
requests or write to app data. The TSV includes only fixed service names,
round numbers, states and numeric metrics; no container IDs, paths,
environment, error strings or logs. Exit 0 means every observation could be
parsed; exit 1 means at least one was unverified; exit 2 means the invocation
or its prerequisites were invalid. Keep results locally, optionally saving
to a private file with `umask 077`; do not forward to Logwatch.

Record an idle baseline and repeat while separately running a bounded,
operator-approved synthetic workload. Compare memory usage with the
configured limits; values are Docker's point-in-time readings, not a
capacity or safety threshold. Compare with the [CI synthetic samples](NATIVE-RESOURCE-SAMPLES.md)
as context, not a hardware equivalence claim. Acceptance also needs separate
actual QNAP network-policy checks, trusted client HTTPS checks, restart and
private storage/ACL verification, positive POS freshness (compare against a
known completed period), and verified backup/restore evidence. Healthy
containers alone do not establish a completed import or backup, and this
sampling does not approve deployment. No physical test has yet been run.
