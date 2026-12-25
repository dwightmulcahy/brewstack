# Offline backup retention plan

The planner is read-only on the backup archive. It does not remove, move,
rewrite, expire, schedule, or upload backups. It verifies complete native
bundles before comparing them with the local retention policy.

## Name and prepare bundles

Use an operator-owned mode 0700 archive directory. For each coordinated
capture, record its UTC start, for example:

```sh
BUNDLE="$BACKUP_ARCHIVE/brewstack-$(date -u +%Y%m%dT%H%M%SZ)"
```

Prepare the snapshot in a separate protected staging location on the same
filesystem, using the directory name above and the two native backup
mechanisms. After `backup-bundle.py seal` succeeds, publish the completed
directory to the archive at its unique name without replacing an existing
bundle. Only the three expected files belong in a managed directory:
`brewcrm.zip`, `brewforecast.sqlite3`, and `manifest.json`. Keep operator
notes, deployment records, and protected key recovery material separately.
Backups are individually consistent, not a coordinated transaction across
CRM and Forecast.

Non-BrewStack names at the top level are counted but never considered for
retention, and their names are not printed. Anything beginning `brewstack-`
is treated as an intended managed bundle and must pass validation. Keep
in-progress publishes and backups from other tools out of that namespace.

## Plan changes

Supply exact known CRM version, Forecast version, and Forecast schema tuples
from the original deployment records. Repeat `--allow-version` for past
versions still in the archive; the planner never accepts version metadata
solely because an artifact claims it. This pins selection to the specified
versions and schema, but does not verify OCI manifests, image signatures or
the historical deployment itself.

```sh
python3 scripts/backup-retention.py "$BACKUP_ARCHIVE" \
  --allow-version "$CRM_VERSION" "$FORECAST_VERSION" "$FORECAST_SCHEMA" \
  --daily 14 --weekly 8 --monthly 12 \
  --minimum-days 7 --minimum-copies 2
```

Each window includes the current UTC day, Monday-start UTC week, or UTC
calendar month. The plan keeps the newest verified seal per selected period
plus all bundles younger than `--minimum-days`, the newest
`--minimum-copies`, and each explicitly named `--hold` bundle. Multiple
reasons can protect the same copy. It reports empty periods only indirectly:
the absence of a backup is not evidence that a scheduled job ran.
A `review_only` entry identifies a verified bundle outside the configured
policy, not authorization or a command to delete it. Exit 0 means a plan was
produced. Exit 2 means no safe plan was produced; do not act on a previous
plan after a blocked run.

The planner stages native validation in a temporary mode 0700 directory
outside the archive. Set `--scratch-dir` to a private physical directory with
adequate capacity on a trusted host or encrypted storage; keep it separate
from backup archives. Each bundle is processed one at a time. `--max-mib`
caps each input and expanded CRM snapshot separately. The report omits
filesystem paths, timestamps except the report time and controlled
timestamp-coded bundle names, version strings, checksums, file contents,
and errors emitted by native parsers. The manifest uses hashes to detect
accidental changes, not to authenticate an untrusted archive.

## Off-NAS protection and scheduling handoff

- Keep at least one independent, access-controlled, off-NAS copy before
  removing any local backup. Do not treat a second directory on the same NAS
  as a disaster-recovery copy. Use your chosen encrypted, versioned or
  immutable storage and test restoring from that copy. Keep recovery keys
  off the NAS separately from the backup archives.
- No NAS job is installed by BrewStack. If scheduling is wanted, create it
  explicitly using the NAS's supported scheduler, with a restricted account
  isolated from production DB paths. Schedule native snapshot creation into
  staging, then run the one-shot publication command below, off-NAS replication,
  and finally this report. Avoid overlapping jobs, retain prior verified copies on any
  failure, and keep exit status and sanitized reports for review. Never
  pipe this report into an automatic prune operation.
- During any manual cleanup, recheck that another verified restorable copy
  exists, the oldest required recovery point is still covered, and the
  bundle is not under a retention/incident hold. Recompute the plan if new
  bundles were published. Destruction remains a separate authorized operator
  action. No deletion mode is provided.

## One-shot publication for an operator-configured schedule

On Linux with a local filesystem supporting directory locks and
`renameat2(RENAME_NOREPLACE)`, use the same command manually or as the
publication stage of the NAS scheduler. No job is installed and no automatic
pruning is provided. Run a disposable capture first before enabling scheduling.

Begin each capture with a fresh private mode 0700 staging directory outside
the private mode 0700 archive. Record the UTC capture start *before* obtaining
both native snapshots using [the native backup steps](BACKUP-BUNDLE.md).
The scheduler must propagate native export failure rather than proceed after
a failed export. Copy the two **completed native outputs** as `brewcrm.zip`
and `brewforecast.sqlite3`; both must be private, operator-owned regular
files with a modification time within the current capture window. Do not
copy a live SQLite database, even if it currently has no WAL. Timestamp and
integrity checks do not independently prove native backup provenance or
transactional consistency across both apps. Use external write coordination
if cross-app business invariants require a single cutover boundary.

```sh
# CAPTURE_START recorded before native exports, e.g. date -u +%Y%m%dT%H%M%SZ
python3 scripts/backup-publish.py "$CAPTURE_DIR" "$BACKUP_ARCHIVE" \
  --capture-start "$CAPTURE_START" --crm-version "$CRM_VERSION" \
  --forecast-version "$FORECAST_VERSION" --forecast-schema "$FORECAST_SCHEMA"
```

The command refuses stale captures (default maximum age 60 minutes),
missing or damaged snapshots, links, sidecars, source mutation, overlapping
publication and existing bundle names. It seals and independently verifies
in private temporary space, then publishes only a complete verified directory
atomically without replacing an earlier bundle. It retains inputs and
existing bundles; it does not start, stop, authenticate to or change any app.
If a command fails, stop the scheduling chain and retain the previous verified
backups. In particular, a failure after atomic publication but before durable
directory sync can leave a complete bundle; verify that bundle privately and
do not attempt to overwrite it. Keep staging, archive and scheduler account
under exclusive operator control; do not run retention while publication is
in progress. An interrupted power-failure staging directory has a hidden
name outside the managed namespace; investigate manually, not via a prune
job. QNAP ACLs, available disk space, locking and no-replace rename support
must be exercised with synthetic fixtures on the actual NAS.

## Offline review on a Docker-only host

Use the [offline verification container](BACKUP-BUNDLE.md#offline-verification-without-host-python)
with the whole protected archive bind-mounted read-only rather than an
individual bundle (set `BUNDLE="$BACKUP_ARCHIVE"` in that example). Keep
external scratch writable. Replace the arguments following the pinned image
reference with:

```sh
/tools/backup-retention.py /bundle --scratch-dir /scratch \
  --allow-version "$CRM_VERSION" "$FORECAST_VERSION" "$FORECAST_SCHEMA" \
  --daily 14 --weekly 8 --monthly 12 --minimum-days 7 --minimum-copies 2
```

Include all approved historical version tuples and applicable holds. Run
against synthetic fixtures including a corrupt bundle first. Preserve the
exit status and fixed diagnostic report privately. This is an operator-run
review or explicitly configured scheduler review stage, never automatic
deletion. Absence of a successful report does not prove a capture succeeded.
