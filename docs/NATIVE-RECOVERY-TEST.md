# Native backup recovery fixture

Run this optional integration check on a development workstation or disposable
CI job with loopback TCP available. It uses no production containers,
credentials, storage, network settings, or service endpoints. Supply trusted,
already available source checkouts and a checksum-verified PocketBase binary
for the matching CRM Dockerfile version. The test itself does not fetch tools
or images. Python 3.10+, Git, and the pinned app-specific local dependencies
are required; the Forecast snapshot path uses the Python standard library.

The current fixture was validated with BrewCRM
`27adb204259079a34026ded59c07482330dae886` (PocketBase 0.43.1)
and BrewForecast `bd0d62d1b1a1ac25efb53dc56268b8d92cc7285c` (schema 20)
on Linux AMD64. In fresh, trusted fixture checkouts of those revisions:

```sh
python3 tests/integration/native_recovery.py \
  --pocketbase "$VERIFIED_POCKETBASE_BIN" \
  --crm-source "$PINNED_BREWCRM_SOURCE" \
  --forecast-source "$PINNED_BREWFORECAST_SOURCE" \
  --crm-pin 27adb204259079a34026ded59c07482330dae886 \
  --forecast-pin bd0d62d1b1a1ac25efb53dc56268b8d92cc7285c \
  --forecast-schema 20 \
  --migration-tool scripts/verify-migration.py
```

The test rejects tracked source changes or mismatched commit and PocketBase
version pins. It creates new randomly provisioned fixture-only users and
keys, runs PocketBase only on loopback, and stops both instances before
cleanup. Never supply an existing app data directory or real credentials to
a native-recovery fixture.

What it verifies:

1. A regular BrewCRM fixture user writes an account, and a separate fixture
   superuser session requests `/api/backups`.
2. The PocketBase native ZIP completes and contains a portable root `data.db`
   without live WAL/SHM/journal files.
3. BrewForecast's native SQLite backup and verification commands succeed.
4. BrewStack seals and verifies those snapshots together, then restores into a
   new scratch directory. With the optional flag, it also compares a second
   native restore with the first using the same-schema migration verifier.
5. A restored BrewCRM process starts and returns the original account. The
   restored tree contains a synthetic storage object. The restored Forecast
   database contains the original stock event.

This supplements, not replaces, the upstream BrewCRM native backup test for
encrypted credentials and key recovery. It does not test ARM64, QNAP ACLs,
a real upgrade between two database schemas, Docker Compose recovery, remote
credential providers, or off-NAS restoration. Those remain separate gates.
