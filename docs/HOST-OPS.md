# Host storage preflight and new secrets

Run these commands on the NAS through SSH (or against equivalent disposable
directories on a Linux host), not in an application container. This helper
requires Python 3.10+ and a POSIX filesystem. A Compose import through Container
Station does not run the helper automatically.

## Storage preflight

Set these variables from your reviewed deployment settings; do not source an
untrusted Compose .env as shell code. Supply fully resolved host paths to the
helper. QNAP share aliases such as `/share/Data` may be symbolic links; resolve
an intended directory with `readlink -f` and verify the result before recording
it. Prefer the same physical paths in your Compose settings.

```sh
python3 scripts/host-ops.py validate-storage \
  --mount crm-data "$CRM_DATA_DIR" "$CRM_UID" "$CRM_GID" \
  --mount forecast-data "$FORECAST_DATA_DIR" "$FORECAST_UID" "$FORECAST_GID" \
  --mount crm-backup "$CRM_BACKUP_DIR" "$CRM_BACKUP_UID" "$CRM_BACKUP_GID" \
  --mount forecast-backup "$FORECAST_BACKUP_DIR" "$FORECAST_BACKUP_UID" "$FORECAST_BACKUP_GID" \
  --min-free-mib 2048
```

Backup UID/GID values are the intended backup directory owners for the chosen
backup process. Give each application and backup job a distinct, existing
directory. Do not nest a backup directory under any configuration or data
directory supplied as a storage mount. List the Forecast web/worker's shared
storage only once. To check an existing database path, append
`--database forecast-data /absolute/path/to/data.db` after verifying the
actual configuration. Skip optional database paths on new installations.

Preflight does not create directories, inspect customer records, modify SQLite,
change ACLs, or establish that a production migration is safe. It checks
owner/mode, canonical directory paths, aliases visible through directory
identities, available capacity per filesystem, and optionally database path
identity. Free-space figures are snapshots, not per-stack reservations.
Special QNAP ACLs/filesystem quotas and arbitrarily remapped host bind aliases
must still be checked by the operator. The final permission check is a
disposable startup under the configured container identity. Do not run two
writers against the same application database during cutover.

## New opaque password or token

Create an operator-owned, mode 0700 parent directory on the NAS. Then put one
secret in one file; mount it only in the service that needs it. Compose
file-backed secrets can preserve host ownership on bind mounts, so use the
target service UID and GID and verify access in a disposable container. Where
two services intentionally share a credential but have different UIDs, use two
operator-managed, permission-restricted copies of the same value rather than
making the file broadly readable. Never copy production values into test
fixtures. The helper is intended for newly provisioned opaque passwords and
tokens, not for app-specific key formats.

```sh
python3 scripts/host-ops.py provision-secret "$CRM_ADMIN_PASSWORD_SECRET" \
  --uid "$CRM_UID" --gid "$CRM_GID"
```

The helper uses operating-system randomness, writes mode 0600 in the target
directory, and atomically installs the finished file without replacing an
existing path, including a symbolic-link destination. It does not print the
value. The target filesystem must support hard links and directory sync. On
an I/O failure, inspect the destination's existence and ownership without
printing its contents before retrying. Use the applications' documented
generation/import and rotation procedures for encryption keys. Never regenerate
existing keys when adopting an existing database.
