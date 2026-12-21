# BrewStack
One Docker Compose project for BrewCRM, BrewForecast, its worker, and a Caddy
HTTPS reverse proxy. The apps keep their own images, releases, credentials and
storage. This is an implementation checkpoint, not a production-ready release.

## Start here
- [Compatibility and acceptance](docs/COMPATIBILITY.md): what was verified and what still blocks production.
- [QNAP setup](docs/QNAP.md): network, trust, file ownership and storage checks.
- [Firewalla network plan](docs/FIREWALLA.md): trusted LAN, staff VLAN and VPN access without public exposure.
- [Upgrade and rollback](docs/UPGRADE-ROLLBACK.md): rehearse against disposable restores before approving production changes.
- [Backup verification and restore drill](docs/BACKUP-BUNDLE.md): verify independent app backups without restoring over live data.
- [Native recovery test](docs/NATIVE-RECOVERY-TEST.md): restore real synthetic app backups and verify recovered data.
- [Backup retention planning](docs/BACKUP-RETENTION.md): check complete archives and plan retention without deleting backups.
- [Offline migration verification](docs/MIGRATION-VERIFY.md): compare two disposable restores without exposing their data.
- [Read-only diagnostics](docs/STATUS.md): inspect runtime health and local backup/certificate evidence.
- [Monitoring and managed updates](docs/MONITORING.md): sanitized observations and protected opt-in Updock visibility.
- [Host operations](docs/HOST-OPS.md): secure provisioning and path validation.
- [Real HTTPS contract](docs/HTTPS-CONTRACT.md): test both projection versions without POS or production credentials.
- [Native resource sampling](docs/NATIVE-RESOURCE-SAMPLES.md): compare repeatable synthetic CI metrics, not QNAP sizing.

The base Compose file does not enable Forecast's outbound POS requests. Add
`compose.pos.yaml` when configuring its dedicated Loyverse credential. Files
are independently mounted to the service that uses them; neither app reads the
other's database or the worker's credential.

## Local verification
```sh
python3 scripts/validate.py --model-only --env-file tests/stack.env
python3 scripts/validate.py --model-only --env-file tests/stack.env --pos
CADDY_BIN="$(command -v caddy)" python3 -m unittest discover -s tests -v
python3 scripts/dev-config.py --crm /path/to/brewcrm --forecast /path/to/BrewForecast
```

The dev helper creates private fixtures without starting any containers. Use
a disposable Docker host to start its source-build configuration. Both source
checkouts must include their matching native secret-file work. Never supply a
production `.env` to the development overlay.
