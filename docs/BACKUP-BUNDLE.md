# Coordinating application backups and recovery drills

Use each app's native snapshot facility first. The bundle helper verifies
completed files: it does not copy live SQLite files, stop or restart services,
authenticate to production, set up a schedule, or recreate a deployment.

1. Create a fresh, operator-owned mode 0700 bundle directory on separate backup
   storage. Retain the running application versions, immutable image digests,
   and BrewForecast schema version in your restricted deployment records.
2. In BrewCRM, use the PocketBase administrator's native Backup action. Wait
   until the archive is complete; copy/download the completed ZIP as
   `brewcrm.zip`. A native backup includes its root `data.db` and any included
   uploads. If uploads are stored outside PocketBase's backup scope, protect
   that store separately.
3. With BrewForecast's configured backup volume available, invoke its native
   online backup and verify commands inside its worker service. The web
   service intentionally does not mount backup storage. Use a new filename. The native
   command uses the SQLite backup API, including committed WAL transactions.

   ```sh
   docker compose exec -T brewforecast-worker /opt/venv/bin/python \
     -m brewforecast.backup backup /backups/brewforecast-YYYYMMDDTHHMMSSZ.sqlite3
   docker compose exec -T brewforecast-worker /opt/venv/bin/python \
     -m brewforecast.backup verify /backups/brewforecast-YYYYMMDDTHHMMSSZ.sqlite3
   ```

   Copy the resulting completed file to the bundle as `brewforecast.sqlite3`.
   Do not copy live database sidecars into the bundle. These two app snapshots
   are individually consistent, not a distributed transaction. Record
   timestamps and reconcile business records if a coordinated retention or
   cutover needs an application-wide write pause.
4. Restrict both copies to mode 0600. Store deployment configuration and
   offline encryption-key recovery material separately. Never include
   credentials or encryption keys in the bundle metadata.
5. Seal and verify the bundle using the recorded versions and schema. Set
   `BUNDLE`, `CRM_VERSION`, `FORECAST_VERSION`, and `FORECAST_SCHEMA` first.

   ```sh
   python3 scripts/backup-bundle.py seal "$BUNDLE" \
     --crm-version "$CRM_VERSION" --forecast-version "$FORECAST_VERSION" \
     --forecast-schema "$FORECAST_SCHEMA"
   python3 scripts/backup-bundle.py verify "$BUNDLE" \
     --crm-version "$CRM_VERSION" --forecast-version "$FORECAST_VERSION" \
     --forecast-schema "$FORECAST_SCHEMA"
   ```

The verifier uses SHA-256 to detect corruption or accidental replacement and
runs SQLite integrity checks. It checks ZIP integrity and rejects unsafe ZIP
paths, links, or conflicting entries before unpacking to temporary storage.
The manifest is not a signature or encryption; use access controls and a
separate, preferably off-NAS immutable or version-retained copy. Verification
uses temporary space for the copied artifacts and unpacked CRM data; configure
`--max-mib` (default 4096 per archive and for expanded CRM data) and provide
sufficient disk capacity. Sealing never replaces an existing manifest.

## Recovery drill

Set `DRILL_DEST` to a new absolute path named `brewstack-drill-SUFFIX` under an
existing, operator-owned mode 0700 directory, separate from the bundle and
from any live paths. Use disposable snapshots and isolated services without
production credentials, DNS, or egress.

```sh
python3 scripts/backup-bundle.py restore-drill "$BUNDLE" "$DRILL_DEST" \
  --crm-version "$CRM_VERSION" --forecast-version "$FORECAST_VERSION" \
  --forecast-schema "$FORECAST_SCHEMA"
```

Success creates `brewcrm/` and `brewforecast/brewforecast.sqlite3` in the new
directory. It never overwrites a target. The commands establish file-level
recoverability, not production readiness. For app-level and application
encryption acceptance, start the recorded versions in the disposable
environment with the corresponding fixture keys and check account records,
uploads, reconciliation, stock events, and integration behavior. Never
regenerate an existing encryption key to troubleshoot recovery, or run two
writers on the same SQLite database. A production restore uses each app's
supported offline procedure and separate operator authorization; this tool
does not offer a production or in-place mode.

## Offline verification without host Python

Verification supports a read-only archive, with writable scratch outside it.
Use a private physical scratch directory with sufficient capacity:
`python3 scripts/backup-bundle.py verify "$BUNDLE" --scratch-dir "$SCRATCH"`
plus the required version/schema options above. Sealing still needs a new
writable bundle.

On a Docker-only host, use the already locally available, verified
digest-pinned BrewForecast image from your deployment records. Set
`SCRIPTS` to the physical absolute path to the trusted checkout's scripts
directory and `SCRATCH` to a fresh operator-owned mode 0700 directory outside
all live storage and backup paths. The host UID must own the mode 0700 bundle
and be able to read its private files. Do not mount live databases, secrets,
or the Docker socket. Mount paths must not contain commas.

```sh
docker run --rm --pull never --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --user "$(id -u):$(id -g)" \
  --env PYTHONDONTWRITEBYTECODE=1 \
  --mount "type=bind,source=$SCRIPTS,target=/tools,readonly" \
  --mount "type=bind,source=$BUNDLE,target=/bundle,readonly" \
  --mount "type=bind,source=$SCRATCH,target=/scratch" \
  --entrypoint /opt/venv/bin/python "$FORECAST_IMAGE" \
  /tools/backup-bundle.py verify /bundle --scratch-dir /scratch \
  --crm-version "$CRM_VERSION" --forecast-version "$FORECAST_VERSION" \
  --forecast-schema "$FORECAST_SCHEMA"
```

For a file-level restore drill, replace the arguments after the image with
`/tools/backup-bundle.py restore-drill /bundle /scratch/brewstack-drill-example`
and the same version/schema flags (omit `--scratch-dir`). Use a new target
each time. No app entrypoint, network, or production access is needed.
This verifies native archive integrity, not provenance or key continuity.
First exercise with synthetic data. If the host cannot honor mount and
isolation constraints, use a separate trusted Linux host.
