# QNAP metadata-only inspection


Download and extract the review-pinned source archive on the NAS; use its
included shell helper when Python 3.10+ is unavailable. These examples assume
operator-set, canonical absolute paths and numeric service IDs. Do not source
an untrusted Compose environment file as a shell script. The helper only reads
metadata; it does not print paths, inspect environment variables or database
records, pull images, start containers, change permissions or approve a release.

```sh
# Verify the existing container against an exact locally reviewed image pin.
sh scripts/qnap-inspect.sh image brewcrm "$CRM_IMAGE"
sh scripts/qnap-inspect.sh image brewforecast "$FORECAST_IMAGE"
sh scripts/qnap-inspect.sh image brewforecast-worker "$FORECAST_IMAGE"

# Inspect each separately staged directory and every configured secret.
sh scripts/qnap-inspect.sh storage "$CRM_DATA_DIR" "$CRM_UID" "$CRM_GID"
sh scripts/qnap-inspect.sh storage "$FORECAST_DATA_DIR" "$FORECAST_UID" "$FORECAST_GID"
sh scripts/qnap-inspect.sh storage "$FORECAST_BACKUP_DIR" "$FORECAST_UID" "$FORECAST_GID"
sh scripts/qnap-inspect.sh secret "$CRM_TOKEN_KEY_SECRET" "$CRM_UID" "$CRM_GID"

# Repeat for existing databases, checking their present WAL/SHM/journal siblings.
sh scripts/qnap-inspect.sh database "$CRM_DATA_DIR/data.db" "$CRM_UID" "$CRM_GID"
sh scripts/qnap-inspect.sh database "$CRM_DATA_DIR/auxiliary.db" "$CRM_UID" "$CRM_GID"
sh scripts/qnap-inspect.sh database "$FORECAST_DATA_DIR/brewforecast.sqlite3" "$FORECAST_UID" "$FORECAST_GID"
```

For a fresh install with no database yet, record that it is absent and repeat
the database checks against the restored or newly initialized disposable
storage. Repeat secret checks for the existing operator-owned private env
file and each configured secret (using the appropriate owner/group); public
certificate checks remain part of full preflight. The shell helper requires
standard Linux/BusyBox-compatible `stat -c`, `readlink -f`, and for the image
check only, Docker CLI. It rejects symlinks, hard links for regular files,
unexpected owners/modes, and group/world-writable ancestors, including sticky
directories. A local digest match is not provenance verification. Run file
checks on trusted, quiescent paths; shell metadata checks are snapshots, not
race-resistant access controls. Separately inspect effective QNAP share ACLs,
parent owners and access rights; do not fix broad ACLs by recursively changing
live application data. Missing required tooling or unverified ACLs mean the
check is incomplete.

This narrower helper supports gathering host evidence before a release has
operator approval. It is not a substitute for the full model, compatibility
ledger, disjoint mount and capacity checks, certificate/key and hostname
validation, client trust or actual QNAP startup/recovery tests. It never
authorizes deployment.
