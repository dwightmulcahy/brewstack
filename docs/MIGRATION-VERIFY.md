# Verify a migration in disposable restore drills

This command compares two **stopped, private, disposable** data sets without
starting either application. It does not perform the migration, connect to a
live database, change an installation, or restore in place. Python 3.10+ with
SQLite 3.37+ is required for ordinary-table validation. Run from a trusted
operator account against known snapshots, not untrusted database downloads.

1. Export a consistent reference bundle before testing changes, using both
   applications' native snapshot mechanisms and the backup bundle's
   `restore-drill` command. Keep it unchanged. In a separate scratch
   environment, perform the migration being tested, then take new native
   snapshots of that environment, seal the resulting bundle, and make a
   different restore drill from it.
2. Stop all test writers. Both absolute paths must be named
   `brewstack-drill-SUFFIX`, mode 0700, and owned by the invoking operator.
   The expected contents are `brewcrm/data.db` and
   `brewforecast/brewforecast.sqlite3`, both owner-only regular files.
   Do not move live SQLite files into a drill or delete SQLite sidecars to
   satisfy the verifier; use a native consistent backup to produce a portable
   snapshot instead.
3. Compare the drills:

   ```sh
   python3 scripts/verify-migration.py "$REFERENCE_DRILL" "$CANDIDATE_DRILL" --offline-confirmed
   ```

**Exit 0** means the compared schema and allowlisted projections/counters
match. **Exit 1** means a comparison found a difference. **Exit 2** means
inputs were invalid, changed during the comparison, SQLite could not validate
them, or the schema is unsupported. Treat both nonzero outcomes as blocking
the storage move until investigated.

The frequency or magnitude of changes, record IDs, customer details, values,
hashes, and filesystem paths are not emitted. The report contains only
per-collection/per-table match results and static names of business checks.
Key comparison detects replacements even when counts agree. Selected
fields also compare data that a count cannot detect, including positions in
the CRM wholesale event ledger, dated commitments, Forecast event volumes,
monthly packaging volumes and quantities, product mapping, schedule status,
and POS synchronization watermarks. Aggregate checks compare sales/event
quantities, wholesale event counts, inventory movement and production totals without claiming that the
sum of raw events is current on-hand inventory.

## Scope and limitations

- This verifier targets a **data move at the same application schema**. The
  Forecast check understands schema 20 and the CRM check requires the current
  selected collections and fields on both inputs. A real version upgrade
  with a schema change needs migration-specific acceptance and should not
  bypass the schema guard.
- Credentials and settings values in CRM's KV table, users' password
  material, and authentication data are not fetched. Matching record keys
  does not demonstrate decryption. Verify authentication, secret/key
  compatibility, application calculations, and integrations separately
  using synthetic credentials and actual application versions.
- This is not a full file diff. It does not compare uploads, notes, customer
  contact information, raw POS payloads, every settings value, or the
  contents of sidecars. Use app-native integrity and recovery tests for
  those. Snapshot atomicity is per app, not a distributed transaction.
- SQLite is opened read-only and immutable, no live locks or network
  connections are made, and simple changes/aliases are rejected. The
  operator still must ensure these are closed, disposable restores with no
  active writers. Do not use this check as proof of QNAP hardware validation
  or authorization to cut over production.
