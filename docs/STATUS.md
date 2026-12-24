# Read-only status and diagnostics

Run from the BrewStack directory on the operator's host (QNAP over SSH or a
test host). This requires Python 3.10+ and Docker Compose with JSON-formatted
`ps` output; OpenSSL is optional for certificate expiration checks. Use the
same Docker context, project name, Compose file, and environment file as the
deployment. The command never starts, stops, or changes a container, and
BrewStack does not mount the Docker socket. Access to the host Docker CLI is
still privileged; run this as an authorized operator and do not expose it as
a web endpoint.

```sh
python3 scripts/status.py --project brewstack --compose-file compose.yaml --env-file .env
```

The output is JSON. Exit code **0** means exactly one running container with a
passing Docker health check was observed for each required service and no
extra containers appeared in that project. **1** means the runtime was
observed but degraded: a service is missing, duplicated, stopped, starting,
unhealthy, or its health is unverified, or unexpected containers appeared.
**2** means observation failed (for example, Docker is unavailable or Compose
did not return verifiable JSON for the selected project). An empty successful
listing reports missing containers, not a Docker connectivity failure.

Only standard BrewStack service names, known state/health values, and
validated local image IDs are emitted. A local Docker image ID identifies
the image used by a container; it is not the published OCI manifest digest,
a version assertion, or evidence of a verified signature. Report generation
does not read or include application environments, credentials, database
contents, customer data, Compose config output, container commands or
arguments, or log messages.

## Optional local evidence

```sh
python3 scripts/status.py --project brewstack --env-file .env \
  --backup-manifest "$COMPLETED_BUNDLE/manifest.json" --backup-max-hours 36 \
  --certificate "$PROXY_CERT_FILE" --cert-warn-days 30
```

- **Backup:** reports only the modification time of the named private regular
  file. It does not read its contents, verify integrity, or assert that a
  restore passed. Use the backup verification and restore drill separately.
- **Certificate:** reads only the expiry metadata of a local public PEM
  certificate. It does not verify trust, hostname, or which certificate the
  proxy is actually serving.
- **Worker evidence (optional):** pass
  `--worker-status "$FORECAST_DATA_DIR/brewforecast.worker-status.json"`,
  the private status sidecar published atomically by BrewForecast v0.3.0.
  This requires the existing authorized host operator to be able to read
  that private regular file; do not relax its permissions. The file must
  be at most 64 KiB and is never opened via a symlink or hardlink. The status
  reports only fixed states for heartbeat, POS sync and backup-job history.
  No customer data, raw error type, credential or path is copied. The
  defaults are 180 seconds for idle heartbeat, 3600 seconds for an active
  job, one hour for POS success and 36 hours for worker backup success;
  override with `--worker-heartbeat-seconds`, `--worker-job-seconds`,
  `--pos-max-hours` and `--worker-backup-max-hours` to match the deployed
  schedule. A fresh heartbeat alone does not imply a successful job.
  Missing/disabled job history is unverified; a configured job with no
  success becomes a warning only after its configured age limit. Repeated
  failures or a stale known success are warnings. Restarting the worker
  resets its history; this is not durable sync or backup evidence and
  does not establish the sidecar belongs to the current process.
- **Integration and synchronization:** a healthy container or historical
  job success does not prove external/Loyverse reachability, receipt
  reconciliation, correct wholesale behavior, or verified backups.
  Confirm using application status screens and separate synthetic
  integration checks. The command does not send notifications.

Optional evidence and local image IDs never change the runtime health exit
code; consumers must check those fields directly. Absent evidence is always
reported as unverified.
