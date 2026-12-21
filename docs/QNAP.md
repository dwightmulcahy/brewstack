# QNAP installation and migration prerequisites

Do not start the production stack until the compatibility matrix lists a tested
approved image set supporting the required file-backed secrets. On a disposable Docker host
first, verify both app images and successful first-time administrator setup.
The default host bind is loopback. After configuring trusted LAN/VPN access,
bind only the intended QNAP LAN/VLAN IP, not all interfaces. Firewall policies
are operator actions: allow the public HTTPS port from trusted devices and VPN;
deny guest, IoT and WAN; restrict staff access to QNAP administration. Use private
DNS for CRM and Forecast. Do not publish or create public DNS for the separate
private API port. Docker bridges separate services, not outbound destinations.
Use Firewalla/QNAP filtering for an actual outbound allowlist.

Use distinct lowercase names and a certificate whose SANs cover them all.
Mount the certificate chain and private key read-only to Caddy. For an internal
CA, add its public CA PEM to `CRM_CA_DIR` and to staff client trust stores using
their normal administration channel. BrewCRM uses Go's system certificate bundle
in addition to the configured cert directory. No plaintext HTTP or verification
override is needed. Caddy is a better fit than Hotpot here: Hotpot's multi-app
registry uses one independent traffic core per app, whereas this topology needs
one HTTPS edge and a narrowly restricted projection listener.

Copy `.env.example` to a private `.env` and enter only non-secret values and
paths. Use real, previously created, non-overlapping storage/backup directories.
BrewForecast web and its worker intentionally share their own application
directory. Never let the existing standalone deployment and this stack write
the same files at the same time. Match the owner and group of each file with
the container UID/GID. File-backed Compose secrets use host bind permissions;
do not rely on Compose rewriting UID or mode. Use distinct token files readable
by the two intended service identities, with the same token contents. Parent
directories must be suitably protected; avoid broad ACLs and never use 0777.
Preserve both existing CRM encryption keys. Do not generate replacements
during migration.

Run `scripts/host-ops.py validate-storage` with the mount and database paths,
then `scripts/validate.py`. The latter validates configuration, not live health.
Use SSH when the Container Station UI cannot import the environment file or
rejects long bind syntax; do not remove the safeguards to get an import working.
If the UI rejects resource settings such as `pids_limit`, `mem_limit` or
`shm_size`, test the installed Compose CLI from a BrewStack checkout over SSH:

```sh
docker compose version
docker compose --env-file tests/stack.env -f compose.yaml config --quiet
```

This only parses configuration. Never run `up` with `tests/stack.env`: its
tags are fixtures, not approved images. If the CLI passes but UI import fails,
use SSH for the later approved setup. If the CLI also fails, record the version
and the sanitized parser error rather than stripping the limits. Before cutover,
check the intended HTTPS listener (default 8443) in the host's listening socket
table, not only in the Docker port list. Review backup age separately. Test the installed Compose engine's support for file-backed secrets,
`create_host_path: false`, health conditions and numeric identities. No actual
QNAP reboot, recovery, ACL, UI import or hardware startup has been verified.

Once the runtime image set is approved, run `python3 scripts/preflight.py
--env-file .env` on the intended host. This checks configured storage, bind
sources, file ownership/modes, TLS key and hostname match, and certificate
expiry without reading credential contents or starting containers. It does
not prove QNAP ACL behavior, port availability, network policy or client trust.
