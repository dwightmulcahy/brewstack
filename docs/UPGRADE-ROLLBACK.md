# Operator upgrade and recovery checklist

BrewStack does not publish releases, select upgrade versions for you, operate
live data, or perform unattended upgrades. A newer tag in Updock is a notice,
not approval. Do not use the steps on production until you have an approved
image set with immutable digests and completed the QNAP validation checklist.

## Rehearse first

1. Record all three currently running image digests, the two app versions,
   storage/schema versions, the exact Compose revision, storage paths and TLS
   expiration. Keep the record private but separate from encrypted recovery keys.
2. Take independent native snapshots and seal both into a timestamped bundle.
   Verify the bundle, the available free space, and the off-NAS copy. Prove
   recovery by restoring into a new disposable directory. Never run two writers
   against one app's database, or share data directories between test and production.
3. Stage only a separately approved target digest set. An independent app
   upgrade still needs the unchanged peer and proxy listed alongside it in the
   compatibility ledger. Run static validation and host preflight with the
   proposed config. Pull only explicit digest-pinned targets after approval.
4. On an isolated disposable host, start the target against the restored data
   using only disposable keys and credentials. Compare independent snapshots
   before and after for a same-schema storage move. For an actual schema
   upgrade, use application-specific migration checks and test that the new
   version can decrypt its fixture settings; the same-schema verifier must
   refuse a version mismatch.
5. Record startup and migration duration, startup/worker health, cert verification
   and auth, CRM read/write, Forecast stock and history, real v1/v2 projection
   requests, and negative checks for a failed peer. Rehearse the relevant
   recovery path. Keep results separate from production records.

## Choose the recovery path before acting

- **Only image or configuration changed:** Revert to the recorded digest and
  configuration only after confirming the older application supports the
  unchanged on-disk schema. Revalidate credentials and both services.
- **Schema migrated, writes made, or compatibility unknown:** Stop writers.
  Do not start an older image against those data directories. Preserve failed
  state for diagnosis. Create an approved offline restore at a new path
  from the last verified, version-matched backup; bring it up with the exact
  old image set and correct offline recovery keys in an isolated environment.
  Check both apps, uploads, integration, and the gap since backup before
  approving cutover. Recovery does not automatically replay post-backup writes.
- **No verified backup or recovery key:** Do not cut over. Investigate without
  starting a second writer or replacing any keys.

Write down which path you rehearsed, success criteria, required permissions,
and measurable recovery time. Keep production migration, service replacement
and destructive restore behind the operator's explicit change approval.

## Historical synthetic schema rehearsal

The native fixture at `tests/integration/schema_upgrade.py` extracts the executable
and Python module payloads of four exact public image indexes; the temporary
Docker containers are never started. It runs on isolated native Linux
AMD64/ARM64 CI runners, with a disposable loopback PocketBase service and
Forecast's native database and backup modules. It checks OCI revision labels
and native image architecture against the pinned release history:

| Component | Reference baseline | Candidate |
|---|---|---|
| BrewCRM | v0.6.0 (receipt index absent) | v0.9.0 (receipt index added) |
| BrewForecast | v0.1.2 (schema 16) | v0.3.0 (schema 20) |

The old app images are strictly historical fixture inputs, not approved
production images or assumptions about currently installed versions. Both old
native backups are sealed together; the test restores independent upgrade and
old-version rollback directories. It checks the PocketBase receipt index, prior
account, uploaded-file-shaped fixture and persisted encrypted SMTP settings;
the new Forecast schema tables, stock history and database integrity; the
old-version rollback state; and unchanged, reverified original backup bytes.
The old binaries are never launched against the upgraded paths.

This is a reference-case application payload/schema rehearsal, not complete
container runtime migration or physical QNAP acceptance. Continue to require
the exact published proxy and app integration runs, an operator-confirmed
installed baseline, rehearsed cutover on isolated restores, and the physical
preflight before approval. No production data or secrets, release creation,
network changes or deployment are part of the rehearsal.
